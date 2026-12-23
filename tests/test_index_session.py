"""Desktop session indexes never change the normal run's mounts or lifetime."""
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import os
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from newpat.desktop.jobs import JobManager
from newpat.errors import InputValidationError
from newpat.experiments import index_session
from newpat.experiments.index_session import IndexSession
from newpat.experiments.mounts import InputMounts
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.transport import DockerTransport
from newpat.paths import ProjectLayout
from newpat_scientific.index_reuse import MAX_ENTRY_BYTES, MIN_BAM_BYTES, slot_name
from test_bundled_runner import IMAGE_ID, write_success_inventory


def entry(tag):
    body = b"NPBAI1\0" + sha256(tag).digest() + b"BAI\x01" + tag
    return body + sha256(body).digest()


def ticket(env, name, data):
    return f"NewPat index ticket {env['NEWPAT_INDEX_CACHE_NONCE']} {name} {sha256(data).hexdigest()}\n"


@pytest.fixture
def layout(tmp_path):
    project = tmp_path / "client"
    project.mkdir()
    return ProjectLayout(project, tmp_path, tmp_path / "data", tmp_path / "runs", project / "compose.yaml")


def selected(layout, n=1):
    run = layout.new_run_dir("dnp-call")
    paths = [str(layout.workspace_dir / f"case{i}.bam") for i in range(n)]
    return SimpleNamespace(run_dir=run, data={
        "inputs": [{"path": p, "size_bytes": MIN_BAM_BYTES} for p in paths],
        "input_mounts": [{"container_path": f"/workspace/inputs/sample_{i:04d}.bam",
                          "host_path": p, "read_only": True} for i, p in enumerate(paths, 1)],
    })


@contextmanager
def stage(session, layout, record, image=IMAGE_ID):
    with ExitStack() as stack:
        yield session.prepare(layout, record, image, stack, pytest.fail)


def test_manager_opt_in_lifetime_and_isolation(monkeypatch, layout):
    monkeypatch.delenv("NEWPAT_EXPERIMENTAL_INDEX_REUSE", raising=False)
    assert JobManager()._index_session is None
    monkeypatch.setenv("NEWPAT_EXPERIMENTAL_INDEX_REUSE", "1")
    manager = JobManager()
    cache = manager._index_session
    assert isinstance(cache, IndexSession)
    assert JobManager()._index_session is not cache
    assert DockerComposeRunner(layout, transport=DockerTransport())._index_session is None
    record = selected(layout)
    with stage(cache, layout, record) as current:
        name, = current.slots
        payload = entry(b"old")
        (current.directory / name).write_bytes(payload)
        assert current.observe(ticket(current.environment, name, payload))
        current.capture()
        assert cache._entries
        manager.close_if_idle()
        current.capture()
    assert not cache._entries
    with stage(cache, layout, record) as current:
        assert current is None


def test_only_selected_bams_within_limits_and_scope(layout, monkeypatch):
    record = selected(layout, 37)
    record.data["inputs"][0]["size_bytes"] -= 1
    record.data["input_mounts"][1]["read_only"] = False
    record.data["input_mounts"][2]["container_path"] += ".cram"
    cache = IndexSession()
    payloads = [entry(b"a"), entry(b"b"), entry(b"c")]
    monkeypatch.setattr(index_session, "_MAX_BYTES", sum(map(len, payloads[1:])))
    with stage(cache, layout, record) as cold:
        names = cold.environment["NEWPAT_INDEX_CACHE_SLOTS"].split(",")
        assert names == [slot_name(m["container_path"]) for m in record.data["input_mounts"][3:35]]
        assert cold.environment["NEWPAT_INDEX_CACHE_TICKETS"] == ""
        for name, data in zip(names, payloads):
            (cold.directory / name).write_bytes(data)
            assert cold.observe(ticket(cold.environment, name, data))
        cold.capture()
    assert not cold.directory.exists()
    for other_layout, image in ((replace(layout, data_dir=layout.workspace_dir / "elsewhere"), IMAGE_ID),
                                (layout, "sha256:" + "b" * 64)):
        with stage(cache, other_layout, record, image) as other:
            assert not list(other.directory.iterdir())
    with stage(cache, layout, record) as warm:
        assert {file.name: file.read_bytes() for file in warm.directory.iterdir()} == dict(zip(names[1:3], payloads[1:]))
        assert warm.environment["NEWPAT_INDEX_CACHE_TICKETS"].split(",") == [sha256(p).hexdigest() for p in payloads[1:]]
    record.data["inputs"][4]["path"] = record.data["input_mounts"][4]["host_path"] = "other.bam"
    with stage(cache, layout, record) as changed:
        assert not (changed.directory / names[1]).exists()


def test_reject_bad_entries_and_ignore_unselected_files(layout):
    record = selected(layout, 4)
    cache = IndexSession()
    with stage(cache, layout, record) as transfer:
        bad, large, directory, link = (transfer.directory / name for name in transfer.slots)
        bad.write_bytes(entry(b"corrupt")[:-1])
        with large.open("wb") as stream:
            stream.truncate(MAX_ENTRY_BYTES + 1)
        directory.mkdir()
        target = layout.workspace_dir / "unrelated"
        target.write_bytes(entry(b"external"))
        if os.name == "posix":
            link.symlink_to(target)
        (transfer.directory / "another.npbai").write_bytes(entry(b"unselected"))
        for name in transfer.slots:
            payload = bad.read_bytes() if name == bad.name else target.read_bytes()
            assert transfer.observe(ticket(transfer.environment, name, payload))
        transfer.capture()
    assert not cache._entries
    assert target.read_bytes() == entry(b"external")


@contextmanager
def bundled(layout, session, *, dry=False, supported=True):
    engine = {"experimental_index_reuse": "session-bai-v1"} if supported else {}
    runner = DockerComposeRunner(layout, transport=DockerTransport(), dry_run=dry, index_session=session)
    source = layout.workspace_dir / "input.bam"
    if not source.exists():
        with source.open("wb") as stream:
            stream.truncate(MIN_BAM_BYTES + 1)
    mounts = InputMounts(layout)
    alias = str(mounts.bind_file(source, target="/workspace/inputs/sample_0001.bam"))
    parameters = {"sample_mapping": [{"sample_id": "sample_0001", "container_path": alias}]}
    run = layout.new_run_dir("dnp-call")
    with patch.object(runner, "_analysis_session", nullcontext), patch.object(runner, "_prepare_runtime"), \
            patch.object(runner, "_record_resource_snapshot"), patch.object(runner, "_write_run_report"), \
            patch.object(runner, "_describe_bundled_engine", return_value=engine), patch.object(runner, "_image_id", IMAGE_ID):
        with runner.record_run(run, workflow="dnp-call", inputs=[source], parameters=parameters,
                               mounts=mounts, bundled_workflow="dnp-call"):
            service = json.loads((run / "work/engine-compose.json").read_bytes())["services"]["scientific"]
            assert len(service["volumes"]) == 3
            env = service["environment"]
            folder = None
            if session is None or dry or not supported:
                assert not any(key.startswith("NEWPAT_INDEX_CACHE") for key in env)
                assert not list((run / "work").glob(".newpat-index-transfer-*"))
            else:
                folder, = (run / "work").glob(".newpat-index-transfer-*")
                assert env["NEWPAT_INDEX_CACHE_DIR"] == str(layout.container_path(folder))
                assert env["NEWPAT_INDEX_CACHE_SLOTS"] == slot_name(alias)
            if folder:
                data = entry(b"ok")
                alias_name = env["NEWPAT_INDEX_CACHE_SLOTS"]
                if not env["NEWPAT_INDEX_CACHE_TICKETS"]:
                    (folder / alias_name).write_bytes(data)
                    process = MagicMock()
                    process.stdout = StringIO("ordinary output\n" + ticket(env, alias_name, data))
                    process.poll.return_value = process.wait.return_value = 0
                    with patch.object(runner, "_start_command", return_value=process), patch(
                            "newpat.experiments.runner.inspect_container",
                            return_value={"availability": "absent", "owned": False}):
                        runner.run(["engine"])
                    log = (run / "execution.log").read_text(encoding="utf-8")
                    assert "ordinary output" in log and "NewPat index ticket" not in log
            yield folder, env, source
            if not dry:
                write_success_inventory(run, "dnp-call")
    assert runner._index_transfer is None


def test_older_engine_runs_without_the_experimental_environment(layout):
    with bundled(layout, IndexSession(), supported=False) as (folder, env, _):
        assert folder is None
        assert not any(key.startswith("NEWPAT_INDEX_CACHE") for key in env)


def test_only_verified_success_reaches_next_job(layout):
    cache = IndexSession()
    for session, dry in [(None, False), (cache, True)]:
        with bundled(layout, session, dry=dry):
            pass
    with bundled(layout, cache) as (cold, env, _):
        assert env["NEWPAT_INDEX_CACHE_TICKETS"] == ""
        assert (cold / env["NEWPAT_INDEX_CACHE_SLOTS"]).read_bytes() == entry(b"ok")
    assert not cold.exists()
    with bundled(layout, cache) as (warm, env, _):
        assert warm != cold
        assert (warm / env["NEWPAT_INDEX_CACHE_SLOTS"]).read_bytes() == entry(b"ok")
        assert env["NEWPAT_INDEX_CACHE_TICKETS"] == sha256(entry(b"ok")).hexdigest()
    assert not warm.exists()


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt, InputValidationError])
def test_failures_clean_up_without_publishing(layout, error):
    cache = IndexSession()
    with pytest.raises(error):
        with bundled(layout, cache) as (folder, env, source):
            assert folder.is_dir()
            if error is InputValidationError:
                source.write_bytes(b"input changed")
            else:
                raise error()
    assert not folder.exists()
    assert not cache._entries


def test_receipt_io_failure_does_not_publish(layout):
    cache = IndexSession()
    with patch("newpat.experiments.result_receipts.record_receipt", side_effect=OSError):
        with bundled(layout, cache) as (folder, env, _):
            assert folder.is_dir()
    assert not folder.exists()
    assert not cache._entries


def test_only_current_verified_tickets_authorize_capture(layout):
    cache = IndexSession()
    record = selected(layout)
    with stage(cache, layout, record) as current:
        name, = current.slots
        data = entry(b"good")
        path = current.directory / name
        path.write_bytes(data)
        line = ticket(current.environment, name, data)
        for invalid in [line.replace(current.nonce, "0" * 32), line.replace(name, slot_name("other")),
                        line.rstrip() + " extra", line[:-2], "prefix" + line, "ordinary message"]:
            assert not current.observe(invalid)
        current.capture()
        assert not cache._entries
        assert current.observe(line)
        path.write_bytes(entry(b"valid-format-but-substituted"))
        current.capture()
        assert not cache._entries
        path.write_bytes(data)
        current.capture()
    with stage(cache, layout, record) as next_job:
        assert not next_job.observe(line)
        (next_job.directory / name).write_bytes(entry(b"no ticket"))
        next_job.capture()
    assert list(cache._entries.values()) == [data]


def test_closing_while_running_releases_session_only_after_last_job(monkeypatch):
    monkeypatch.setenv("NEWPAT_EXPERIMENTAL_INDEX_REUSE", "1")
    manager = JobManager()
    job = SimpleNamespace(id="running", done=Event(), reservation=None)
    manager._jobs[job.id] = job
    assert manager.close_if_idle() == (job.id,)
    manager.stop_accepting()
    assert not manager._index_session._closed
    with manager._lock:
        manager._mark_finished(job)
    assert manager._index_session._closed


def test_transfer_io_failure_is_optional_and_cleanup_warning_is_visible(layout):
    cache = IndexSession()
    record = selected(layout)
    with patch.object(index_session.tempfile, "mkdtemp", side_effect=PermissionError):
        with stage(cache, layout, record) as current:
            assert current is None
    warnings = []
    with patch.object(index_session.shutil, "rmtree", side_effect=PermissionError), ExitStack() as stack:
        current = cache.prepare(layout, record, IMAGE_ID, stack, warnings.append)
    assert warnings == ["PermissionError"]
    current.directory.rmdir()
