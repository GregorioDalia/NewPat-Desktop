"""Use the actual isolated worker locally. Inspect WSL argv without starting any distro."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import io_probe as probe


@pytest.fixture
def sample(tmp_path, monkeypatch):
    bam = tmp_path / "private bam è &.bam"
    fasta = tmp_path / "private genome.fa"
    bam.write_bytes(b"private-input" * 10000)
    fasta.write_bytes(b">ref\n" + b"C" * 150000)
    monkeypatch.setattr(probe, "LENGTH", 100000)
    return SimpleNamespace(bam=[bam], reference=fasta)


def _local(files):
    return [([sys.executable], files)] * 3


def test_identical_isolated_workload_only_publishes_timings(sample, monkeypatch):
    monkeypatch.setattr(probe, "_commands", lambda a, b, paths, end: _local(paths))
    result = probe.run(None, sample, {}, time.monotonic() + 60)
    assert result["status"] == "PASS"
    assert result["sample_bytes"] == 100000
    assert list(result["read_seconds"]) == ["windows", "wsl", "container"]
    for row in result["read_seconds"].values():
        assert list(row) == ["bam", "fasta"]
        for values in row.values():
            assert list(values) == ["16k_first", "1m_first", "1m_repeat", "16k_repeat"]
            assert all(value > 0 for value in values.values())
    public = json.dumps(result)
    assert "private" not in public
    for path in [*sample.bam, sample.reference]:
        assert hashlib.sha256(path.read_bytes()[:100000]).hexdigest() not in public


def test_actual_command_constrains_mounts_and_uses_verified_image(sample, monkeypatch):
    image = "sha256:" + "a" * 64
    commit = "b" * 40

    class Transport:
        distro = "NewPat-test"

        def host_path(self, path):
            return "/mnt/c/" + path.name

        def command(self, args, env):
            return ["verified", *args]

    monkeypatch.setattr(probe.bench, "read_identity", lambda *a: {"source_commit": commit})
    monkeypatch.setattr(probe.bench, "windows_runtime", lambda *a: (Transport(), image))
    files = [*sample.bam, sample.reference]
    build = {"image": image, "commit": commit}
    local, wsl, container = probe._commands(None, build, files, time.monotonic() + 60)
    assert local == ([sys.executable], files)
    assert wsl[0] == ["wsl.exe", "--distribution", "NewPat-test", "--exec", "/usr/bin/python3"]
    assert wsl[1] == ["/mnt/c/" + path.name for path in files]
    docker, targets = container
    assert targets == ["/input.bam", "/reference.fa"]
    assert docker[:3] == ["verified", "docker", "run"] and docker[-1] == image
    assert "--network=none" in docker and "--read-only" in docker and "--pull=never" in docker
    assert docker.count("--mount") == 2
    for source, target in zip(wsl[1], targets):
        assert f"type=bind,src={source},dst={target},readonly" in docker
    with pytest.raises(ValueError):
        probe._commands(None, dict(build, commit="bad"), files, time.monotonic() + 60)
    with pytest.raises(ValueError):
        probe._commands(None, build, [files[0], Path("foo,src=other")], time.monotonic() + 60)


@pytest.mark.parametrize("error,expected", [("mismatch", "DATI_DIVERSI"), ("budget", "TEMPO_ESAURITO"),
                                         ("malformed", "NON_DISPONIBILE"), ("short", "NON_DISPONIBILE"),
                                         ("timeout", "TEMPO_ESAURITO")])
def test_probe_never_exports_unverified_or_partial_timings(sample, monkeypatch, error, expected):
    def commands(a, b, paths, end):
        commands = _local(paths)
        if error == "mismatch":
            commands[1] = ([sys.executable], paths[::-1])
        return commands

    monkeypatch.setattr(probe, "_commands", commands)
    if error == "malformed":
        monkeypatch.setattr(probe, "_measure", lambda *a: [[("a"*64, float("nan"))] * 4] * 2)
    if error == "budget":
        monkeypatch.setattr(probe.subprocess, "run", lambda *a, **k: pytest.fail("must not start"))
    if error == "timeout":
        def timed_out(*a, **k):
            raise subprocess.TimeoutExpired("private", 1)
        monkeypatch.setattr(probe.subprocess, "run", timed_out)
    if error == "short":
        sample.reference.write_bytes(b"short")
    result = probe.run(None, sample, {}, time.monotonic() + (1 if error == "budget" else 60))
    assert result == {"status": expected, "sample_bytes": 100000}


@pytest.mark.parametrize("case", ["ok", "mismatch", "malformed", "timeout", "budget", "threads", "unavailable"])
def test_whole_input_probe_is_bounded_read_only_and_returns_only_complete_pairs(sample, monkeypatch, case):
    class Transport:
        distro = "NewPat-test"

        def host_path(self, path):
            return "/mnt/c/" + path.name

        def command(self, args, env):
            return ["verified", *args]

    monkeypatch.setattr(probe.bench, "read_identity", lambda *a: {"source_commit": "commit"})
    monkeypatch.setattr(probe.bench, "windows_runtime", lambda *a: (Transport(), "image"))
    report = {"builds": {"candidate": {"image": "image", "commit": "commit"}},
              "trials": [dict(stage="paired", arm="candidate",
                              budget=dict(worker_ceiling=9, cpu_limit=9, memory_budget_mib=2048),
                              steps=[dict(index_screen="clear", reference_readers=2,
                                          index_max_extra_threads=2 if case == "threads" else 4)])]}

    def launch(args, *, input, timeout, capture_output):
        assert case not in ("budget", "threads")
        assert capture_output and 30 <= timeout <= 240
        assert args[:3] == ["verified", "docker", "run"] and args.count("--mount") == 3
        assert set(["--read-only", "--network=none", "--pull=never", "--cpus=9", "--memory=2048m"]) <= set(args)
        assert args[-3:] == ["/input.bam", "/reference.fa", "/reference.fa.fai"]
        assert all(any(a.endswith("dst=" + name + ",readonly") for a in args) for name in args[-3:])
        assert input == Path(probe.__file__).with_name("preparation_probe.py").read_bytes()
        data = {"status": "DATI_DIVERSI" if case == "mismatch" else "PASS",
                "seconds": [9, 6, 8, float("nan") if case == "malformed" else 7], "private": "do not export"}
        code = {"timeout": 124, "unavailable": 1}.get(case, 0)
        return SimpleNamespace(stdout=json.dumps(data).encode(), returncode=code)

    monkeypatch.setattr(probe.subprocess, "run", launch)
    result = probe.compare_preparation(None, sample, report, time.monotonic() + (5 if case == "budget" else 300))
    if case == "ok":
        assert result == dict(status="PASS", serial_seconds=[9, 7], parallel_seconds=[6, 8], delta_seconds=[-3, 1])
    else:
        expected = {"mismatch": "DATI_DIVERSI", "timeout": "TEMPO_ESAURITO", "budget": "TEMPO_ESAURITO"}
        assert result == {"status": expected.get(case, "NON_DISPONIBILE")}


@pytest.mark.parametrize("change", ["index", "reference", None])
def test_probe_rebuilds_both_outputs_and_checks_every_observation(monkeypatch, change):
    import preparation_probe as worker

    counts = {"index": 0, "reference": 0}

    def read(which):
        counts[which] += 1
        return which, (counts[which] == 3 and which == change)

    monkeypatch.setattr(worker, "_index", lambda *_: read("index"))
    monkeypatch.setattr(worker, "_reference", lambda *_: read("reference"))
    result = worker.measure(None, None, None)
    if change:
        assert result == {"status": "DATI_DIVERSI"} and set(counts.values()) == {3}
    else:
        assert result["status"] == "PASS" and len(result["seconds"]) == 4 and set(counts.values()) == {4}


@pytest.mark.parametrize("broken,peer", [("_index", "_reference"), ("_reference", "_index")])
def test_first_failure_reaches_the_entrypoint_while_the_peer_is_still_reading(monkeypatch, broken, peer):
    import threading
    import preparation_probe as worker

    reading = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow(*args):
        reading.set()
        release.wait(5)
        finished.set()

    def fail(*args):
        assert reading.wait(3)
        raise ValueError("unreadable")

    monkeypatch.setattr(worker, broken, fail)
    monkeypatch.setattr(worker, peer, slow)
    try:
        with pytest.raises(ValueError, match="unreadable"):
            worker._concurrent(None, None, None)
        assert not finished.is_set()
    finally:
        release.set()
        assert finished.wait(3)
