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
