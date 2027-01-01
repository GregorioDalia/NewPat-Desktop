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


def _commands(app, build, files, deadline):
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
