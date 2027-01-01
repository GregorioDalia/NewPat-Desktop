"""Measure installed NewPat on ID16_11 and a fully artificial, compact two-sample benchmark."""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time
import uuid

# The embedded Windows Python and the Mac launcher run in isolated mode (-I).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from downstream import run_downstream
from measurements import read_run_metrics, wave_metrics
from synthetic import check_synthetic_calls, prepare_synthetic

from kit_identity import manifest_path, read_identity


def read(path):
    return json.loads(path.read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


class TimeBudgetExpired(TimeoutError):
    """The short suite has reached its shared, monotonic compute limit."""


def bounded_wait(deadline, seconds):
    if deadline is None:
        return seconds
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeBudgetExpired("Tempo di calcolo esaurito. Conservo le misure parziali.")
    return min(seconds, remaining)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifact_digest(item):
    # The installed check_plan validates bytes only for entries containing both fields.
    # Never export a bare, unverified value as an output signature.
    path, checksum = item.get("path"), item.get("sha256")
    require(isinstance(path, str) and path and isinstance(checksum, str)
            and re.fullmatch(r"[a-f0-9]{64}", checksum), "Impronta di un artefatto non verificabile.")
    return checksum


class MemoryLimitExceeded(ValueError):
    """The runtime confirmed an out-of-memory termination."""


def require_no_oom(metrics):
    if metrics.get("oom_kill_confirmed") or metrics.get("oom_kill_delta") or metrics.get("engine_oom_kill_delta"):
        raise MemoryLimitExceeded("Il motore ha rilevato una terminazione per memoria.")


@dataclass
class Installation:
    app: Path
    cli: list
    backend: str
    commit: str
    image: str
    docker: list
    version: str


def verify_installation(install):
    manifest = read(manifest_path(install.app))
    require(manifest.get("version") == install.version and manifest.get("source_commit") == install.commit,
            "Installazione cambiata durante il collaudo.")


def windows_runtime(app, manifest):
    """Check the WSL binding against the installer without starting the engine."""
    commit = manifest["source_commit"]
    from newpat.experiments.transport import WslDockerTransport
    state = read(app / ".runtime/installer/state.json")
    binding = read(app / ".runtime/backend.json")
    require(state.get("phase") == "ready" and state.get("source_commit") == binding.get("source_commit") == commit
            and binding.get("backend") == "wsl" and binding.get("wsl_distro") == state.get("wsl_distro"),
            "Completa la preparazione WSL della candidata.")
    image = binding["runtime_image"]
    require(image == state.get("resolved_runtime_image"), "Il runtime WSL non corrisponde alla preparazione.")
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "Identità immagine non valida.")
    return WslDockerTransport(binding["wsl_distro"]), image


def windows_installation(app, session, manifest):
    """Prepare a Windows installation whose source identity the caller already checked."""
    transport, image = windows_runtime(app, manifest)
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    cli = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", app / "scripts/windows/run.ps1"]
    with (session / "preparazione.log").open("xb") as log:
        subprocess.run(transport.ensure_command(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                       timeout=300, check=True)
    docker = transport.command(["docker"], {})
    return Installation(app, cli, "wsl", manifest["source_commit"], image, docker, manifest["version"])


def installation(app, session):
    from installed_suite import verify_run  # verify required acceptance helpers before expensive runs
    from installed_workflows import check_plan

    manifest = read_identity(Path(__file__).resolve().parents[1], app)
    commit = manifest["source_commit"]
    if sys.platform == "win32":
        return windows_installation(app, session, manifest), verify_run, check_plan
    if sys.platform == "darwin" and platform.machine() == manifest.get("architecture") == "arm64":
        from newpat.macos_runtime import LimaRuntime
        cli = [app.parent / "NewPat.command"]
        workspace = Path.home() / "Library/Application Support/NewPat-Desktop"
        with (session / "preparazione.log").open("xb") as log:
            subprocess.run([*cli, "--runtime", "prepare"], stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True)
        state = read(workspace / ".runtime/macos/runtime.json")
        require(state.get("source_commit") == commit and state.get("phase") == "ready",
                "Il runtime Lima non corrisponde alla build installata.")
        image = state["runtime_image"]
        docker = LimaRuntime(app, workspace, app.parent / "lima/bin/limactl").docker_command([])
        backend = "lima"
    else:
        raise ValueError("Questa suite richiede Windows 11 x64 o macOS Apple Silicon.")
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "Identità immagine non valida.")
    return Installation(app, cli, backend, commit, image, docker, manifest["version"]), verify_run, check_plan


def bam_indexes(bam):
    found = []
    for ext in (".bai", ".csi"):
        for path in (Path(str(bam) + ext), bam.with_suffix(ext)):
            if path.is_file():
                found.append(path)
                break
    require(found, f"Indice .bai o .csi mancante per {bam.name}.")
    return found


def input_files(samples, reference, dnp, snp):
    result = {"FASTA": reference, "FAI": Path(str(reference) + ".fai"), "DNP-panel": dnp}
    if reference.suffix.lower() in (".gz", ".bgz", ".bgzf"):
        result["GZI"] = Path(str(reference) + ".gzi")
    if snp:
        result["SNP-panel"] = snp
    for alias, bam in samples.items():
        result[alias] = bam
        for index in bam_indexes(bam):
            result[alias + index.suffix] = index
    return result


def snapshot(paths, *, deadline=None):
    out = {}
    for label, path in paths.items():
        require(path.is_file() and path.stat().st_size > 0, "File mancante o vuoto: " + str(path))
        if deadline is None:
            checksum = digest(path)
        else:
            hasher = hashlib.sha256()
            with path.open("rb") as stream:
                while True:
                    bounded_wait(deadline, 0)
                    block = stream.read(4 * 1024 * 1024)
                    if not block:
                        break
                    hasher.update(block)
            checksum = hasher.hexdigest()
        out[label] = {"bytes": path.stat().st_size, "sha256": checksum}
    return out


def command(install, session, name, mode, samples, reference, dnp, snp, case):
    cmd = [*install.cli, "--data-dir", str(session / "data"), "--runs-dir", str(session / "runs"),
           "--performance-diagnostics", "--execution-mode", "serial" if mode == "serial" else "auto"]
    if mode.startswith("cap"):
        cmd.extend(["--max-workers", str(int(mode[3:]))])
    cmd += ["workflow", "analyze", "--caller", "dnp" if case == "id16" else "both",
            "--reference", str(reference), "--dnp-panel", str(dnp), "--run-name", name]
    if case == "id16":
        cmd += ["--dnp-analyses", "contamination"]
    else:
        cmd += ["--snp-panel", str(snp)]
    for alias, path in samples.items():
        cmd += ["--sample", alias, str(path)]
    return cmd


def check_client_identity(record, install):
    source = record["source"]
    require(record["runtime"]["backend"] == install.backend and source["newpat_version"] == install.version,
            "Backend o versione inattesi.")
    release = source.get("release")
    if install.backend == "lima" and release is None:
        # The Mac PKG uses its distribution manifest instead of release.json.
        # project_evidence records release=null and the installed client file hashes.
        manifest = read(manifest_path(install.app))
        hashes = source.get("file_sha256")
        expected = manifest.get("source_sha256")
        require(manifest.get("source_commit") == install.commit and isinstance(expected, dict)
                and isinstance(hashes, dict) and "pyproject.toml" in hashes
                and all(path in expected and expected[path] == digest for path, digest in hashes.items()),
                "Le impronte del client Mac non corrispondono alla build installata.")
    else:
        git = release.get("source_git") if isinstance(release, dict) else None
        require(isinstance(git, dict) and git.get("commit") == install.commit,
                "Il commit del run non corrisponde alla build installata.")


def scientific_signatures(run, samples, case, install, mode, helpers, *, reference, dnp_panel, snp_panel):
    verify_run, check_plan = helpers
    verify_run(run, install.image)
    record = read(run / "run.json")
    expected_mode = "serial" if mode == "serial" else "auto"
    opts = record["execution_options"]
    require(opts["execution_mode"] == expected_mode and opts["performance_diagnostics"]
            and opts.get("max_workers") == (int(mode[3:]) if mode.startswith("cap") else None),
            "Il motore non ha eseguito il profilo richiesto.")
    check_client_identity(record, install)
    workflows = ["dnp-call", "contamination"] if case == "id16" else ["dnp-call", *["snp-call"] * len(samples)]
    root, plan, state = check_plan(run, workflows)
    require([s["id"] for s in plan["samples"]] == list(samples), "Identità dei campioni diversa dal piano.")
    mounts = {m["container_path"]: Path(m["host_path"]).resolve() for m in record["input_mounts"] if m["read_only"]}
    for sample in plan["samples"]:
        require(mounts.get(sample["path"]) == samples[sample["id"]].resolve(), "BAM diverso dal campione richiesto.")
    panels = {"dnp-call": dnp_panel, "snp-call": snp_panel}
    for step in plan["steps"]:
        if step["workflow"] in panels:
            inputs = step["inputs"]
            require(mounts.get(inputs["reference"]) == reference and mounts.get(inputs["panel"]) == panels[step["workflow"]],
                    "Il riferimento o il pannello usato nel calcolo non corrisponde alla prova richiesta.")
    tables, settings = {}, {}
    for step in state["steps"]:
        kind = step["workflow"].split("-")[0]
        applied = read(root / "steps" / step["id"] / "output/scientific-settings.json")["parameters"]
        settings[step["id"]] = applied
        if kind in ("dnp", "snp"):
            require(applied.get("max_depth") == 2147483647, "La profondità massima non corrisponde alla candidata.")
        artifacts = step["artifacts"]
        for item in artifacts[kind + "-tables"]:
            key = kind + "/" + item["sample"]
            require(key not in tables and item["sample"] in samples, "Tabella duplicata o campione inatteso.")
            # check_plan verified the retained bytes. Artificial reads also give a known numerical oracle.
            if case == "synthetic":
                check_synthetic_calls(item["sample"], kind, root / item["path"])
            tables[key] = artifact_digest(item)
        if kind == "contamination":
            tables["contamination-summary"] = artifact_digest(artifacts["summary"])
    kinds = ("dnp", "contamination") if case == "id16" else ("dnp", "snp")
    expected = {kind + "/" + alias for kind in kinds for alias in samples}
    if case == "id16":
        expected.add("contamination-summary")
    require(expected == tables.keys(), "Tabella scientifica richiesta mancante.")
    return {"tables": tables, "settings": settings}


def cancel_wave(install, session, handles):
    # Only this suite's named runs and process groups are touched.
    for name, proc in handles.items():
        if proc.poll() is not None:
            continue
        try:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        run = session / "runs" / name
        if (run / "run.json").is_file():
            try:
                with (session / (name + ".stop.log")).open("ab") as log:
                    subprocess.run([*install.cli, "--runs-dir", str(run.parent), "runs", "stop",
                                    "--run", str(run), "--yes", "--json"], stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, timeout=45)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"Controlla lo stato del run {name}: {exc}", flush=True)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def execute_wave(install, session, jobs, *, deadline=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("NEWPAT_", "NIPAT_", "PYTHON"))}
    handles, starts, done = {}, {}, {}
    groups = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    start = time.perf_counter()
    heartbeat = start + 30
    try:
        for name, cmd in jobs:
            bounded_wait(deadline, 0)
            with (session / (name + ".log")).open("xb") as log:
                starts[name] = time.perf_counter()
                handles[name] = subprocess.Popen(cmd, cwd=session, env=env, stdin=subprocess.DEVNULL,
                                                 stdout=log, stderr=log, **groups)
        while len(done) != len(handles):
            now = time.perf_counter()
            for name, proc in handles.items():
                if name not in done and proc.poll() is not None:
                    done[name] = (proc.returncode, round(now - starts[name], 3))
            if now >= heartbeat:
                print(f"  {now-start:.0f} s · attivi: {', '.join(k for k in handles if k not in done)}", flush=True)
                heartbeat = now + 30
            if len(done) != len(handles):
                time.sleep(bounded_wait(deadline, 0.2))
    except BaseException:
        cancel_wave(install, session, handles)
        raise
    return done, round(time.perf_counter() - start, 3)


def save(session, report):
    tmp = session / "report.tmp"
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(session / "report.json")


def compare(report):
    """Pair exact outputs and effective parameters within a workload, even in alternating mode order."""
    for case in {r["case"] for r in report["runs"]}:
        rows = [r for r in report["runs"] if r["case"] == case]
        base = next((r.get("signatures") for r in rows if r["mode"] == "serial" and r.get("signatures")), None)
        for row in rows:
            row["parity"] = "UNVERIFIED" if not base or not row.get("signatures") else (
                "MATCH" if row["signatures"] == base else "DIFFERENT")


def summary(session, report):
    compare(report)
    by_mode = {}
    for run in report["runs"]:
        by_mode.setdefault((run["case"], run["mode"]), []).append(run)
    columns = (
        "case", "mode", "runs", "scientific_outputs_verified", "telemetry_status", "phase_timing_status", "single_run_wall_seconds",
        "batch_wall_seconds", "speedup_vs_serial", "throughput_vs_isolated_auto",
        "peak_overlapping_engines", "engine_overlap_seconds", "peak_cpu_active_interval_experiments",
        "cpu_active_interval_overlap_seconds", "dnp_pileup_seconds", "dnp_index_seconds", "dnp_r_seconds",
        "peak_dnp_samtools", "peak_dnp_r", "peak_snp_sample_steps", "mean_cpu_cores", "peak_kernel_memory_mib",
        "peak_sampled_memory_mib", "dnp_alignment_index_seconds", "snp_max_alignment_index_seconds",
    )
    rows = []
    for wave in report["waves"]:
        case, mode = wave["case"], wave["mode"]
        runs = by_mode[case, mode]
        row = dict(case=case, mode=mode, runs=len(runs), scientific_outputs_verified=wave["verified"],
                   telemetry_status=wave["telemetry_status"], phase_timing_status=wave["phase_timing_status"])
        for key in ("peak_overlapping_engines", "engine_overlap_seconds",
                    "peak_cpu_active_interval_experiments", "cpu_active_interval_overlap_seconds"):
            row[key] = wave.get(key)
        if mode == "dual":
            solo = by_mode.get((case, "auto"), [])
            wave["throughput_vs_isolated_auto"] = None
            if (wave["verified"] and wave["wall_seconds"] and len(solo) == 1
                    and solo[0]["execution"] == "PASS" and solo[0]["parity"] == "MATCH"):
                wave["throughput_vs_isolated_auto"] = round(len(runs) * solo[0]["wall_seconds"] / wave["wall_seconds"], 3)
            row.update(batch_wall_seconds=wave["wall_seconds"],
                       throughput_vs_isolated_auto=wave["throughput_vs_isolated_auto"])
        else:
            run, = runs
            elapsed = run["wall_seconds"]
            metrics = run["metrics"]
            dnp = next((step for step in metrics["steps"] if step["kind"] == "dnp-call"), {})
            snp_indexes = [s.get("alignment_index_seconds") for s in metrics["steps"] if s["kind"] == "snp-call"]
            row.update(single_run_wall_seconds=elapsed, dnp_pileup_seconds=dnp.get("pileup_seconds"),
                       dnp_alignment_index_seconds=dnp.get("alignment_index_seconds"),
                       snp_max_alignment_index_seconds=max(snp_indexes) if snp_indexes and None not in snp_indexes else None,
                       dnp_index_seconds=dnp.get("index_seconds"), dnp_r_seconds=dnp.get("r_seconds"),
                       peak_dnp_samtools=dnp.get("observed_samtools"), peak_dnp_r=dnp.get("observed_r"),
                       peak_snp_sample_steps=metrics.get("peak_overlapping_snp_steps"),
                       mean_cpu_cores=metrics.get("mean_container_cpu_cores"),
                       peak_kernel_memory_mib=metrics.get("memory_kernel_peak_mib"),
                       peak_sampled_memory_mib=metrics.get("memory_sampled_mib"))
            serial = by_mode.get((case, "serial"), [])
            if wave["verified"] and elapsed and len(serial) == 1 and serial[0]["parity"] == "MATCH":
                row["speedup_vs_serial"] = round(serial[0]["wall_seconds"] / elapsed, 3)
        rows.append(row)
    report["summary"] = rows
    with (session / "confronto.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, columns)
        writer.writeheader()
        writer.writerows(rows)


def schedule():
    return (("id16", "serial"), ("id16", "auto"), ("synthetic", "serial"), ("synthetic", "auto"),
            ("synthetic", "cap2"), ("synthetic", "dual"))


def run(args, session, report):
    app = args.app.resolve()
    if app.suffix == ".app":
        app = app / "Contents/Resources/app"
    sys.path[:0] = [str(app / "src"), str(app / "scripts/acceptance")]
    real_bam = args.id16.expanduser().resolve(strict=True)
    require(real_bam.name.casefold() == "id16_11.bam", "Seleziona il campione ID16_11.bam.")
    reference = args.reference.expanduser().resolve(strict=True)
    dnp = args.dnp_panel.expanduser().resolve(strict=True)
    real_samples = {"ID16": real_bam}
    files = input_files(real_samples, reference, dnp, None)
    durations = report["preparation_seconds"] = {}
    start = time.perf_counter()
    install, verify_run, check_plan = installation(app, session)
    durations["runtime"] = round(time.perf_counter() - start, 3)
    report.update(version=install.version, commit=install.commit, runtime_image=install.image, backend=install.backend)
    data = session / "data"
    data.mkdir()
    print("Preparazione del riferimento, dei pannelli e dei due BAM artificiali…", flush=True)
    start = time.perf_counter()
    synth_ref, synth_dnp, synth_snp, synth_samples = prepare_synthetic(
        data, docker_prefix=install.docker, runtime_image=install.image)
    require(list(synth_samples) == ["SYN01", "SYN02"], "La generazione deve produrre i due campioni sintetici attesi.")
    synth_files = input_files(synth_samples, synth_ref, synth_dnp, synth_snp)
    require(all(path.resolve().is_relative_to(data) for path in synth_files.values()),
            "I file sintetici devono appartenere alla sessione corrente.")
    durations["synthetic_generation"] = round(time.perf_counter() - start, 3)
    files.update({"synthetic/" + label: path for label, path in synth_files.items()})
    print("Verifica delle impronte di BAM, indici, FASTA e pannelli, fuori dai tempi delle analisi…", flush=True)
    start = time.perf_counter()
    before = snapshot(files)
    durations["input_hashes_before"] = round(time.perf_counter() - start, 3)
    report["inputs"] = before
    report["inputs_unchanged"] = None
    save(session, report)
    workloads = {"id16": (real_samples, reference, dnp, None),
                 "synthetic": (synth_samples, synth_ref, synth_dnp, synth_snp)}
    try:
        print("Controllo iniziale sul trio sintetico…", flush=True)
        report["synthetic_family"] = {"status": "IN_CORSO"}
        save(session, report)
        try:
            report["synthetic_family"] = run_downstream(
                install, session, execute_wave=execute_wave, check_client_identity=check_client_identity)
        except KeyboardInterrupt:
            report["synthetic_family"]["status"] = "INTERROTTO"
            raise
        except Exception:
            report["synthetic_family"]["status"] = "FAIL"
            raise
        save(session, report)
        for case, mode in schedule():
            selected, ref, dnp_panel, snp_panel = workloads[case]
            names = [f"{case}-{mode}-{i+1}" for i in range(2 if mode == "dual" else 1)]
            jobs = [(n, command(install, session, n, mode, selected, ref, dnp_panel, snp_panel, case)) for n in names]
            print("Avvio " + ", ".join(names), flush=True)
            done, wall = execute_wave(install, session, jobs)
            metrics = []
            errors = []
            wave_rows = []
            for name in names:
                code, elapsed = done[name]
                folder = session / "runs" / name
                measured = read_run_metrics(folder)
                metrics.append(measured)
                row = dict(name=name, case=case, mode=mode, samples=list(selected), exit_code=code, wall_seconds=elapsed,
                           execution="FAIL", metrics=measured, parity="UNVERIFIED")
                wave_rows.append(row)
                report["runs"].append(row)
                try:
                    require(code == 0, f"{name}: il client è terminato con codice {code}.")
                    require(not measured["restored_snp_probe"] and
                            not any("restored" in step["alignment_index_actions"] for step in measured["steps"]),
                            "Il collaudo ha usato un indice di un altro esperimento.")
                    row["signatures"] = scientific_signatures(folder, selected, case, install, mode, (verify_run, check_plan),
                                                              reference=ref, dnp_panel=dnp_panel, snp_panel=snp_panel)
                    require_no_oom(measured)
                    row["execution"] = "PASS"
                except (ValueError, AssertionError, OSError, KeyError) as exc:
                    errors.append(f"{name}: {exc}")
            compare(report)
            wave = dict(case=case, mode=mode, wall_seconds=wall, **wave_metrics(metrics))
            statuses = {m["telemetry_status"] for m in metrics}
            health = next(iter(statuses)) if len(statuses) == 1 else "partial"
            if health == "complete" and (wave["engine_intervals_observed"] != len(metrics) or
                    any(m.get("mean_container_cpu_cores") is None or
                        (m.get("memory_kernel_peak_mib") is None and m.get("memory_sampled_mib") is None) for m in metrics)):
                health = "partial"
            wave["telemetry_status"] = health
            timings = {m["phase_timing_status"] for m in metrics}
            wave["phase_timing_status"] = next(iter(timings)) if len(timings) == 1 else "partial"
            wave["verified"] = all(row["parity"] == "MATCH" for row in wave_rows) and not errors
            report["waves"].append(wave)
            save(session, report)
            if errors:
                raise ValueError(" ".join(errors))
            require(all(row.get("parity") != "DIFFERENT" for row in report["runs"]),
                    "Le tabelle o le impostazioni effettive differiscono dal riferimento seriale.")
    finally:
        print("Verifica finale delle impronte degli input…", flush=True)
        start = time.perf_counter()
        report["inputs_unchanged"] = snapshot(files) == before
        durations["input_hashes_after"] = round(time.perf_counter() - start, 3)
    require(report["inputs_unchanged"], "Gli input sono cambiati durante il collaudo.")
    verify_installation(install)
    require(all(row["parity"] == "MATCH" for row in report["runs"]), "Riferimento seriale incompleto.")
    complete = all(w["telemetry_status"] == w["phase_timing_status"] == "complete" for w in report["waves"])
    return "PASS" if complete else "TELEMETRIA_INCOMPLETA"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("app", "output", "id16", "reference", "dnp-panel"):
        p.add_argument("--" + key, type=Path, required=True)
    args = p.parse_args(argv)
    start = time.perf_counter()
    session = args.output.expanduser().resolve() / (
        "NewPat-ID16-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    session.mkdir(parents=True)
    report = dict(schema_version=2, version=None, platform=sys.platform, os_release=platform.release(),
                  macos=platform.mac_ver()[0] or None, architecture=platform.machine(), profile="compact-id16",
                  started_utc=datetime.now(timezone.utc).isoformat(),
                  status="IN_CORSO", runs=[], waves=[])
    print(f"Sessione locale: {session}", flush=True)
    save(session, report)
    try:
        report["status"] = run(args, session, report)
    except KeyboardInterrupt:
        report["status"] = "INTERROTTO"
    except Exception as exc:
        # Detailed errors may include private paths or identifiers. Keep them in the local session only.
        import traceback
        (session / "errore-locale.log").write_text(traceback.format_exc(), encoding="utf-8")
        print(f"Errore: {exc}", file=sys.stderr)
        report["status"] = "FAIL"
    finally:
        report["total_wall_seconds"] = round(time.perf_counter() - start, 3)
        summary(session, report)
        save(session, report)
        print(f"{report['status']} · Report condivisibile: {session / 'report.json'}", flush=True)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
