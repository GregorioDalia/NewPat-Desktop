"""A new desktop experiment always starts with its own index storage."""

from contextlib import contextmanager, nullcontext
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from newpat.desktop.jobs import GuiRunner, Job, JobManager
from newpat.errors import InputValidationError
from newpat.experiments.mounts import InputMounts
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.transport import DockerTransport
from newpat.paths import ProjectLayout
from test_bundled_runner import IMAGE_ID, engine_metadata, write_success_inventory


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    # Even a machine left configured for the old trial must launch independent jobs.
    monkeypatch.setenv("NEWPAT_EXPERIMENTAL_INDEX_REUSE", "1")
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_DIR", str(tmp_path / "old-transfer"))
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_NONCE", "b" * 32)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_TICKETS", "a" * 64)
    monkeypatch.setenv("NEWPAT_INDEX_CACHE_SLOTS", "c" * 64 + ".npbai")
    project = tmp_path / "client"
    project.mkdir()
    layout = ProjectLayout(
        project, tmp_path, tmp_path / "data", tmp_path / "runs", project / "compose.yaml"
    )
    source = tmp_path / "input.bam"
    with source.open("wb") as stream:
        stream.truncate(16 * 1024**2 + 1)  # Above the former eligibility threshold.
    return layout, JobManager(), source


@contextmanager
def experiment(layout, manager, source):
    prepared = SimpleNamespace(
        layout=layout,
        execution=ExecutionOptions(),
        language="it",
        draft={"name": "sample"},
        preview={"steps": [], "effective_settings": {}},
        assert_inputs_unchanged=Mock(),
    )
    job = Job(prepared, manager)
    with patch.object(DockerTransport, "from_environment", return_value=DockerTransport()):
        runner = GuiRunner(prepared, job)
    description = engine_metadata()
    description["experimental_index_reuse"] = "session-bai-v1"
    description["preparation"]["file_sha256"]["lib/newpat_scientific/index_reuse.py"] = "f" * 64
    mounts = InputMounts(layout)
    alias = str(mounts.bind_file(source, target="/workspace/inputs/sample_0001.bam"))
    parameters = {"sample_mapping": [{"sample_id": "sample_0001", "container_path": alias}]}
    run = layout.new_run_dir("dnp-call")
    with (
        patch.object(runner._admission, "registration", nullcontext),
        patch.object(runner, "_analysis_session", nullcontext),
        patch.object(runner, "_prepare_runtime"),
        patch.object(runner, "_record_resource_snapshot"),
        patch.object(runner, "_probe_image", return_value=json.dumps(description)),
        patch.object(runner, "_image_id", IMAGE_ID),
        patch.object(runner, "_write_run_report"),
    ):
        with runner.record_run(
            run,
            workflow="dnp-call",
            inputs=[source],
            parameters=parameters,
            mounts=mounts,
            bundled_workflow="dnp-call",
        ) as record:
            assert record.data["runtime"]["engine"] == description
            yield run
            write_success_inventory(run, "dnp-call")
    assert job.status == "succeeded"
    assert record.data["input_verifications"][-1]["phase"] == "after_execution"


def test_repeated_desktop_jobs_do_not_transfer_indexes(desktop):
    for _ in range(2):
        with experiment(*desktop) as run:
            compose = json.loads((run / "work/engine-compose.json").read_bytes())
            service = compose["services"]["scientific"]
            env = service["environment"]
            assert "NEWPAT_EXPERIMENTAL_INDEX_REUSE" not in env
            assert not any(key.startswith("NEWPAT_INDEX_CACHE_") for key in env)
            assert not list((run / "work").glob(".newpat-index-transfer-*"))
            scratch = [v for v in service["volumes"] if v["target"] == env["NEWPAT_SCRATCH_ROOT"]]
            assert scratch == [{"type": "volume", "target": "/scratch", "read_only": False}]


def test_repeated_desktop_job_still_rejects_changed_input(desktop):
    layout, manager, source = desktop
    with experiment(layout, manager, source):
        pass
    with pytest.raises(InputValidationError):
        with experiment(layout, manager, source):
            source.write_bytes(b"input changed")
