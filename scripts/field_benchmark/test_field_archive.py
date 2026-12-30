"""Public archive boundaries for the installed Windows comparison suite."""
from copy import deepcopy
import json
from zipfile import ZipFile

import pytest

from field_archive import write_archive


def test_checkpoint_retains_safe_measurements_without_local_material(tmp_path):
    session = tmp_path / "secret-name"
    session.mkdir()
    (session / "errore-locale.log").write_text("secret-trace")
    (session / "private.bam").write_bytes(b"secret-input")
    (session / "report.json").write_text("secret-raw-report")
    summary = {"status": "IN_CORSO", "completed": 1, "counts": {"paired": 4}, "partial": True}
    build = {"version": "1.0.0", "commit": "a" * 40, "image": "sha256:" + "b" * 64}
    step = {"kind": "snp-call", "ordinal": 1, "overlap_covered_by_dnp": True,
            "overlap_check_processes": 0, "overlap_check_seconds": None,
            "index_access": "private-alignment-index", "alignment_index_actions": {"reused": 1},
            "depth_checks": ["indexed-panel-count", None], "serial_retry": False,
            "mpileup_seconds": 1.5, "strategy": "indexed-chromosomes", "missing_phase_timings": []}
    trial = {"stage": "paired", "arm": "candidate", "status": "PASS", "pair": 2, "isolated": True,
             "wall_seconds": 42.8, "admission": {"waited": False, "assigned_cpus": 8},
             "vm": {"cpus": 12, "memory_mib": 8192}, "budget": {"cpu_limit": 8},
             "usage": {"telemetry_status": "complete", "mean_container_cpu_cores": 4.5,
                       "peak_container_cpu_cores": 7.1, "memory_kernel_peak_mib": 465,
                       "memory_sampled_mib": 414},
             "snp_estimates": [{"step": "snp_0001", "probe_status": "measured", "memory_mib": 123}],
             "steps": [step]}
    public = {
        "profile": "windows-version-pairs", "schema_version": 1, "status": "PASS", "rounds": 2,
        "inputs_unchanged": True, "builds": {"candidate": build}, "trials": [trial],
        "signatures": {"settings": {"dnp": {"count_overlaps": True}, "snp_0001": {"max_depth": 10}}},
        "comparison": {"median_delta_seconds": -2.25, "candidate_faster": 2,
                       "pairs": [{"pair": 2, "stable_seconds": 45, "candidate_seconds": 42.8}]},
    }
    private = deepcopy(public)
    private.update(started_utc="secret-date", inputs={"sha256": "c" * 64}, error="secret-error")
    private["builds"]["candidate"]["app"] = "secret-path"
    private["signatures"]["tables"] = {"secret-sample": "d" * 64}
    private["signatures"]["settings"].update({"secret-name": {}, "snp_0001/secret": {}})
    private["signatures"]["settings"]["dnp"]["source"] = "secret-input"
    private["trials"][0]["usage"]["secret-sample"] = 42
    private["trials"][0]["steps"][0]["alignment_index_actions"]["secret-name"] = 1
    original = deepcopy(private)
    path = write_archive(session, summary, {"primary-both": private})
    assert path == session / "NewPat-Benchmark.zip"
    assert private == original
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        assert sorted(archive.namelist()) == ["LEGGIMI.txt", "reports/primary-both.json", "summary.json"]
        assert json.loads(archive.read("summary.json")) == summary
        assert json.loads(archive.read("reports/primary-both.json")) == public
        assert "primary-both  PASS  -2,25 s" in archive.read("LEGGIMI.txt").decode("utf-8")
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
        assert all(b"secret" not in archive.read(name) for name in archive.namelist())


@pytest.mark.parametrize("status", ["IN_CORSO", "FAIL", "INTERROTTO", "BUDGET_DIFFERENTI",
                                   "CONFRONTO_INCOMPLETO"])
def test_failed_or_partial_reports_drop_free_text_and_stale_verdict(tmp_path, status):
    detail = r"C:\Users\secret\sample.bam"
    raw = {"status": status, "error": detail, "comparison": {"median_delta_seconds": 6},
           "builds": {"stable": {"version": "0.9.100\n" + detail, "commit": detail, "image": detail}},
           "rounds": True, "requested_cpus": detail, "inputs_unchanged": "true",
           "timing_scope": detail, "signatures": {"settings": {"snp_0002": {"max_depth": detail}}},
           "trials": [{"arm": "stable", "pair": 1, "stage": "paired", "status": status,
                       "admission": detail, "isolated": detail, "wall_seconds": 5.3,
                       "usage": {"telemetry_status": detail, "peak_container_cpu_cores": detail},
                       "steps": [{"kind": [detail], "strategy": detail, "serial_retry": detail,
                                  "depth_checks": [detail, {"secret": 1}], "pileup_seconds": float("inf"),
                                  "r_seconds": float("nan"), "planned_r": detail}],
                       "snp_estimates": [{"step": detail, "probe_status": detail}]}]}
    with ZipFile(write_archive(tmp_path, {}, {"joint": raw})) as archive:
        assert all(b"secret" not in archive.read(name) for name in archive.namelist())
        report = json.loads(archive.read("reports/joint.json"))
        assert report["status"] == status and "comparison" not in report
        assert report["rounds"] is report["inputs_unchanged"] is None
        assert report["trials"][0]["wall_seconds"] == 5.3
        assert report["trials"][0]["usage"] == {"telemetry_status": None, "peak_container_cpu_cores": None}
        assert report["trials"][0]["steps"][0]["pileup_seconds"] is None
        assert f"joint  {status}\r\n" in archive.read("LEGGIMI.txt").decode("utf-8")


@pytest.mark.parametrize("key", ["../secret", "primary-both/secret", "C:\\secret", "secret", "joint.json"])
def test_no_arbitrary_member_names_or_overwrite(tmp_path, key):
    path = write_archive(tmp_path, {"status": "IN_CORSO"}, {})
    before = path.read_bytes()
    with pytest.raises(ValueError):
        write_archive(tmp_path, {}, {key: {"status": "PASS"}})
    assert path.read_bytes() == before


def test_atomic_checkpoint_and_refresh(tmp_path):
    path = write_archive(tmp_path, {"status": "IN_CORSO"}, {})
    before = path.read_bytes()
    with ZipFile(path) as archive:
        assert sorted(archive.namelist()) == ["LEGGIMI.txt", "summary.json"]
    with pytest.raises(ValueError):
        write_archive(tmp_path, {"invalid": float("nan")}, {"joint": {}})
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    names = {"primary-both", "secondary-both", "primary-dnp", "primary-snp", "secondary-dnp",
             "secondary-snp", "joint", "primary-limited", "primary-wider"}
    assert write_archive(tmp_path, {"status": "FAIL"}, {k: {"status": "FAIL"} for k in names}) == path
    with ZipFile(path) as archive:
        assert set(archive.namelist()) == {"summary.json", "LEGGIMI.txt"} | {f"reports/{k}.json" for k in names}
        assert json.loads(archive.read("summary.json")) == {"status": "FAIL"}
    assert list(tmp_path.iterdir()) == [path]


def test_corrupt_checkpoint_does_not_replace_previous_one(tmp_path, monkeypatch):
    path = write_archive(tmp_path, {"status": "IN_CORSO"}, {})
    before = path.read_bytes()
    monkeypatch.setattr(ZipFile, "testzip", lambda self: "summary.json")
    with pytest.raises(ValueError, match="ZIP"):
        write_archive(tmp_path, {"status": "FAIL"}, {"primary-dnp": {}})
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_readme_uses_known_suite_and_optional_smoke_statuses_only(tmp_path):
    summary = {"status": "IN_CORSO", "smoke": {"status": "PASS"}}
    with ZipFile(write_archive(tmp_path, summary, {})) as archive:
        readme = archive.read("LEGGIMI.txt").decode("utf-8")
        assert "Stato della suite  IN_CORSO" in readme
        assert "Controllo sintetico  PASS" in readme
    with ZipFile(write_archive(tmp_path, {"status": "INTERROTTO"}, {})) as archive:
        assert b"Controllo sintetico" not in archive.read("LEGGIMI.txt")
    malformed = {"status": "PASS\nunknown", "smoke": {"status": ["unknown"]}}
    with ZipFile(write_archive(tmp_path, malformed, {})) as archive:
        readme = archive.read("LEGGIMI.txt").decode("utf-8")
        assert "unknown" not in readme
        assert "Stato della suite  non disponibile" in readme
        assert "Controllo sintetico  non disponibile" in readme
