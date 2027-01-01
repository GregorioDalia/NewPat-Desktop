"""Bounded post-comparison measurements. Neither paths nor digests leave the PC."""
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time

import field_benchmark as bench


LENGTH = 32 * 1024**2
_ROUTES = ("windows", "wsl", "container")
_SIZES = ("16k_first", "1m_first", "1m_repeat", "16k_repeat")


def _commands(app, build, files, deadline, *, preparation=False):
    manifest = bench.read_identity(Path(__file__).resolve().parents[1], app)
    transport, image = bench.windows_runtime(app, manifest)
    bench.require((manifest["source_commit"], image) == (build["commit"], build["image"]),
                  "Installazione cambiata dopo le prove.")
    translated = []
    for path in files:
        # Each wslpath call already has a 30 s timeout.
        if deadline - time.monotonic() < 32:
            raise bench.TimeBudgetExpired
        mapped = transport.host_path(path)
        bench.require(not any(c in mapped for c in ',"'), "Percorso non utilizzabile per la misura.")
        translated.append(mapped)
    targets = ["/input.bam", "/reference.fa"]
    docker = ["docker", "run", "--rm", "--pull=never", "--interactive", "--network=none",
              "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"]
    if preparation:
        targets.append("/reference.fa.fai")
        docker.extend(["--cpus=9", "--memory=2048m", "--pids-limit=32",
                       "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=1m,mode=1777"])
    for source, target in zip(translated, targets, strict=True):
        docker.extend(["--mount", f"type=bind,src={source},dst={target},readonly"])
    docker.extend(["--entrypoint", "/usr/bin/python3", image])
    return (([sys.executable], files),
            (["wsl.exe", "--distribution", transport.distro, "--exec", "/usr/bin/python3"], translated),
            (transport.command(docker, {}), targets))


def _measure(command, paths, deadline):
    limit = int(bench.bounded_wait(deadline, 25))
    if limit < 4:
        raise bench.TimeBudgetExpired
    args = [*command, "-I", "-B", "-S", "-", str(limit - 2), str(LENGTH), *paths]
    worker = Path(__file__).with_name("read_sample.py").read_bytes()
    result = subprocess.run(args, input=worker, capture_output=True, timeout=limit, check=True)
    return json.loads(result.stdout)


def run(app, request, build, deadline):
    from newpat.errors import NewPatError

    stop = min(deadline, time.monotonic() + 90)
    result = {"status": "NON_DISPONIBILE", "sample_bytes": LENGTH}
    try:
        files = [request.bam[0], request.reference]
        commands = _commands(app, build, files, stop)
        measurements = {}
        hashes = {}
        for route, (command, paths) in zip(_ROUTES, commands, strict=True):
            rows = _measure(command, paths, stop)
            timings = {}
            for kind, samples in zip(("bam", "fasta"), rows, strict=True):
                timings[kind] = {}
                for name, (digest, seconds) in zip(_SIZES, samples, strict=True):
                    if (not re.fullmatch("[0-9a-f]{64}", digest) or type(seconds) not in (int, float)
                            or not math.isfinite(seconds) or seconds <= 0):
                        return result
                    if hashes.setdefault(kind, digest) != digest:
                        return {**result, "status": "DATI_DIVERSI"}
                    timings[kind][name] = seconds
            measurements[route] = timings
        result.update(status="PASS", read_seconds=measurements)
    except (bench.TimeBudgetExpired, subprocess.TimeoutExpired):
        result["status"] = "TEMPO_ESAURITO"
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, NewPatError):
        # Optional diagnostic, separate from the correctness/timing verdict.
        pass
    return result


def compare_preparation(app, request, report, deadline):
    """Time two order-balanced pairs without changing the installed workflow."""
    from newpat.errors import NewPatError

    unavailable = {"status": "NON_DISPONIBILE"}
    expired = {"status": "TEMPO_ESAURITO"}
    try:
        trials = [r for r in report["trials"] if r["stage"] == "paired" and r["arm"] == "candidate"]
        # Match the checked index and reference settings, within the observed
        # CPU and memory envelope. Never relax the budget to run a diagnostic.
        if not trials or any(
                min(r["budget"]["worker_ceiling"], r["budget"]["cpu_limit"]) < 9
                or r["budget"]["memory_budget_mib"] < 2048
                or r["steps"][0].get("index_max_extra_threads") != 4
                or r["steps"][0].get("index_screen") not in ("clear", "review")
                or r["steps"][0].get("reference_readers") != 2 for r in trials):
            return unavailable
        stop = min(deadline, time.monotonic() + 240)
        files = [request.bam[0], request.reference, Path(str(request.reference) + ".fai")]
        build = report["builds"]["candidate"]
        command, targets = _commands(app, build, files, stop, preparation=True)[-1]
        limit = int(bench.bounded_wait(stop, 240))
        if limit < 30:
            return expired
        worker = Path(__file__).with_name("preparation_probe.py").read_bytes()
        args = [*command, "-I", "-B", "-S", "-", str(limit - 3), *targets]
        result = subprocess.run(args, input=worker, capture_output=True, timeout=limit)
        if result.returncode:
            return expired if result.returncode == 124 else unavailable
        data = json.loads(result.stdout)
        if data["status"] == "DATI_DIVERSI":
            return {"status": "DATI_DIVERSI"}
        seconds = data["seconds"]
        if (data["status"] != "PASS" or not isinstance(seconds, list) or len(seconds) != 4
                or any(type(n) not in (int, float) or not 0 < n < limit for n in seconds)
                or sum(seconds) > limit):
            return unavailable
        serial, parallel, parallel2, serial2 = seconds
        return {"status": "PASS", "serial_seconds": [serial, serial2],
                "parallel_seconds": [parallel, parallel2],
                "delta_seconds": [parallel - serial, parallel2 - serial2]}
    except (bench.TimeBudgetExpired, subprocess.TimeoutExpired):
        return expired
    except (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.CalledProcessError, NewPatError):
        return unavailable
