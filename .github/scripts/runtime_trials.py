"""Collect I14/I15 measurements on isolated NewPat installations without performing maintenance."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

from candidate_evidence import file_digest, parse_record, require

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from installer.macos.launch import installation_session
from newpat.errors import NewPatError
from newpat.macos_runtime import LimaRuntime, WORKSPACE_NAME, read_manifest
from newpat.resources import _decode_output


CASES = ("wsl-cold", "wsl-shared", "wsl-retry", "lima-active", "lima-after-exit", "lima-reopened")
PREVIOUS = {"lima-after-exit": "lima-active", "lima-reopened": "lima-after-exit"}


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 8 * 1024**2,
            "Missing or invalid trial input")
    return parse_record(path.read_bytes().decode("utf-8-sig"))


def wsl_target(project, manifest):
    """Match the installation state and the rootfs/path namespace used by the installer."""
    config = read(project / ".runtime/backend.json")
    state = read(project / ".runtime/installer/state.json")
    rootfs = manifest["assets"]["rootfs"]["sha256"]
    require(isinstance(rootfs, str) and re.fullmatch("[0-9a-f]{64}", rootfs), "Invalid rootfs identity")
    directory = Path(config.get("runtime_dir") or Path(os.environ["LOCALAPPDATA"]) / "NewPat-Desktop/wsl")
    require(directory.is_absolute(), "Missing runtime directory")
    folder = hashlib.sha256(str(directory.resolve()).lower().encode()).hexdigest()[:12]
    target = f"NewPat-Desktop-{rootfs[:32]}-{folder}"
    require(config.get("backend") == "wsl" and state.get("phase") == "ready"
            and all(row.get("wsl_distro") == target and row.get("rootfs_sha256") == rootfs
                    and row.get("installation_channel") == "desktop"
                    and row.get("source_commit") == manifest["source_commit"] for row in (state, config))
            and state["runtime_image"] == manifest["runtime_image"] == config["source_runtime_image"]
            and state["resolved_runtime_image"] == config["runtime_image"],
            "WSL registration does not match the installed build")
    return target


def measure_wsl(case, target, executable):
    """Time the settings command with the longer analysis budget. Never request a shutdown."""
    def distributions(*flags):
        raw = subprocess.check_output([str(executable), "--list", *flags, "--quiet"],
                                      stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        return {s.strip().casefold() for s in _decode_output(raw).splitlines() if s.strip()}

    installed = distributions()
    name = target.casefold()
    require(name in installed, "The selected WSL distribution is not registered")
    before = distributions("--running") & installed
    other = before - {name}
    if case != "wsl-retry":
        require(name not in before and bool(other) == (case == "wsl-shared"),
                "Initial WSL state does not match the requested cold or shared trial")
    command = [str(executable), "--distribution", target, "--user", "root", "--exec",
               "/usr/local/bin/newpat-engine", "ensure"]
    start = time.monotonic()
    try:
        code = subprocess.run(command, timeout=240, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode
    except subprocess.TimeoutExpired:
        code = None
    elapsed = time.monotonic() - start
    after = distributions("--running") & installed
    outcome = ("analysis-timeout" if code is None else "ensure-failed" if code or name not in after
               else "ready-after-settings-budget" if elapsed > 30 else "ready-within-settings-budget")
    return dict(observation=outcome, seconds=round(elapsed, 3), exit_code=code,
                running_before=name in before, running_after=name in after,
                other_distributions_before=len(other), other_distributions_still_running=other <= after)


def lease_available():
    """Use the same nonblocking test as the installed maintenance launcher, then release immediately."""
    try:
        with installation_session(exclusive=True):
            return True
    except ValueError as exc:
        if isinstance(exc.__cause__, BlockingIOError):
            return False
        raise


def measure_lima(runtime):
    """Sample the session lock and guest without stopping, deleting or starting a guest."""
    runtime._assert_owned()
    available = lease_available()
    status = runtime._instance_info()["status"]
    ids = set()
    if status == "Running":
        for selector in ("label=org.newpat.product=newpat-desktop", "name=newpat-run-"):
            cmd = runtime.docker_command(["ps", "--no-trunc", "--quiet", "--filter", selector])
            output = subprocess.check_output(cmd, timeout=20, stdin=subprocess.DEVNULL,
                                             stderr=subprocess.PIPE, text=True)
            ids.update(output.split())
        require(all(re.fullmatch("[a-f0-9]{64}", value) for value in ids), "Unknown Docker response")
    require(status in ("Running", "Stopped") and runtime._instance_info()["status"] == status
            and lease_available() == available, "Session or VM changed during sampling. Repeat the measurement.")
    return dict(guest=status, exclusive_lease_available=available, newpat_containers=len(ids),
                container_set_sha256=hashlib.sha256("".join(sorted(ids)).encode()).hexdigest())


def classify_lima(case, current, previous):
    count = current["newpat_containers"]
    free = current["exclusive_lease_available"]
    if case == "lima-active":
        require(count == 1 and not free, "Start a single synthetic run under the normal application lease")
        return "active-control"
    if case == "lima-reopened":
        require(previous["observation"] == "no-residual-container",
                "Confirm the guest is idle in a fresh post-exit measurement before checking recovery")
        return "reopened-observed" if current["guest"] == "Running" and not free and not count else "inconclusive"
    if not free:
        return "lease-still-held"
    if not count:
        return "no-residual-container"
    if current["container_set_sha256"] == previous["container_set_sha256"]:
        return "residual-with-free-lease"
    return "inconclusive"


def collect(args):
    mac = args.case.startswith("lima-")
    require(sys.platform == ("darwin" if mac else "win32"), "Run on the actual target operating system")
    project = args.project.expanduser().resolve(strict=True)
    manifest = read_manifest(project) if mac else read(project / ".distribution/installer-manifest.json")
    require(re.fullmatch("[a-f0-9]{40}", manifest["source_commit"])
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manifest["version"]), "Missing build identity")
    identity = dict(version=manifest["version"], source_commit=manifest["source_commit"],
                    architecture=platform.machine(), os_version=platform.version(),
                    result_sha256=file_digest(args.result, "immutable synthetic control result"))
    previous = None
    if args.previous:
        previous = read(args.previous)
        require(previous.get("schema_version") == 1 and previous.get("scope") == "diagnostic-only"
                and previous["case"] == PREVIOUS[args.case]
                and all(previous.get(k) == v for k, v in identity.items()), "Control result, phase or build changed")
    if mac:
        require(project == Path("/Applications/NewPat.app/Contents/Resources/app")
                and manifest["architecture"] == platform.machine(), "Use the installed native NewPat application")
        runtime = LimaRuntime(project, Path.home() / "Library/Application Support" / WORKSPACE_NAME,
                              project.parent / "lima/bin/limactl")
        runtime._state(manifest)
        data = measure_lima(runtime)
        data["observation"] = classify_lima(args.case, data, previous)
    else:
        data = measure_wsl(args.case, wsl_target(project, manifest), Path(os.environ["WINDIR"]) / "System32/wsl.exe")
    require(file_digest(args.result, "control result") == identity["result_sha256"], "Control result changed")
    return dict(schema_version=1, case=args.case, measured_at=datetime.now(timezone.utc).isoformat(),
                scope="diagnostic-only", **identity, **data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=CASES,
                        help="WSL cases start only the installed NewPat engine. Lima cases sample an existing VM.")
    parser.add_argument("--project", type=Path, required=True, help="Installed project containing .distribution")
    parser.add_argument("--result", type=Path, required=True, help="Prior immutable synthetic output")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.previous) != (args.case in PREVIOUS):
        parser.error("--previous is required only for lima-after-exit and lima-reopened")
    try:
        require(not args.output.exists(), "Use a new report path")
        data = collect(args)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(json.dumps(data, indent=2) + "\n")
        print(data["observation"])
    except (OSError, KeyError, ValueError, TypeError, NewPatError, subprocess.SubprocessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
