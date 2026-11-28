"""Measure the installed NewPat on local research BAMs and generated reference-only reads."""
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
import statistics
import subprocess
import sys
import time
import uuid

# The embedded Windows Python and the Mac launcher run in isolated mode (-I).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from measurements import read_run_metrics, wave_metrics
from synthetic import prepare_synthetic
from technical_panel import derive_snp

VERSION = "0.9.100"


def read(path):
    return json.loads(path.read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest_path(app):
    name = "macos-manifest.json" if sys.platform == "darwin" else "installer-manifest.json"
    return app / ".distribution" / name


@dataclass
class Installation:
    app: Path
    cli: list
    backend: str
    commit: str
    image: str
    docker: list


def installation(app, session):
    from installed_suite import verify_run  # verify required acceptance helpers before expensive runs
    from installed_workflows import check_plan

    manifest = read(manifest_path(app))
    commit = manifest.get("source_commit", "")
    require(manifest.get("version") == VERSION and re.fullmatch("[0-9a-f]{40}", commit),
            "Il manifest deve identificare l’installazione NewPat " + VERSION)
    if sys.platform == "win32":
        from newpat.experiments.transport import WslDockerTransport
        state = read(app / ".runtime/installer/state.json")
        binding = read(app / ".runtime/backend.json")
        require(state.get("phase") == "ready" and state.get("source_commit") == binding.get("source_commit") == commit
                and binding.get("backend") == "wsl" and binding.get("wsl_distro") == state.get("wsl_distro"),
                "Completa la preparazione WSL della candidata.")
        image = binding["runtime_image"]
        require(image == state.get("resolved_runtime_image"), "Il runtime WSL non corrisponde alla preparazione.")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        cli = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", app / "scripts/windows/run.ps1"]
        transport = WslDockerTransport(binding["wsl_distro"])
        with (session / "preparazione.log").open("xb") as log:
            subprocess.run(transport.ensure_command(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                           timeout=300, check=True)
        docker = transport.command(["docker"], {})
        backend = "wsl"
    elif sys.platform == "darwin" and platform.machine() == manifest.get("architecture") == "arm64":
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
    return Installation(app, cli, backend, commit, image, docker), verify_run, check_plan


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


def snapshot(paths):
    out = {}
    for label, path in paths.items():
        require(path.is_file() and path.stat().st_size > 0, "File mancante o vuoto: " + str(path))
        out[label] = {"bytes": path.stat().st_size, "sha256": digest(path)}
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


def scientific_signatures(run, samples, case, install, mode, helpers):
    verify_run, check_plan = helpers
    verify_run(run, install.image)
    record = read(run / "run.json")
    expected_mode = "serial" if mode == "serial" else "auto"
    opts = record["execution_options"]
    require(opts["execution_mode"] == expected_mode and opts["performance_diagnostics"]
            and opts.get("max_workers") == (int(mode[3:]) if mode.startswith("cap") else None),
            "Il motore non ha eseguito il profilo richiesto.")
    source = record["source"]
    require(record["runtime"]["backend"] == install.backend and source["newpat_version"] == VERSION,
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
    workflows = ["dnp-call", "contamination"] if case == "id16" else ["dnp-call", *["snp-call"] * len(samples)]
    root, plan, state = check_plan(run, workflows)
    require([s["id"] for s in plan["samples"]] == list(samples), "Identità dei campioni diversa dal piano.")
    mounts = {m["container_path"]: Path(m["host_path"]).resolve() for m in record["input_mounts"] if m["read_only"]}
    for sample in plan["samples"]:
        require(mounts.get(sample["path"]) == samples[sample["id"]].resolve(), "BAM diverso dal campione richiesto.")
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
            # check_plan checked the actual bytes of each retained artifact.
            tables[key] = item["sha256"]
        if kind == "contamination":
            tables["contamination-summary"] = artifacts["summary"]["sha256"]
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


def execute_wave(install, session, jobs):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("NEWPAT_", "NIPAT_", "PYTHON"))}
    handles, starts, done = {}, {}, {}
    groups = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    start = time.perf_counter()
    heartbeat = start + 30
    try:
        for name, cmd in jobs:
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
                time.sleep(0.2)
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
    groups = {}
    for row in report["runs"]:
        if row["execution"] == "PASS" and row["parity"] == "MATCH":
            groups.setdefault((row["case"], row["mode"]), []).append(row)
    rows = []
    for (case, mode), runs in sorted(groups.items()):
        if mode == "dual":
            continue  # parallel wave throughput is reported separately
        med = statistics.median(r["wall_seconds"] for r in runs)
        serial = groups.get((case, "serial"))
        metrics = [r["metrics"] for r in runs]
        dnp = [step for m in metrics for step in m["steps"] if step["kind"] == "dnp-call"]
        def aggregate(records, key, reducer):
            values = [r[key] for r in records if r.get(key) is not None]
            return round(reducer(values), 3) if values else None
        rows.append(dict(case=case, mode=mode, runs=len(runs), median_seconds=round(med, 3),
                         speedup_vs_serial=round(statistics.median(r["wall_seconds"] for r in serial) / med, 3)
                         if med and serial else None,
                         median_dnp_pileup_seconds=aggregate(dnp, "pileup_seconds", statistics.median),
                         median_dnp_index_seconds=aggregate(dnp, "index_seconds", statistics.median),
                         median_dnp_r_seconds=aggregate(dnp, "r_seconds", statistics.median),
                         peak_dnp_samtools=aggregate(dnp, "observed_samtools", max),
                         peak_dnp_r=aggregate(dnp, "observed_r", max),
                         peak_snp_sample_steps=aggregate(metrics, "peak_overlapping_snp_steps", max),
                         median_cpu_cores=aggregate(metrics, "mean_container_cpu_cores", statistics.median),
                         peak_kernel_memory_mib=aggregate(metrics, "memory_kernel_peak_mib", max)))
    report["summary"] = rows
    for wave in report["waves"]:
        if wave["mode"] == "dual":
            solo = groups.get((wave["case"], "auto"))
            wave["throughput_vs_isolated_auto"] = (
                round(2 * statistics.median(r["wall_seconds"] for r in solo) / wave["wall_seconds"], 3)
                if solo and wave["wall_seconds"] and wave.get("verified") else None)
    with (session / "confronto.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]) if rows else ["case", "mode", "runs", "median_seconds", "speedup_vs_serial"])
        writer.writeheader()
        writer.writerows(rows)


def schedule(profile, repeats, worker_caps=(2,)):
    cases = ["id16"] if profile == "quick" else ["id16", "pair", "mixed"]
    for rep in range(repeats):
        modes = ["serial", "auto"]
        if profile == "extended":
            modes.extend("cap" + str(cap) for cap in worker_caps)
        offset = rep % len(modes)
        for case in cases:
            for mode in modes[offset:] + modes[:offset]:
                yield rep + 1, case, mode
        if profile == "extended":
            yield rep + 1, "pair", "dual"


def run(args, session, report):
    app = args.app.resolve()
    if app.suffix == ".app":
        app = app / "Contents/Resources/app"
    sys.path[:0] = [str(app / "src"), str(app / "scripts/acceptance")]
    install, verify_run, check_plan = installation(app, session)
    report.update(commit=install.commit, runtime_image=install.image, backend=install.backend)
    data = session / "data"
    data.mkdir()
    samples = {"ID16": args.id16.resolve(strict=True)}
    reference, dnp = args.reference.resolve(strict=True), args.dnp_panel.resolve(strict=True)
    snp = None
    if args.profile != "quick":
        require(args.id22, "Seleziona anche il BAM ID22 per questo profilo.")
        samples["ID22"] = args.id22.resolve(strict=True)
        require(not os.path.samefile(samples["ID16"], samples["ID22"]), "ID16 e ID22 devono essere due BAM distinti.")
        if args.snp_panel:
            snp = args.snp_panel.resolve(strict=True)
            report["snp_panel"] = "supplied"
        else:
            snp = data / "pannello-SNP-tecnico.tsv"
            report["derived_snp_sites"] = derive_snp(dnp, snp)
            report["snp_panel"] = "derived-from-dnp"
    files = input_files(samples, reference, dnp, snp)
    print("Verifica delle impronte di BAM, indici, FASTA e pannelli, fuori dai tempi del benchmark…", flush=True)
    before = snapshot(files)
    if args.profile != "quick":
        require(before["ID16"]["sha256"] != before["ID22"]["sha256"], "I due BAM selezionati hanno la stessa impronta.")
        synthetic = prepare_synthetic(data, reference, dnp, snp, template_bam=samples["ID16"],
                                      docker_prefix=install.docker, runtime_image=install.image)
        require(len(synthetic) == 2, "Attesi due BAM sintetici.")
        for alias, bam in zip(("SYN01", "SYN02"), synthetic):
            samples[alias] = bam
            extra = {alias: bam, **{alias + i.suffix: i for i in bam_indexes(bam)}}
            before.update(snapshot(extra))
            files.update(extra)
    report["inputs"] = before
    report["inputs_unchanged"] = None
    save(session, report)
    try:
        for rep, case, mode in schedule(args.profile, args.repeats, args.worker_caps):
            labels = {"id16": ["ID16"], "pair": ["ID16", "ID22"], "mixed": list(samples)}[case]
            selected = {label: samples[label] for label in labels}
            names = [f"r{rep:02}-{case}-{mode}-{i+1}" for i in range(2 if mode == "dual" else 1)]
            jobs = [(n, command(install, session, n, mode, selected, reference, dnp, snp, case)) for n in names]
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
                row = dict(name=name, case=case, mode=mode, repeat=rep, exit_code=code, wall_seconds=elapsed,
                           execution="FAIL", metrics=measured, parity="UNVERIFIED")
                wave_rows.append(row)
                report["runs"].append(row)
                try:
                    require(code == 0, f"{name}: il client è terminato con codice {code}.")
                    row["signatures"] = scientific_signatures(folder, selected, case, install, mode, (verify_run, check_plan))
                    require(not measured.get("oom_kill_confirmed") and not measured.get("oom_kill_delta")
                            and not measured.get("engine_oom_kill_delta"), "Il motore ha rilevato una terminazione per memoria.")
                    row["execution"] = "PASS"
                except (ValueError, AssertionError, OSError, KeyError) as exc:
                    errors.append(f"{name}: {exc}")
            compare(report)
            wave = dict(case=case, mode=mode, repeat=rep, wall_seconds=wall, **wave_metrics(metrics))
            wave["verified"] = all(row["parity"] == "MATCH" for row in wave_rows) and not errors
            report["waves"].append(wave)
            save(session, report)
            if errors:
                raise ValueError(" ".join(errors))
            require(all(row.get("parity") != "DIFFERENT" for row in report["runs"]),
                    "Le tabelle o le impostazioni effettive differiscono dal riferimento seriale.")
    finally:
        print("Verifica finale delle impronte degli input…", flush=True)
        report["inputs_unchanged"] = snapshot(files) == before
    require(report["inputs_unchanged"], "Gli input sono cambiati durante il collaudo.")
    require(read(manifest_path(app))["source_commit"] == install.commit, "Installazione cambiata durante il collaudo.")
    require(all(row["parity"] == "MATCH" for row in report["runs"]), "Riferimento seriale incompleto.")
    statuses = [r["metrics"]["telemetry_status"] for r in report["runs"]]
    return "PASS" if all(s == "complete" for s in statuses) else "TELEMETRIA_INCOMPLETA"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("app", "output", "id16", "id22", "reference", "dnp-panel", "snp-panel"):
        p.add_argument("--" + key, type=Path, required=key not in ("id22", "snp-panel"))
    p.add_argument("--profile", choices=("quick", "standard", "extended"), default="standard")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--worker-caps", nargs="+", type=int, default=[2],
                   help="profili con un limite di worker, per --profile extended; esempio: --worker-caps 2 4")
    args = p.parse_args(argv)
    if any(n < 2 or n > 32 for n in args.worker_caps) or len(set(args.worker_caps)) != len(args.worker_caps):
        p.error("--worker-caps richiede numeri distinti tra 2 e 32")
    if not 1 <= args.repeats <= 20:
        p.error("--repeats deve essere compreso tra 1 e 20")
    session = args.output.expanduser().resolve() / ("Benchmark-NewPat-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    session.mkdir(parents=True)
    report = dict(schema_version=1, version=VERSION, platform=sys.platform, os_release=platform.release(),
                  macos=platform.mac_ver()[0] or None, architecture=platform.machine(), profile=args.profile,
                  repeats=args.repeats, started_utc=datetime.now(timezone.utc).isoformat(),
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
        summary(session, report)
        save(session, report)
        print(f"{report['status']} · Report condivisibile: {session / 'report.json'}", flush=True)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
