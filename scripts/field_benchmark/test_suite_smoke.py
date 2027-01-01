"""Verify isolation, installed-client checks and the public synthetic summary."""
import json
from pathlib import Path
import sys

import pytest

import field_benchmark as bench
from downstream import MODULES, RUN_NAME
import suite_smoke


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    app = tmp_path / "candidata"
    install = bench.Installation(app, ["newpat"], "wsl", "a" * 40, "sha256:" + "b" * 64, [], "1.0.0")
    manifest = bench.manifest_path(app)
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": install.version, "source_commit": install.commit}), encoding="utf-8")
    monkeypatch.setattr(bench, "installation", lambda *_: (install, None, None))
    return install


@pytest.fixture
def result(monkeypatch):
    data = {"status": "PASS", "name": RUN_NAME, "wall_seconds": 4.5,
            "step_seconds": dict.fromkeys(MODULES, 1.0), "maternal_contamination_percent": 4,
            "prenatal_fetal_fraction_percent": 8, "postnatal_cpi": 8, "fetal_sex": "M"}
    monkeypatch.setattr(bench, "run_downstream", lambda *args, **kwargs: data)
    return data


def test_only_static_numeric_results_are_shared_in_a_new_session(tmp_path, candidate, result):
    session = tmp_path / "suite" / "famiglia"
    result["debug"] = str(tmp_path)
    result["step_seconds"][str(tmp_path)] = 13
    before = sys.path.copy()
    assert suite_smoke.run(candidate.app, session) == {
        "status": "PASS", "wall_seconds": 4.5, "step_seconds": dict.fromkeys(MODULES, 1),
        "maternal_contamination_percent": 4, "prenatal_fetal_fraction_percent": 8, "postnatal_cpi": 8,
    }
    assert sys.path == before
    assert (session / "data").is_dir()
    with pytest.raises(FileExistsError):
        suite_smoke.run(candidate.app, session)


@pytest.mark.parametrize("key, value", [("status", "FAIL"), ("fetal_sex", "F"), ("postnatal_cpi", True),
                                         ("wall_seconds", float("nan")), ("cpi", -1), ("cpin", "private")])
def test_incomplete_or_untyped_summary_fails(tmp_path, candidate, result, key, value):
    target = result["step_seconds"] if key in MODULES else result
    target[key] = value
    with pytest.raises(ValueError):
        suite_smoke.run(candidate.app, tmp_path / "suite")


def test_changed_installation_or_oom_cannot_pass(tmp_path, candidate, monkeypatch, result):
    monkeypatch.setattr(bench, "read_run_metrics", lambda _: {"oom_kill_confirmed": True})
    with pytest.raises(ValueError, match="memoria"):
        suite_smoke.run(candidate.app, tmp_path / "oom")
    bench.manifest_path(candidate.app).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Installazione cambiata"):
        suite_smoke.run(candidate.app, tmp_path / "changed")


def test_baseline_cannot_launch_synthetic_check(tmp_path, candidate):
    candidate.version = "0.9.100"
    with pytest.raises(ValueError, match="richiede NewPat 1.0"):
        suite_smoke.run(candidate.app, tmp_path / "suite")


@pytest.mark.parametrize("error, message", [(KeyboardInterrupt, None), (RuntimeError, "Workflow famiglia"),
                                             (ValueError, "commit del run")])
def test_real_family_command_and_propagation(tmp_path, candidate, monkeypatch, error, message):
    candidate.app = Path(__file__).resolve().parents[2]
    session = tmp_path / "suite"
    before = sys.path.copy()

    def fail(install, folder, jobs):
        assert install is candidate and folder == session
        (name, command), = jobs
        assert name == RUN_NAME and command[command.index("--caller") + 1] == "tables"
        assert command[command.index("--runs-dir") + 1] == session / "runs"
        assert "--sample" not in command and "--reference" not in command
        assert (session / "family-inputs" / "synthetic_maternal_y.txt").is_file()
        if error is KeyboardInterrupt:
            raise KeyboardInterrupt
        if error is RuntimeError:
            return {name: (1, 0.1)}, 0.1
        # A successful CLI and matching image cannot override a different client revision.
        run = session / "runs" / name
        run.mkdir(parents=True)
        record = {"status": "succeeded", "commands": [{"status": "succeeded"}], "engine_verification": "verified",
                  "runtime": {"image_id": install.image, "backend": install.backend},
                  "source": {"newpat_version": install.version, "release": {"source_git": {"commit": "f" * 40}}}}
        (run / "run.json").write_text(json.dumps(record), encoding="utf-8")
        return {name: (0, 0.1)}, 0.1

    monkeypatch.setattr(bench, "execute_wave", fail)
    with pytest.raises(error, match=message):
        suite_smoke.run(candidate.app, session)
    assert sys.path == before
