"""Select scientific integration checks without ever skipping the required CI gate."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from native_evidence import SUPPORT as NATIVE_SUITE_SUPPORT

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.distribution_support import source_files

LAYERS = ("client", "scientific", "runtime", "packaging")
ACCEPTANCE_PATH = re.compile(r"\.github/release-acceptance/v[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?\.json")
IMAGE_NOTICES = {"LICENSE", "THIRD_PARTY_NOTICES.md"}
DOCUMENTATION = {
    "README.md", "OVERVIEW.md", ".github/RELEASE.md", "assets/branding/README.md", "engine/README.md",
    "scientific/README.md", "scientific/vendor/DNPcall/README.md", "tests/r_optimization/README.md",
    "installer/windows/testing-readme.txt", "installer/windows/zip-readme.txt",
    *(f"scientific/vendor/NEWPAT/{module}/README.md" for module in (
        "CPI_from_cffDNA", "CPI_postnatal", "SNPcall", "contamination")),
}


def is_documentation(path):
    # Scope the shortcut to guide directories and reviewed standalone documents.
    # Markdown under scientific inputs, fixture directories or the GUI can be executable input.
    return (path in DOCUMENTATION
            or re.fullmatch(r"docs/(?:archive/)?[^/]+\.md", path) is not None
            or re.fullmatch(r"\.github/release-acceptance/v[0-9]+\.[0-9]+\.[0-9]+-evidence\.md", path) is not None)

# Only reviewed desktop inputs can use the smaller cross-platform suite.
# The browser application and reference catalog also choose inputs for the callers.
PRESENTATION_FILES = {
    "src/newpat/desktop/web/style.css", "src/newpat/desktop/web/i18n.js",
    "src/newpat/desktop/web/index.html", "src/newpat/desktop/web/newpat-wordmark.svg",
    "tests/test_gui_frontend.py", ".github/gui-test-requirements.txt",
}
CALLER_INTEGRATION_FILES = {
    "src/newpat/desktop/web/app.js", "scripts/test_gui_frontend.cjs",
    "src/newpat/desktop/references.py", "src/newpat/desktop/reference_downloads.py", "src/newpat/desktop/reference_imports.py",
    "tests/test_gui_references.py", "tests/test_gui_reference_downloads.py",
}
SMOKE_HARNESS = {
    ".github/scripts/verify_caller_smoke.py", ".github/scripts/verify_caller_edges.py",
    ".github/scripts/test_verify_caller_smoke.py",
}

SCIENTIFIC_PREFIXES = ("src/", "scientific/", "docker/", "engine/", "tests/")
SCIENTIFIC_FILES = {
    "compose.yaml", "config/defaults.toml", "pyproject.toml", ".dockerignore", "LICENSE", "THIRD_PARTY_NOTICES.md",
    "scripts/scientific_worker_evidence.py",
    ".github/workflows/ci.yml", ".github/workflows/windows-installer.yml",
    ".github/scripts/ci_changes.py", ".github/scripts/test_ci_changes.py",
    ".github/scripts/ci_control.py", ".github/scripts/test_ci_control.py",
    ".github/scripts/test_r_equivalence_ci.py",
    ".github/scripts/check_native_r.py", ".github/scripts/qualification_evidence.py",
    ".github/scripts/native_evidence.py", ".github/scripts/test_native_evidence.py",
    ".github/scripts/test_qualification_evidence.py", ".github/scripts/release_acceptance.py",
    ".github/scripts/release_layout.py", ".github/scripts/candidate_evidence.py",
    ".github/scripts/test_release_acceptance.py", ".github/scripts/test_candidate_evidence.py",
    ".github/scripts/installer_science_wait.py", ".github/scripts/test_installer_science_wait.py",
    ".github/scripts/scientific_reuse.py", ".github/scripts/test_scientific_reuse.py",
    ".github/scripts/test_scientific_reuse_workflows.py",
}


SAMTOOLS_COMPARISON_FILES = {
    "docker/scientific-runtime/index-fingerprint.c",
    "docker/scientific-runtime/index-fingerprint.mk",
    "docker/scientific-runtime/check-index-fingerprint.py",
    "docker/scientific-runtime/Dockerfile", ".github/scripts/qualify_native.sh",
    ".github/scripts/compare_samtools.py", ".github/scripts/test_compare_samtools.py",
    ".github/scripts/compare_native_oracles.py", ".github/workflows/native-scientific-parity.yml",
    "tests/native_r_helpers.py", "tests/test_native_r_caller_inputs.py",
    "tests/test_native_r_cram.py", "tests/test_native_r_fetal_sex.py",
}


def requires_samtools_comparison(paths):
    return (paths is None or not SAMTOOLS_COMPARISON_FILES.isdisjoint(paths)
            or any(path.startswith("examples/synthetic-trio/timing/") for path in paths))


# Inputs consumed by the installed scientific image, native oracles and Mac package preview.
NATIVE_FILES = IMAGE_NOTICES | NATIVE_SUITE_SUPPORT | SAMTOOLS_COMPARISON_FILES | {
    ".dockerignore", "engine/main.py", "pyproject.toml", "distribution-files.txt",
    ".github/workflows/ci.yml",
    ".github/scripts/ci_changes.py", ".github/scripts/test_ci_changes.py",
    ".github/scripts/ci_control.py", ".github/scripts/test_ci_control.py",
    ".github/scripts/test_compare_native_oracles.py",
    ".github/scripts/native_evidence.py", ".github/scripts/test_native_evidence.py",
    ".github/scripts/export_arm_science.py", "scripts/build_macos_installer.py",
    "scripts/build_windows_installer_assets.py", "scripts/distribution_support.py",
    "scripts/verify_macos_package.py", "scripts/benchmark_macos_candidate.py", "scripts/mini_suite_macos.py",
    "docs/MINI_SUITE_MAC.md", "docs/MACOS_CANDIDATE_TEST.md", "src/newpat/macos_runtime.py",
    "src/newpat/experiments/transport.py", "src/newpat/experiments/runner.py",
    "src/newpat/experiments/engine_contract.py",
}
NATIVE_PREFIXES = ("docker/scientific-runtime/", "scientific/", "src/newpat_scientific/",
                   "examples/synthetic-trio/counts/", "examples/synthetic-trio/frequencies/", "examples/synthetic-trio/panels/",
                   "examples/synthetic-trio/timing/", "tests/fixtures/", "tests/test_native_r_", "installer/macos/")


def requires_native_parity(paths, *, package_preview=False):
    # changed_paths includes both names on a rename; an unavailable diff must still qualify.
    if not paths or any(path in NATIVE_FILES or (path.startswith(NATIVE_PREFIXES) and not is_documentation(path))
                        for path in paths):
        return True
    if not package_preview or acceptance_only(paths):
        return False
    # The release-branch preview builds a PKG with every file from the shipping allowlist.
    project = Path.cwd().resolve()
    return not set(paths).isdisjoint(path.relative_to(project).as_posix() for path in source_files(project))


def affects_scientific(path):
    return (path.startswith(SCIENTIFIC_PREFIXES) or path in SCIENTIFIC_FILES
            or path.startswith("scripts/verify_")
            or path.startswith("scripts/check_runtime_"))


def layers_for_path(path):
    """Add integration coverage by changed layer; never reduce the scientific gate."""
    layers = set()
    if path in IMAGE_NOTICES:
        return {"scientific"}
    if is_documentation(path) or ACCEPTANCE_PATH.fullmatch(path):
        return layers
    if path in PRESENTATION_FILES | CALLER_INTEGRATION_FILES:
        return {"client"}
    if path in SMOKE_HARNESS:
        return set(LAYERS)
    if (path.startswith(("src/newpat/", "tests/test_", "scripts/windows/", "scripts/acceptance/"))
            or path.startswith("config/")):
        layers.add("client")
    if affects_scientific(path):
        layers.add("scientific")
    if path.startswith(("scripts/windows/", "scripts/acceptance/", "config/")):
        layers.add("packaging")
    if path.startswith("installer/runtime/"):
        layers.update(("scientific", "runtime", "packaging"))
    if path == ".github/scripts/check_daemon_startup.sh":
        layers.add("runtime")
    if (path.startswith("installer/") or path.startswith("scripts/build_")
            or path.startswith(".github/scripts/")
            or path in {"distribution-files.txt", "scripts/distribution_support.py", "pyproject.toml"}
            or path.startswith("scripts/verify_linux_")
            or path in {"scripts/verify_windows_payload.py", ".github/scripts/verify_installer_set.py"}):
        layers.add("packaging")
    if path == ".github/workflows/publish-windows-release.yml":
        # Publication revalidates existing installers and evidence; it does not
        # build or execute the scientific runtime. Required quick checks remain.
        layers.add("packaging")
    elif path.startswith(".github/workflows/") or path in {
        ".github/scripts/ci_changes.py", ".github/scripts/test_ci_changes.py",
        ".github/scripts/ci_control.py", ".github/scripts/test_ci_control.py",
    }:
        layers.update(LAYERS)
    # Future input locations have no proven owner. Run every layer until reviewed.
    return layers or set(LAYERS)


def changed_paths(base, head, *, repository=Path(".")):
    if not re.fullmatch(r"[0-9a-f]{40}", head or ""):
        return None
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", base or "") or base == "0" * 40:
            return None
        return [path for path in subprocess.check_output(
            ["git", "diff", "--no-renames", "--name-only", "-z", base, head, "--"],
            cwd=repository, stderr=subprocess.PIPE,
        ).decode("utf-8").split("\0") if path]
    except (subprocess.CalledProcessError, UnicodeDecodeError, OSError):
        return None


def acceptance_only(paths):
    return bool(paths) and all(ACCEPTANCE_PATH.fullmatch(path) for path in paths)


def select_layers(paths, *, force=False):
    if force:
        return dict.fromkeys(LAYERS, True), "Manual verification requests every integration layer."
    # Unknown comparisons include every layer. --no-renames keeps old and new
    # names so moving/deleting code cannot bypass the integration that owned it.
    if not paths:
        return dict.fromkeys(LAYERS, True), "Comparison unavailable; all integration layers are required."
    selected = set().union(*(layers_for_path(path) for path in paths if path))
    decision = {name: name in selected for name in LAYERS}
    reason = ("Selected integration layers: " + ", ".join(sorted(selected))
              if selected else "Only documentation or release records changed.")
    return decision, reason


def desktop_checks(paths, decision):
    """Keep mixed changes at the highest required coverage on PRs and main."""
    if not paths or decision["scientific"]:
        return "standard", False
    desktop = {path for path in paths if not is_documentation(path) and not ACCEPTANCE_PATH.fullmatch(path)}
    focused = bool(desktop) and desktop <= (PRESENTATION_FILES | CALLER_INTEGRATION_FILES)
    return ("focused" if focused else "standard"), bool(desktop & CALLER_INTEGRATION_FILES)


def layer_decision(base, head, *, force=False, repository=Path(".")):
    return select_layers(changed_paths(base, head, repository=repository), force=force)


def scientific_decision(base, head, *, force=False, repository=Path(".")):
    # Compatibility API for existing consumers and historical tests.
    decision, reason = layer_decision(base, head, force=force, repository=repository)
    return decision["scientific"], reason


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="")
    parser.add_argument("--head", required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--package-preview", choices=("true", "false"), default="false")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    paths = changed_paths(args.base, args.head)
    manual = args.event == "workflow_dispatch"
    decision, reason = select_layers(paths, force=manual)
    parity = manual or requires_native_parity(paths, package_preview=args.package_preview == "true")
    # Keep a changed runtime under comparison through subsequent updates to the PR.
    compare_samtools = parity and (manual or requires_samtools_comparison(paths))
    desktop, caller_smoke = desktop_checks(paths, decision)
    metadata = acceptance_only(paths) and args.event != "workflow_dispatch"
    records = []
    docs = "none"
    if paths and args.event != "workflow_dispatch":
        records = [path for path in paths if ACCEPTANCE_PATH.fullmatch(path)]
        other_paths = set(paths).difference(records)
        if other_paths and all(is_documentation(path) or path in IMAGE_NOTICES for path in other_paths):
            docs = "image" if IMAGE_NOTICES.intersection(other_paths) else "guides"
    with args.output.open("a", encoding="utf-8") as handle:
        for name, selected in decision.items():
            handle.write(f"{name}={str(selected).lower()}\n")
        handle.write(f"native_parity={str(parity).lower()}\n")
        handle.write(f"compare_samtools={str(compare_samtools).lower()}\n")
        handle.write(f"package_preview={args.package_preview}\n")
        handle.write(f"desktop_scope={desktop}\n")
        handle.write(f"caller_smoke={str(caller_smoke).lower()}\n")
        handle.write(f"reason={reason}\n")
        handle.write(f"acceptance_only={str(metadata).lower()}\n")
        handle.write(f"documentation_scope={docs}\n")
        handle.write(f"acceptance_paths={json.dumps(records)}\n")
    print(json.dumps({**decision, "native_parity": parity, "compare_samtools": compare_samtools, "desktop_scope": desktop,
                      "caller_smoke": caller_smoke, "reason": reason}))


if __name__ == "__main__":
    main()
