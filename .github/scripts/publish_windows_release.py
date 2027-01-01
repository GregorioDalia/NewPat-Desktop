"""Prepare a verified draft, or explicitly prepare and publish without rebuilding."""

import candidate_evidence as candidate
from release_layout import INSTALLED_SCHEMA, gui_contract as requires_gui_contract, is_modern_release, research_schema, source_path

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import shutil
import stat
import subprocess
import tempfile
import tarfile
import tomllib
from urllib.error import HTTPError
from urllib.parse import urljoin
import zipfile

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from newpat.branding import (windows_complete_filename, windows_feed_filename, WINDOWS_PACKAGE_GENERATION,
                            windows_testing_filename)

from newpat.updates import version_key
from newpat.repository import OFFICIAL_REPOSITORIES, REPOSITORY_ID, build_repository, official_actions_context, release_urls

REPO = build_repository()
MANIFEST = "installer-manifest.json"
UPDATE_MANIFEST = "update-manifest.json"
MACOS_UPDATE_MANIFEST = "update-manifest-macos.json"
WINDOWS_ZIP_UPDATE_MANIFEST = "update-manifest-windows-zip.json"
WINDOWS_BOOTSTRAP_UPDATE_MANIFEST = "update-manifest-windows-bootstrap.json"
BOOTSTRAP_VERSION = "2.0.0"
BOOTSTRAP_SOURCES = (
    "installer/windows/NewPat.iss", "installer/windows/bootstrap-profile.iss",
    "installer/windows/bootstrap_download.py", "LICENSE", "assets/branding/newpat-icon.ico",
    ".github/scripts/install_inno.ps1",
)
MAX_ASSET_BYTES = 2 * 1024**3
PYTHON_NAME = "python-3.12.10-embed-amd64.zip"
PYTHON_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
DOCKER_INSTALLER_MARKER = b'{"schema_version":1,"distribution":"docker-desktop-installer"}\n'
INSTALLATION_PROFILE_SOURCE = "installer/windows/install-profile.json"
# Publication checks independently protect the stable installation namespace.
# The source comparison below also binds the complete profile to the reviewed commit.
PREVIEW_INSTALLATION_PROFILE = {
    "schema_version": 1,
    "channel": "preview-0.5",
    "display_name": "NewPat 0.5 Preview",
    "app_dir_name": "NewPat-0.5-Preview",
    "data_dir_name": "NewPat-0.5-Preview",
    "distro_prefix": "NewPat-05-Preview-",
    "resume_key": "NewPat-05-Preview-ResumeSetup",
    "mutex_prefix": "Local\\NewPat-05-Preview-Setup-",
    "app_id": "9E27D451-67B5-4D28-B388-A41CFE2F7D05",
}
DESKTOP_INSTALLATION_PROFILE = {
    "schema_version": 1,
    "channel": "desktop",
    "display_name": "NewPat",
    "app_dir_name": "NewPat-Desktop",
    "data_dir_name": "NewPat-Desktop",
    "distro_prefix": "NewPat-Desktop-",
    "resume_key": "NewPat-Desktop-ResumeSetup",
    "mutex_prefix": "Local\\NewPat-Desktop-Setup-",
    "app_id": "B870A3DA-56E8-4F27-A571-86FCEDD83F25",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def requires_macos(version):
    helper = load_module("newpat_macos_release", PROJECT / ".github/scripts/macos_release.py")
    return helper.requires_macos(version)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def requires_gui_prerelease(version):
    """The authorized GUI previews must not replace the stable channel or Latest."""
    return bool(isinstance(version, str)
                and re.fullmatch(r"0\.9\.(?:0|1|5)(?:(?:a|b|rc)[0-9]+)?", version))


def requires_windows_zip(version):
    match = re.fullmatch(r"0\.8\.([0-9]+)(?:(?:a|b|rc)[0-9]+)?", version or "")
    return bool(match and int(match[1]) >= 95) or requires_gui_contract(version)


def requires_windows_bootstrap(version):
    match = re.fullmatch(r"0\.8\.([0-9]+)(?:(?:a|b|rc)[0-9]+)?", version or "")
    return bool(match and int(match[1]) >= 99) or requires_gui_contract(version)


def verify_windows_payload(setup, manifest):
    """Bind the separate desktop payload to the reviewed inventory and runtime."""
    helper = load_module("newpat_desktop_payload", PROJECT / "installer/windows/desktop_payload.py")
    inventory = (setup / "application-files.json").read_bytes()
    value = json.loads(inventory)
    require(isinstance(value, dict) and set(value) == {
                "schema_version", "installation_channel", "source_commit", "files"}
            and type(value["schema_version"]) is int and value["schema_version"] == 1
            and value["installation_channel"] == "desktop"
            and value["source_commit"] == manifest["source_commit"],
            "Desktop payload inventory identity mismatch")
    hashes = {entry["path"]: entry["sha256"] for entry in value["files"]}
    expected = set(manifest["source_sha256"]) | {
        "release.json", ".distribution/installer-manifest.json", f".distribution/{PYTHON_NAME}"}
    require(len(hashes) == len(value["files"]) and set(hashes) == expected
            and all(hashes.get(path) == digest for path, digest in manifest["source_sha256"].items())
            and hashes[f".distribution/{PYTHON_NAME}"] == PYTHON_SHA256
            and hashes[".distribution/installer-manifest.json"] == sha256(setup / MANIFEST),
            "Desktop payload differs from the reviewed source and embedded Python")
    require(not ({"NewPat.exe", "installer/windows/EnableWsl.exe",
                  "installer/windows/NewPatActivityNative.dll"} & set(hashes)),
            "Desktop payload contains obsolete unsigned native helpers")
    record = helper.verify(setup / helper.filename(manifest["version"]), manifest, inventory)
    require(json.loads((setup / "windows-payload-build.json").read_bytes()) == record,
            "Desktop payload build evidence differs from the archive")
    return record


def verify_windows_zip(setup, manifest):
    helper = load_module("newpat_zip_package", PROJECT / "installer/windows/zip_package.py")
    inventory = (setup / "application-files.json").read_bytes()
    hashes = {entry["path"]: entry["sha256"] for entry in json.loads(inventory)["files"]}
    for path, digest in manifest["source_sha256"].items():
        require(hashes.get(path) == digest, f"ZIP inventory source mismatch: {path}")
    require((requires_windows_bootstrap(manifest["version"])
             or hashes.get("NewPat.exe") == sha256(setup / "NewPat.exe"))
            and hashes.get(f".distribution/{PYTHON_NAME}") == PYTHON_SHA256
            and hashes.get(".distribution/installer-manifest.json") == sha256(setup / MANIFEST),
            "ZIP generated payload differs from reviewed installer")
    record = helper.verify(setup / helper.filename(manifest["version"]), manifest, inventory)
    require(json.loads((setup / "windows-zip-build.json").read_bytes()) == record,
            "ZIP build evidence differs from the complete archive")
    return record


def verify_windows_testing(setup, manifest):
    helper = load_module("newpat_testing_package", PROJECT / "installer/windows/testing_package.py")
    package = setup / helper.filename(manifest["version"])
    require(package.is_file() and not package.is_symlink()
            and 0 < package.stat().st_size < MAX_ASSET_BYTES,
            "Missing or invalid Windows testing entrypoint")
    return helper.verify(package, PROJECT / "installer/windows", setup, manifest)


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def api(path):
    return json.loads(command("gh", "api", f"repos/{REPO}/{path}"))


def source_bytes(commit, path):
    return subprocess.check_output(["git", "show", f"{commit}:{path}"])


def committed_version(commit, read_source=source_bytes):
    """Read release policy from the reviewed source, never downloaded metadata."""
    project = tomllib.loads(read_source(commit, "pyproject.toml").decode("utf-8"))["project"]
    version = project.get("version")
    require(isinstance(version, str) and re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", version),
        "Committed project version is invalid")
    return version


def official_run_repository(value):
    return (isinstance(value, dict) and value.get("full_name") in OFFICIAL_REPOSITORIES
            and value.get("id") == int(REPOSITORY_ID))


def validate_run(run, commit, run_id):
    require(run.get("id") == run_id, "Unexpected build run ID")
    require(run.get("head_sha") == commit, "Build commit differs from requested commit")
    require((run.get("status"), run.get("conclusion")) == ("completed", "success"),
            "Build has not completed successfully")
    require(run.get("event") in ("push", "workflow_dispatch"), "PR builds cannot be published")
    require(run.get("path") == ".github/workflows/windows-installer.yml", "Unexpected build workflow")
    require(all(official_run_repository(run.get(field)) for field in ("repository", "head_repository")),
            "Build must originate in this repository")


def required_build_jobs(version):
    """Exact job display names returned by the Actions jobs API."""
    jobs = ("windows-checks", "linux-runtime", "windows-installer", "linux-installer", "installer-required") \
        if requires_installation_profile(version) else ("linux-runtime", "windows-installer")
    if requires_macos(version):
        jobs += ("macos-installer (arm64)", "macos-installer (x86_64)")
    return jobs


def checksums(path):
    result = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._~-]*)", line)
        require(match is not None, f"Invalid checksum line in {path.name}")
        digest, name = match.groups()
        require(name not in result, "Duplicate checksum entry")
        result[name] = digest
    return result


def requires_wsl_installer_evidence(version):
    # Archived 0.3.0a1 is the only build without self-contained installer evidence.
    return version != "0.3.0a1"


def requires_desktop_bundle(version):
    """The archived dual-distribution protocol applies only before 0.5."""
    return requires_wsl_installer_evidence(version) and not requires_installation_profile(version)


def requires_desktop_installer(version):
    components = re.match(r"([0-9]+)\.([0-9]+)\.([0-9]+)", version)
    return components is not None and (0, 4, 1) <= tuple(map(int, components.groups())) < (0, 5, 0)


def requires_installation_profile(version):
    components = re.match(r"([0-9]+)\.([0-9]+)\.([0-9]+)", version)
    return components is not None and tuple(map(int, components.groups())) >= (0, 5, 0)


def verify_installation_profile(manifest, commit, read_source):
    if not requires_installation_profile(manifest["version"]):
        return
    require(INSTALLATION_PROFILE_SOURCE in manifest["source_sha256"],
            "Installation profile is missing from the verified source list")
    profile = manifest.get("installation_profile")
    expected = (PREVIEW_INSTALLATION_PROFILE if manifest["version"].startswith("0.5.")
                else DESKTOP_INSTALLATION_PROFILE)
    require(isinstance(profile, dict) and type(profile.get("schema_version")) is int
            and profile == expected,
            "Installation profile does not use the required isolated desktop namespace")
    trusted = json.loads(read_source(commit, INSTALLATION_PROFILE_SOURCE))
    require(trusted == profile and type(trusted.get("schema_version")) is int,
            "Installation profile differs from the built commit")


def verify_rootfs_source(provenance, commit, read_source):
    require(isinstance(provenance, dict), "Invalid rootfs provenance")
    schema = provenance.get("schema_version")
    require(schema is None or (type(schema) is int and schema in (1, 2, 3)),
            "Unsupported rootfs provenance schema")
    if schema in (2, 3):
        component = load_module("newpat_release_runtime_component", PROJECT / "installer/runtime/component.py")
        expected_sources = {
            name: hashlib.sha256(read_source(commit, f"installer/runtime/{name}")).hexdigest()
            for name in component.SOURCE_FILES
        }
        require(provenance.get("source_sha256") == expected_sources,
                "Rootfs component source mismatch")
        require(provenance.get("component_sha256") == component.component_identity(provenance),
                "Rootfs component identity mismatch")
    else:
        require(isinstance(provenance, dict) and provenance.get("source_commit") == commit,
                "Rootfs source mismatch")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def require_publication_supported(version, acceptance=None, commit=None, run_id=None):
    if requires_installation_profile(version):
        require(acceptance is not None, "Publication requires committed desktop acceptance")
        validator = load_module("newpat_release_acceptance", PROJECT / ".github/scripts/release_acceptance.py")
        validator.validate(acceptance, version, commit, run_id)


def verify_research_baseline(record, validator):
    """Fetch an observed PR checkout if necessary, then compare actual source bytes."""
    if not research_schema(record):
        return None
    baseline = record["observed_baseline"]["source_commit"]
    require(re.fullmatch(r"[0-9a-f]{40}", baseline), "Invalid baseline source commit")
    available = subprocess.run(["git", "cat-file", "-e", f"{baseline}^{{commit}}"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if available.returncode:
        # The observed package may identify a temporary PR merge, outside main history.
        subprocess.run(["git", "fetch", "--no-tags", "origin", baseline], check=True)
    return validator.verify_baseline(record, source_bytes)


def release_notes(commit, publication_commit, version, acceptance):
    # Research acceptance can be reviewed after the immutable installers were built.
    # Pin its explanatory documentation to the same preparation commit in both phases.
    notes_commit = publication_commit if research_schema(acceptance) else commit
    notes = source_bytes(notes_commit, f"docs/RELEASE_{version}.md").decode("utf-8").strip()
    return re.sub(r"\]\(([^)\s]+)\)", lambda m: "](" + urljoin(
        f"https://github.com/{REPO}/blob/{notes_commit}/docs/", m[1]) + ")", notes)


def extract_build_source(commit, destination):
    """Read source from the reviewed Git commit, never from downloaded artifacts."""
    destination.mkdir()
    with tempfile.TemporaryFile() as stream:
        subprocess.run(["git", "archive", "--format=tar", commit], stdout=stream, check=True)
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            archive.extractall(destination, filter="data")


def prepare_installer_set(setup, runtime, linux, evidence, output, commit, acceptance,
                          acceptance_bytes, run_id, publication_commit, source_project,
                          channel="testing", macos=None):
    """Re-verify every package before staging one accepted, immutable installer set."""
    validator = load_module("newpat_release_acceptance", PROJECT / ".github/scripts/release_acceptance.py")
    reviewer = load_module("newpat_release_pair", PROJECT / ".github/scripts/verify_installer_set.py")
    with tempfile.TemporaryDirectory(prefix="newpat-pair-") as temporary:
        actual = reviewer.verify_set(setup, linux, runtime, Path(temporary) / "evidence", commit,
                                     project=source_project)
    if requires_macos(actual["version"]):
        helper = load_module("newpat_macos_release", PROJECT / ".github/scripts/macos_release.py")
        common = json.loads((runtime / MANIFEST).read_text(encoding="utf-8"))
        actual = helper.extend_installer_set(actual, macos, common)
    else:
        require(not macos, "Historical installer sets cannot advertise unverified macOS packages")
    recorded_path = evidence / "installer-set-check.json"
    require(recorded_path.is_file() and not recorded_path.is_symlink(), "Missing installer-set build evidence")
    require(json.loads(recorded_path.read_text(encoding="utf-8")) == actual,
            "Installer-set build evidence differs from the verified packages")
    validator.validate(acceptance, actual["version"], commit, run_id, installer_set=actual)
    require(candidate.parse_record(acceptance_bytes) == acceptance, "Acceptance bytes differ from the validated record")
    baseline_check = validator.verify_baseline(acceptance, source_bytes) \
        if research_schema(acceptance) else None
    reliability = validator.reliability_contract(actual["version"])
    if reliability:
        qualification = load_module("newpat_qualification_evidence", PROJECT / ".github/scripts/qualification_evidence.py")
        qualification.verify(evidence, actual)
        if research_schema(acceptance, 4):
            require(sha256(evidence / "qualification-evidence.zip") == acceptance["qualification_evidence_sha256"],
                    "Qualification evidence differs from the accepted build")
    scientific_check = None
    if research_schema(acceptance, 6):
        scientific_check = validator.verify_scientific_equivalence(
            acceptance, evidence, json.loads((runtime / MANIFEST).read_text(encoding="utf-8")), source_bytes,
        )
    manifest = prepare_assets(setup, runtime, output, commit)
    additions = {
        actual["linux"]["file"]: linux / actual["linux"]["file"],
        "installer-build.json": setup / "installer-build.json",
        "linux-installer-build.json": linux / "linux-installer-build.json",
        "linux-installation-check.json": linux / "linux-installation-check.json",
        "linux-dependency-check.json": linux / "linux-dependency-check.json",
        "installer-set-check.json": recorded_path,
    }
    if manifest["version"].startswith("0.7.") or requires_macos(manifest["version"]):
        additions.update({"windows-client-check.json": setup / "windows-client-check.json",
                          "application-files.json": setup / "application-files.json"})
    if reviewer.requires_windows_audit(manifest["version"]):
        additions["windows-installer-fixture-check.json"] = setup / "windows-installer-fixture-check.json"
        additions["windows-trust-check.json"] = setup / "windows-trust-check.json"
    if requires_windows_zip(manifest["version"]):
        additions["windows-zip-check.json"] = setup / "windows-zip-check.json"
    if requires_windows_bootstrap(manifest["version"]):
        additions["windows-payload-check.json"] = setup / "windows-payload-check.json"
    if requires_macos(manifest["version"]):
        for architecture in ("arm64", "x86_64"):
            record = actual[f"macos_{architecture}"]
            directory = macos[architecture]
            additions[record["file"]] = directory / record["file"]
            additions[f"macos-{architecture}-package-verification.json"] = directory / "macos-package-verification.json"
            additions[f"macos-{architecture}-installer-build.json"] = directory / "macos-installer-build.json"
    if reliability:
        if not validator.uses_newpat_layout(manifest["version"]):
            additions["linux-upgrade-check.json"] = linux / "linux-upgrade-check.json"
        additions.update({
            "component-inventory.json": runtime / "component-inventory.json",
            "qualification-evidence.json": evidence / "qualification-evidence.json",
            "qualification-evidence.zip": evidence / "qualification-evidence.zip",
        })
    for name, path in additions.items():
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < MAX_ASSET_BYTES,
                f"Missing or invalid joint release asset: {name}")
        shutil.copyfile(path, output / name)
    (output / "desktop-acceptance.json").write_bytes(acceptance_bytes)
    provenance = {
        "schema_version": 1, "source_commit": commit, "build_run_id": run_id,
        "publication_commit": publication_commit,
        "acceptance_path": validator.acceptance_path(actual["version"]),
        "acceptance_sha256": hashlib.sha256(acceptance_bytes).hexdigest(),
    }
    if baseline_check is not None:
        (output / "baseline-source-check.json").write_text(
            json.dumps(baseline_check, indent=2) + "\n", encoding="utf-8")
        provenance["release_notes_commit"] = publication_commit
        provenance["acceptance_scope"] = acceptance["scope"]
    if research_schema(acceptance, INSTALLED_SCHEMA):
        provenance["acceptance_schema"] = acceptance["schema_version"]
        provenance["observations"] = candidate.validate(acceptance, final=True)
    if scientific_check is not None:
        (output / "scientific-equivalence-check.json").write_text(
            json.dumps(scientific_check, indent=2) + "\n", encoding="utf-8")
        provenance["scientific_equivalence_report_sha256"] = scientific_check["report_sha256"]
        if "scientific_analysis_qualification" in scientific_check:
            provenance["scientific_analysis_report_sha256"] = scientific_check["scientific_analysis_qualification"]["report_sha256"]
    (output / "release-provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    if manifest.get("installation_profile") == DESKTOP_INSTALLATION_PROFILE:
        write_update_manifest(output, manifest, actual, channel)
    digests = {path.name: sha256(path) for path in output.iterdir() if path.name != "SHA256SUMS"}
    (output / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sorted(digests.items())), encoding="ascii")
    return manifest


def publication_channel(version, channel):
    """Release maturity is explicit; a numeric version is not proof of stability."""
    require(channel in {"stable", "testing"}, "Unknown publication channel")
    if not (isinstance(version, str) and version.startswith("0.")):
        require(is_modern_release(version), "The installer requires a canonical numeric version from 1.0.0, including on testing")
    require(not requires_gui_prerelease(version) or channel == "testing",
            "GUI previews must use the testing publication channel")
    if channel == "stable":
        require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
                "A pre-release version cannot use the stable update channel")
    return channel


def write_update_manifest(output, manifest, verified_pair, channel):
    """Advertise only the exact installers already checked and accepted for release."""
    version = manifest["version"]
    channel = publication_channel(version, channel)
    tag = manifest["release_tag"]
    require(tag == f"v{version}", "Update tag differs from the package version")
    require(verified_pair["source_commit"] == manifest["source_commit"]
            and verified_pair["version"] == version, "Update source differs from the installer pair")
    deb_version = re.sub(r"(a|b|rc)([0-9]+)$", r"~\1\2", version)
    expected = {"windows": ("windows-x86_64", "NewPat-Setup.exe"),
                "linux": ("linux-x86_64", f"newpat-desktop_{deb_version}_amd64.deb")}
    if requires_windows_bootstrap(version):
        expected["windows_payload"] = ("windows-bootstrap-x86_64", f"NewPat-{version}-Windows-payload.zip")
    if requires_macos(version):
        expected.update({f"macos_{arch}": (f"darwin-{arch}", f"NewPat-{version}-macos-{arch}.pkg")
                         for arch in ("arm64", "x86_64")})
    if requires_windows_zip(version):
        expected["windows_zip"] = ("windows-zip-x86_64", windows_complete_filename(version))
    entries = []
    for system, (platform, filename) in expected.items():
        require(isinstance(verified_pair.get(system), dict), f"Missing verified installer: {system}")
        record = verified_pair[system]
        require(record["file"] == filename, "Unexpected update installer filename")
        path = output / filename
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < MAX_ASSET_BYTES,
                "Missing or invalid update installer")
        digest = sha256(path)
        require(digest == record["sha256"], "Update installer differs from the accepted build")
        entries.append({"platform": platform, "name": filename, "size": path.stat().st_size,
                        "sha256": digest,
                        "url": f"https://github.com/{REPO}/releases/download/{tag}/{filename}"})
    update = {"schema_version": 1, "product": "newpat-desktop", "version": version,
              "release_tag": tag, "channel": channel, "source_commit": manifest["source_commit"],
              "minimum_updater_version": 1,
              "assets": [entry for entry in entries if entry["platform"] in {"windows-x86_64", "linux-x86_64"}],
              "release_notes_url": f"https://github.com/{REPO}/releases/tag/{tag}"}
    (output / UPDATE_MANIFEST).write_text(json.dumps(update, indent=2) + "\n", encoding="utf-8")
    # Platform feeds share the same reviewed release identity.
    if requires_macos(version):
        mac_update = dict(update, assets=[entry for entry in entries if entry["platform"].startswith("darwin-")])
        (output / MACOS_UPDATE_MANIFEST).write_text(json.dumps(mac_update, indent=2) + "\n", encoding="utf-8")
    if requires_windows_zip(version):
        zip_update = dict(update, minimum_updater_version=WINDOWS_PACKAGE_GENERATION, assets=[entry for entry in entries if entry["platform"] == "windows-zip-x86_64"])
        (output / windows_feed_filename("zip", version)).write_text(json.dumps(zip_update, indent=2) + "\n", encoding="utf-8")
    if requires_windows_bootstrap(version):
        bootstrap_update = dict(update, minimum_updater_version=WINDOWS_PACKAGE_GENERATION, assets=[entry for entry in entries
                                               if entry["platform"] == "windows-bootstrap-x86_64"])
        (output / windows_feed_filename("bootstrap", version)).write_text(
            json.dumps(bootstrap_update, indent=2) + "\n", encoding="utf-8")
    return update


def verify_installer_build(setup, manifest, manifest_bytes, commit):
    """Bind the EXE and its versioned payload to the inputs checked by the build."""
    require(not any(path.suffix.casefold() == ".bin" for path in setup.rglob("*")),
            "Self-contained installer cannot have companion data slices")
    evidence_path = setup / "installer-build.json"
    require(evidence_path.is_file() and not evidence_path.is_symlink(),
            "Missing self-contained installer build evidence")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
    installer = setup / "NewPat-Setup.exe"
    if requires_windows_bootstrap(manifest["version"]):
        require(0 < installer.stat().st_size < 64 * 1024 * 1024,
                "Online bootstrap exceeds its 64 MiB size limit")
        payload = verify_windows_payload(setup, manifest)
        paths = [source_path(name, manifest["version"]) for name in BOOTSTRAP_SOURCES]
        inputs = {path: manifest["source_sha256"][path] for path in paths}
        inputs[f".distribution/{PYTHON_NAME}"] = PYTHON_SHA256
        expected = {
            "schema_version": 2, "distribution": "online-bootstrap",
            "bootstrap_version": BOOTSTRAP_VERSION,
            "version": manifest["version"], "source_commit": commit,
            "file": "NewPat-Setup.exe", "sha256": sha256(installer), "size": installer.stat().st_size,
            "installer_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "application_inventory_sha256": sha256(setup / "application-files.json"),
            "installation_profile": manifest["installation_profile"],
            "bootstrap_inputs_sha256": inputs, "payload_record": payload,
        }
        require(evidence == expected, "Online bootstrap/payload build evidence mismatch")
        return
    launcher = setup / "NewPat.exe"
    require(launcher.is_file() and not launcher.is_symlink() and launcher.stat().st_size > 0,
            "Missing WSL build launcher evidence")
    expected = {
        "schema_version": 1, "distribution": "self-contained-wsl",
        "version": manifest["version"], "source_commit": commit,
        "file": "NewPat-Setup.exe", "sha256": sha256(installer), "size": installer.stat().st_size,
        "installer_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "launcher_sha256": sha256(launcher),
        "embedded_assets": {
            key: {field: manifest["assets"][key][field] for field in ("file", "sha256", "size")}
            for key in ("rootfs", "scientific_image")
        },
    }
    if requires_installation_profile(manifest["version"]):
        expected["installation_profile"] = manifest["installation_profile"]
    require(evidence == expected, "Self-contained installer build evidence mismatch")


def verify_desktop_bundle(desktop, setup, manifest, manifest_bytes, commit):
    """Verify the portable ZIP without extracting or executing its contents."""
    require(desktop is not None, "Docker Desktop package is required for this release")
    version = manifest["version"]
    name = f"NewPat-DockerDesktop-{version}-windows-x64.zip"
    path = desktop / name
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < MAX_ASSET_BYTES,
            "Missing or invalid Docker Desktop package")
    evidence_path = desktop / "package-build.json"
    require(evidence_path.is_file() and not evidence_path.is_symlink(), "Missing Docker package build evidence")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
    launcher = setup / "NewPat.exe"
    require(launcher.is_file() and not launcher.is_symlink() and launcher.stat().st_size > 0,
            "Missing WSL build launcher evidence")
    launcher_hash = sha256(launcher)
    expected_evidence = {
        "schema_version": 1, "version": version, "source_commit": commit,
        "file": name, "sha256": sha256(path), "size": path.stat().st_size,
        "launcher_sha256": launcher_hash,
    }
    require(evidence == expected_evidence, "Docker package build hash/source/version mismatch")
    scientific = manifest["assets"]["scientific_image"]
    expected_runtime = {
        "schema_version": 1, "image_id": manifest["runtime_image"],
        "source_reference": manifest["release_tag"], "os": "linux", "architecture": "amd64",
        "archive_sha256": scientific["sha256"], "archive_bytes": scientific["size"],
        "source_commit": commit, "installer_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }
    expected_launcher = {"file": "NewPat.exe", "sha256": launcher_hash, "size": launcher.stat().st_size}
    expected_python = {"version": "3.12.10", "architecture": "amd64", "archive_sha256": PYTHON_SHA256}
    prefix = "newpat-desktop/"
    expected_names = {prefix + source for source in manifest["source_sha256"]}
    expected_names |= {prefix + item for item in (
        "release.json", "NewPat.exe", f".distribution/{PYTHON_NAME}",
        ".distribution/runtime.tar", ".distribution/runtime.json",
    )}
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        require(len(names) == len(set(name.casefold() for name in names))
                and set(names) == expected_names, "Docker ZIP contains missing, duplicate or unexpected files")
        require(all(not entry.is_dir() and not stat.S_ISLNK(entry.external_attr >> 16)
                    and not entry.flag_bits & 1 for entry in entries), "Docker ZIP contains unsupported entries")
        release_bytes = archive.read(prefix + "release.json")
        runtime_bytes = archive.read(prefix + ".distribution/runtime.json")
        release = json.loads(release_bytes)
        require(release.get("schema_version") == 1 and release.get("package_version") == version
                and release.get("source_git") == {"commit": commit, "dirty": False, "available": True}
                and release.get("source_sha256") == manifest["source_sha256"],
                "Docker package source/version mismatch")
        require(release.get("runtime") == expected_runtime
                and json.loads(runtime_bytes) == expected_runtime,
                "Docker package runtime differs from WSL runtime")
        require(release.get("launcher") == expected_launcher, "Docker launcher metadata mismatch")
        require(release.get("python") == expected_python, "Docker Python metadata mismatch")
        hashes = dict(manifest["source_sha256"])
        hashes.update({"NewPat.exe": launcher_hash, f".distribution/{PYTHON_NAME}": PYTHON_SHA256,
                       ".distribution/runtime.tar": scientific["sha256"]})
        require(archive.getinfo(prefix + ".distribution/runtime.tar").file_size == scientific["size"],
                "Docker runtime archive size differs from WSL runtime")
        require(archive.getinfo(prefix + "NewPat.exe").file_size == launcher.stat().st_size,
                "Docker launcher size differs from WSL launcher")
        for item, expected in hashes.items():
            with archive.open(prefix + item) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            require(digest == expected, f"Docker ZIP content hash mismatch: {item}")
    staged_hashes = dict(hashes)
    staged_hashes.update({
        "release.json": hashlib.sha256(release_bytes).hexdigest(),
        ".distribution/runtime.json": hashlib.sha256(runtime_bytes).hexdigest(),
        ".distribution/docker-desktop.json": hashlib.sha256(DOCKER_INSTALLER_MARKER).hexdigest(),
    })
    return path, staged_hashes


def verify_desktop_installer(desktop, setup, package, staged_hashes, manifest, manifest_bytes, commit):
    """Bind the Docker EXE to the verified package and compiler-checked stage."""
    require(not any(path.suffix.casefold() == ".bin" for path in desktop.rglob("*")),
            "Docker installer cannot have companion data slices")
    installer = desktop / "NewPat-DockerDesktop-Setup.exe"
    require(installer.is_file() and not installer.is_symlink()
            and 0 < installer.stat().st_size < MAX_ASSET_BYTES,
            "Missing, invalid or >= 2 GiB Docker installer")
    evidence_path = desktop / "docker-installer-build.json"
    require(evidence_path.is_file() and not evidence_path.is_symlink(),
            "Missing Docker installer build evidence")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
    scientific = manifest["assets"]["scientific_image"]
    expected = {
        "schema_version": 1, "distribution": "self-contained-docker-desktop",
        "version": manifest["version"], "source_commit": commit,
        "file": installer.name, "sha256": sha256(installer), "size": installer.stat().st_size,
        "package_file": package.name, "package_sha256": sha256(package), "package_bytes": package.stat().st_size,
        "installer_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "launcher_sha256": sha256(setup / "NewPat.exe"),
        "runtime_archive_sha256": scientific["sha256"], "runtime_archive_bytes": scientific["size"],
        "staged_files_sha256": staged_hashes,
    }
    require(evidence == expected, "Docker installer build evidence mismatch")
    return installer


def verify_assets(setup, runtime, commit, read_source=source_bytes, desktop=None):
    """Validate the release inputs in place and return their manifest, paths and digests."""
    manifest_bytes = (setup / MANIFEST).read_bytes()
    require(manifest_bytes == (runtime / MANIFEST).read_bytes(), "Installer/runtime manifests differ")
    manifest = json.loads(manifest_bytes)
    version = manifest["version"]
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", version),
            "Version must be numeric major.minor.patch with an optional a/b/rc suffix")
    require(version == committed_version(commit, read_source),
            "Manifest version differs from the built commit")
    tag = f"v{version}"
    require(manifest["schema_version"] == 1 and manifest["release_tag"] == tag
            and manifest["source_commit"] == commit, "Manifest release/source mismatch")
    verify_rootfs_source(manifest["rootfs_provenance"], commit, read_source)
    approved = [line.strip() for line in read_source(commit, "distribution-files.txt").decode().splitlines()
                if line.strip() and not line.strip().startswith("#")]
    require(len(approved) == len(set(approved)) and set(approved) == set(manifest["source_sha256"]),
            "Manifest source list differs from the built commit")
    for name in approved:
        path = PurePosixPath(name)
        require(not path.is_absolute() and ".." not in path.parts, "Invalid source path")
        require(hashlib.sha256(read_source(commit, name)).hexdigest() == manifest["source_sha256"][name],
                f"Source hash mismatch: {name}")
    verify_installation_profile(manifest, commit, read_source)
    require(set(manifest["assets"]) == {"rootfs", "scientific_image"}, "Unexpected runtime asset set")
    files = {"NewPat-Setup.exe": setup / "NewPat-Setup.exe", MANIFEST: setup / MANIFEST}
    for key, stem in (("rootfs", "newpat-wsl-rootfs"), ("scientific_image", "newpat-scientific-runtime")):
        asset = manifest["assets"][key]
        name = f"{stem}-{version}-amd64.tar.gz"
        require(asset["file"] == name and asset["url"] in
                release_urls(f"/releases/download/{tag}/{name}"), "Asset name/URL mismatch")
        path = runtime / name
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < MAX_ASSET_BYTES,
                f"Invalid runtime asset: {name}")
        require(path.stat().st_size == asset["size"] and sha256(path) == asset["sha256"],
                f"Runtime asset hash/size mismatch: {name}")
        files[name] = path
    for path in files.values():
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < MAX_ASSET_BYTES,
                f"Missing, invalid or >= 2 GiB file: {path.name}")
    digests = {name: sha256(path) for name, path in files.items()}
    require(checksums(setup / "SHA256SUMS") == {"NewPat-Setup.exe": digests["NewPat-Setup.exe"]},
            "Installer checksum mismatch")
    require(checksums(runtime / "SHA256SUMS") == {n: h for n, h in digests.items() if n != "NewPat-Setup.exe"},
            "Runtime/manifest checksum mismatch")
    if requires_wsl_installer_evidence(version):
        verify_installer_build(setup, manifest, manifest_bytes, commit)
    if requires_windows_zip(version):
        record = verify_windows_zip(setup, manifest)
        for name in (record["file"], "windows-zip-build.json"):
            files[name] = setup / name
            digests[name] = sha256(files[name])
    if requires_windows_bootstrap(version):
        record = verify_windows_payload(setup, manifest)
        for name in (record["file"], "windows-payload-build.json"):
            files[name] = setup / name
            digests[name] = sha256(files[name])
    if requires_gui_prerelease(version):
        record = verify_windows_testing(setup, manifest)
        files[record["file"]] = setup / record["file"]
        digests[record["file"]] = record["sha256"]
    if requires_installation_profile(version):
        require(desktop is None, "Docker Desktop deliverables are not supported by this release")
        for folder in (setup, runtime):
            require(not any(path.name.casefold().startswith("newpat-dockerdesktop-")
                            or path.name.casefold() in ("package-build.json", "docker-installer-build.json")
                            for path in folder.rglob("*")),
                    "Docker Desktop deliverables are not supported by this release")
    if requires_desktop_bundle(version) or desktop is not None:
        portable, staged_hashes = verify_desktop_bundle(desktop, setup, manifest, manifest_bytes, commit)
        delivery = (verify_desktop_installer(desktop, setup, portable, staged_hashes, manifest, manifest_bytes, commit)
                    if requires_desktop_installer(version) else portable)
        files[delivery.name] = delivery
        digests[delivery.name] = sha256(delivery)
    return manifest, files, digests


def prepare_assets(setup, runtime, output, commit, read_source=source_bytes, desktop=None):
    manifest, files, digests = verify_assets(setup, runtime, commit, read_source, desktop)
    output.mkdir()
    for name, path in files.items():
        shutil.copyfile(path, output / name)
    (output / "SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n, h in sorted(digests.items())), encoding="ascii")
    return manifest


def verify_uploaded(release, files, commit, tag, notes, complete=False, channel="testing", expect_draft=True):
    require(channel in {"stable", "testing"}, "Unknown publication channel")
    require(release["draft"] == expect_draft and release["prerelease"] == (channel == "testing"),
            "Existing release is not a draft pre-release or stable draft for the selected channel"
            if expect_draft else "Publication was not confirmed for the selected channel")
    require(release["target_commitish"] == commit and release["tag_name"] == tag
            and release["body"] == notes, "Existing draft belongs to different source or notes")
    assets = release["assets"]
    names = [asset["name"] for asset in assets]
    require(len(names) == len(set(names)) and set(names) <= set(files), "Unexpected/duplicate release assets")
    for asset in assets:
        path = files[asset["name"]]
        require(asset["state"] == "uploaded" and asset["size"] == path.stat().st_size
                and asset.get("digest") == f"sha256:{sha256(path)}", "Uploaded asset integrity mismatch")
    if complete:
        require(set(names) == set(files), "Release is incomplete")
    return set(names)


def check_tag(tag, commit, required=False):
    refs = api(f"git/matching-refs/tags/{tag}")
    exact = [ref for ref in refs if ref["ref"] == f"refs/tags/{tag}"]
    if not exact:
        require(not required, "Published tag not found")
        return
    obj = exact[0]["object"]
    for _ in range(10):
        if obj["type"] != "tag":
            break
        obj = api(f"git/tags/{obj['sha']}")["object"]
    require(obj["type"] == "commit" and obj["sha"] == commit, "Existing tag targets a different commit")


def find_release(tag):
    pages = json.loads(command("gh", "api", f"repos/{REPO}/releases?per_page=100", "--paginate", "--slurp"))
    return next((release for page in pages for release in page if release["tag_name"] == tag), None)


def create_draft(tag, version, commit, notes, payload_path, channel="testing"):
    publication_channel(version, channel)
    title = f"NewPat {version}" + (" Testing" if channel == "testing" else "")
    payload_path.write_text(json.dumps({
        "tag_name": tag, "target_commitish": commit,
        "name": title + " — Windows con " +
                ("WSL2, Ubuntu e macOS con Lima" if requires_macos(version) else
                 "WSL2 e Docker Desktop" if requires_desktop_bundle(version) else
                 "WSL2 e Ubuntu" if requires_installation_profile(version) else "WSL2"), "body": notes,
        "draft": True, "prerelease": channel == "testing", "make_latest": "false",
    }), encoding="utf-8")
    # The list endpoint may lag behind a successful creation. Retain the exact
    # resource returned by POST rather than rediscovering it through that list.
    return json.loads(command("gh", "api", f"repos/{REPO}/releases", "--method", "POST",
                              "--input", str(payload_path)))


def current_latest():
    from scientific_reuse import fetch_json

    try:
        return fetch_json("releases/latest")
    except HTTPError as error:
        if error.code != 404:
            raise
        return None


def download_build_artifacts(run_id, destination, names, *, verifying_public=False):
    selectors = [argument for name in names for argument in ("--name", name)]
    try:
        command("gh", "run", "download", run_id, "--repo", REPO, *selectors, "--dir", str(destination))
    except subprocess.CalledProcessError as error:
        if verifying_public:
            raise ValueError(f"Cannot verify the complete public release: original artifacts from build {run_id} "
                             "could not be downloaded (they may have expired). No release changes were made.") from error
        raise
    if verifying_public and len(names) > 1:
        missing = [name for name in names if not (destination / name).is_dir()]
        require(not missing, f"Cannot verify the complete public release: missing original artifacts from build {run_id}: {missing}")


def complete_runtime_download(run_id, runtime, version, *, verifying_public=False):
    """Restore the split WSL archive beside its manifest before verifying the complete set."""
    filename = f"newpat-wsl-rootfs-{version}-amd64.tar.gz"
    target = runtime / filename
    require(not target.is_symlink(), f"Unexpected WSL filesystem symlink in build {run_id}: {filename}")
    if target.exists():
        return  # Older builds included the filesystem in newpat-runtime-assets.
    separate = runtime.parent / "newpat-wsl-rootfs"
    download_build_artifacts(run_id, separate, ("newpat-wsl-rootfs",), verifying_public=verifying_public)
    archive = separate / filename
    require(archive.is_file() and not archive.is_symlink(), f"Missing WSL filesystem in build {run_id}: {filename}")
    archive.rename(target)


def process_release(operation, files, commit, tag, version, notes, root, channel="testing", draft_id=""):
    """Publishing never creates, repairs, replaces or adds assets to a prepared draft."""
    require(operation in {"prepare", "publish", "verify-public"}, "Unknown release operation")
    publication_channel(version, channel)
    require(operation != "publish" or draft_id, "Publishing requires the exact prepared draft ID")
    if operation == "verify-public":
        require(re.fullmatch(r"[1-9][0-9]*", draft_id), "Verification requires the exact public release ID")
        public = api(f"releases/{draft_id}")
        require(type(public.get("id")) is int and public["id"] == int(draft_id), "Unexpected public release ID")
        check_tag(tag, commit, required=True)
        verify_uploaded(public, files, commit, tag, notes, complete=True, channel=channel, expect_draft=False)
        return public
    check_tag(tag, commit)
    release = api(f"releases/{draft_id}") if draft_id else find_release(tag)
    if release is None and operation == "prepare":
        release = create_draft(tag, version, commit, notes, root / "create-release.json", channel=channel)
    require(release is not None, "Draft release not found")
    require(type(release.get("id")) is int and release["id"] > 0
            and (not draft_id or str(release["id"]) == str(draft_id)), "Unexpected draft release ID")
    present = verify_uploaded(release, files, commit, tag, notes,
                              complete=operation == "publish", channel=channel)
    if operation == "prepare":
        missing = [str(files[name]) for name in sorted(set(files) - present)]
        if missing:
            command("gh", "release", "upload", tag, *missing, "--repo", REPO)
        prepared = api(f"releases/{release['id']}")
        require(prepared.get("id") == release["id"], "Unexpected prepared release ID")
        verify_uploaded(prepared, files, commit, tag, notes, complete=True, channel=channel)
        check_tag(tag, commit)
        return prepared
    # Address the exact reviewed draft ID, rather than selecting a release by tag.
    # This is the only mutation in the publish phase; no build or asset upload occurs.
    latest_id = None
    if channel == "stable":
        latest_id = release["id"]
        previous = current_latest()
        if previous is not None:
            tag_name = previous.get("tag_name")
            require(isinstance(tag_name, str) and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag_name)
                    and type(previous.get("id")) is int and previous["id"] > 0,
                    "Cannot identify the current Latest stable version")
            if version_key(tag_name[1:]) >= version_key(version):
                latest_id = previous["id"]
    payload = root / "publish-release.json"
    payload.write_text(json.dumps({"draft": False, "prerelease": channel == "testing",
                                   "make_latest": "true" if latest_id == release["id"] else "false"}), encoding="utf-8")
    command("gh", "api", f"repos/{REPO}/releases/{release['id']}", "--method", "PATCH", "--input", str(payload))
    published = api(f"releases/{release['id']}")
    require(published.get("id") == release["id"], "Unexpected published release ID")
    verify_uploaded(published, files, commit, tag, notes, complete=True, channel=channel, expect_draft=False)
    check_tag(tag, commit, required=True)
    if channel == "stable":
        require(api("releases/latest").get("id") == latest_id, "Unexpected Latest version after stable publication")
    return published


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operation", choices=("prepare", "publish", "prepare-and-publish", "verify-public"), default="prepare")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--draft-release-id", "--release-id", default="")
    parser.add_argument("--preparation-commit", default="")
    parser.add_argument("--channel", choices=("testing", "stable"), default="testing")
    args = parser.parse_args(argv)
    require(re.fullmatch(r"[1-9][0-9]*", args.run_id), "Invalid run ID")
    require(re.fullmatch(r"[0-9a-f]{40}", args.source_commit), "Full source SHA is required")
    require(not args.draft_release_id or re.fullmatch(r"[1-9][0-9]*", args.draft_release_id), "Invalid draft ID")
    require(not args.preparation_commit or re.fullmatch(r"[0-9a-f]{40}", args.preparation_commit),
            "Full preparation SHA is required")
    verifying_public = args.operation == "verify-public"
    require(not verifying_public or args.draft_release_id, "Verification requires the exact public release ID")
    require(args.operation != "publish" or (args.draft_release_id and args.preparation_commit),
            "Publishing requires the exact prepared draft ID and preparation commit")
    require(official_actions_context() and os.environ.get("GITHUB_REPOSITORY") == REPO
            and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_EVENT_NAME") in {"workflow_dispatch", "workflow_run"},
            "Publication must run through an authorized workflow on this repository's main branch")
    if verifying_public and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        require(args.preparation_commit, "Manual verification requires the original preparation SHA from the Actions summary")
    commit = args.source_commit
    procedure_commit = command("git", "rev-parse", "HEAD")
    require(re.fullmatch(r"[0-9a-f]{40}", procedure_commit), "Invalid publication procedure commit")
    if os.environ["GITHUB_EVENT_NAME"] == "workflow_run":
        from automatic_release import accepted_paths, validate_publication
        from acceptance_ci import read_record
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        paths = accepted_paths(event, procedure_commit)
        record_path = f".github/release-acceptance/v{committed_version(commit)}.json"
        require(record_path in paths and args.operation in {"prepare-and-publish", "verify-public"}
                and not args.preparation_commit,
                "Automatic publication must use the acceptance verified by the completed main CI")
        validate_publication(read_record(record_path, procedure_commit), args.run_id, commit, args.channel)
    require(args.operation in {"publish", "verify-public"} or not args.preparation_commit,
            "Preparation uses the current main commit; leave preparation_commit empty")
    # Keep the generated provenance byte-for-byte stable across the two phases.
    # Current main still supplies the procedure and must retain the same acceptance.
    publication_commit = args.preparation_commit or procedure_commit
    subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"], check=True)
    if args.preparation_commit:
        subprocess.run(["git", "merge-base", "--is-ancestor", publication_commit, "HEAD"], check=True)
        subprocess.run(["git", "merge-base", "--is-ancestor", commit, publication_commit], check=True)
    version = committed_version(commit)
    publication_channel(version, args.channel)
    acceptance = acceptance_bytes = None
    if requires_installation_profile(version):
        validator = load_module("newpat_release_acceptance", PROJECT / ".github/scripts/release_acceptance.py")
        acceptance, acceptance_bytes = validator.load(version, commit, int(args.run_id), publication_commit, source_bytes)
        if validator.explicit_publication_contract(version):
            require(acceptance["publication_channel"] == args.channel,
                    "Publication channel differs from the committed acceptance")
        if args.preparation_commit and publication_commit != procedure_commit:
            _, current_acceptance_bytes = validator.load(version, commit, int(args.run_id), procedure_commit, source_bytes)
            require(acceptance_bytes == current_acceptance_bytes,
                    "Committed acceptance changed since preparation")
    require_publication_supported(version, acceptance, commit, int(args.run_id))
    if acceptance is not None:
        verify_research_baseline(acceptance, validator)
    run = api(f"actions/runs/{args.run_id}")
    validate_run(run, commit, int(args.run_id))
    if research_schema(acceptance, INSTALLED_SCHEMA):
        from acceptance_ci import verify_companion
        candidate.validate_build_time(acceptance, run)
        verify_companion(acceptance, publication_commit)
    if requires_installation_profile(version):
        require(run.get("event") == "workflow_dispatch", "Joint publication requires a manually dispatched installer build")
    jobs = api(f"actions/runs/{args.run_id}/jobs?per_page=100")["jobs"]
    for name in required_build_jobs(version):
        matches = [job for job in jobs if job["name"] == name]
        require(len(matches) == 1 and matches[0]["conclusion"] == "success", f"Missing successful job: {name}")
    with tempfile.TemporaryDirectory(prefix="newpat-release-") as temporary:
        root = Path(temporary)
        download_build_artifacts(args.run_id, root / "artifacts", ("newpat-windows-setup", "newpat-runtime-assets"),
                                 verifying_public=verifying_public)
        runtime = root / "artifacts/newpat-runtime-assets"
        build_manifest = json.loads((runtime / MANIFEST).read_text(encoding="utf-8"))
        require(build_manifest["version"] == version, "Manifest version differs from the built commit")
        complete_runtime_download(args.run_id, runtime, version, verifying_public=verifying_public)
        desktop = None
        if requires_desktop_bundle(build_manifest["version"]):
            desktop = root / "artifacts/newpat-docker-desktop"
            download_build_artifacts(args.run_id, desktop, ("newpat-docker-desktop",),
                                     verifying_public=verifying_public)
        output = root / "release"
        if requires_installation_profile(version):
            download_build_artifacts(args.run_id, root / "artifacts", ("newpat-linux-setup", "newpat-installer-set-evidence"),
                                     verifying_public=verifying_public)
            macos = None
            if requires_macos(version):
                download_build_artifacts(args.run_id, root / "artifacts", ("newpat-macos-setup-arm64", "newpat-macos-setup-x86_64"),
                                         verifying_public=verifying_public)
                macos = {arch: root / f"artifacts/newpat-macos-setup-{arch}" for arch in ("arm64", "x86_64")}
            source_project = root / "build-source"
            extract_build_source(commit, source_project)
            manifest = prepare_installer_set(
                root / "artifacts/newpat-windows-setup", runtime,
                root / "artifacts/newpat-linux-setup", root / "artifacts/newpat-installer-set-evidence",
                output, commit, acceptance, acceptance_bytes, int(args.run_id), publication_commit, source_project,
                channel=args.channel, macos=macos)
        else:
            manifest = prepare_assets(root / "artifacts/newpat-windows-setup", runtime,
                                      output, commit, desktop=desktop)
        tag = manifest["release_tag"]
        notes = release_notes(commit, publication_commit, manifest["version"], acceptance)
        notes += (f"\n\n## Build distribuita\n\nCommit: `{commit}`.\n\n"
                  f"[Build verificata]({run['html_url']}): test Linux e Windows, regressioni scientifiche, "
                  "caricamento/esecuzione/ricaricamento nel motore distribuito e compilazione EXE superati.\n")
        if requires_desktop_bundle(manifest["version"]):
            notes += ("\nPer l'installazione WSL scaricare soltanto **NewPat-Setup.exe**: include "
                      "i componenti NewPat e i due archivi runtime. Dopo l'installazione, avviare NewPat "
                      "dal collegamento creato. Non occorre scaricare o disporre manualmente gli archivi "
                      "in una cartella assets. Windows puo' richiedere Internet o un riavvio per WSL.\n\n")
            if requires_desktop_installer(manifest["version"]):
                notes += ("Per Docker Desktop scaricare soltanto **NewPat-DockerDesktop-Setup.exe**, "
                          "con Docker Desktop gia' installato e avviato in modalita' Linux. Dopo il setup "
                          "aprire il collegamento **NewPat (Docker Desktop)**. Il pacchetto include Python, "
                          "l'applicazione e il runtime scientifico; non richiede di estrarre ZIP. ")
            else:
                notes += "Lo ZIP Docker Desktop e' una distribuzione alternativa per chi dispone gia' di Docker Desktop. "
            notes += "Gli archivi runtime separati sono conservati come asset di recupero e verifica.\n"
        modern_testing = is_modern_release(version) and args.channel == "testing"
        if modern_testing:
            notes += (f"\nPer installare questa versione Testing su Windows usare lo ZIP completo "
                      f"**{windows_complete_filename(version)}**. Il setup online scarica la release stabile. "
                      "Per Ubuntu 24.04 x86_64 usare il pacchetto **newpat-desktop_*.deb** tramite APT. "
                      "Il record di accettazione descrive le verifiche di distribuzione.\n")
        elif requires_windows_bootstrap(version):
            notes += ("\nPer Windows **NewPat-Setup.exe** e' un installer online: scarica e verifica "
                      "il pacchetto applicativo separato della release stabile. Include il Python "
                      "necessario al download; non include il motore scientifico. L'installer di base "
                      "ha una propria versione e viene riutilizzato per gli aggiornamenti compatibili. "
                      "Per Ubuntu 24.04 x86_64 usare **newpat-desktop_*.deb** tramite APT. "
                      "I risultati dell'accettazione sono in `desktop-acceptance.json`; "
                      "non costituiscono una validazione clinica o di dominio.\n")
        elif requires_installation_profile(manifest["version"]):
            notes += ("\nPer Windows scaricare **NewPat-Setup.exe**; per Ubuntu 24.04 x86_64 scaricare "
                      "il pacchetto **newpat-desktop_*.deb** e installarlo tramite APT. "
                      "Entrambi contengono lo stesso archivio scientifico verificato. "
                      "I risultati dell'accettazione dei pacchetti sono in `desktop-acceptance.json`; "
                      "non costituiscono una validazione clinica o di dominio.\n")
        if requires_macos(manifest["version"]):
            notes += (f"\nPer macOS scaricare **NewPat-{version}-macos-arm64.pkg** (Apple Silicon) "
                      f"oppure **NewPat-{version}-macos-x86_64.pkg** (Intel). I pacchetti applicativi "
                      "provengono dallo stesso commit. "
                      "I controlli nativi dei pacchetti macOS sono registrati nei report per architettura; "
                      "non attestano l'esecuzione della macchina virtuale su un Mac fisico. "
                      "Le prove effettivamente effettuate e quelle ancora da svolgere sono distinte "
                      "nel record di accettazione.\n")
        if requires_windows_zip(version):
            entrypoint = "1_INSTALL.cmd"
            zip_label = "Installazione dello ZIP Windows" if modern_testing else "Metodo aggiuntivo Windows"
            notes += (f"\n{zip_label}: **{windows_complete_filename(version)}**. "
                      f"Estrarre completamente e avviare **{entrypoint}** con doppio clic. "
                      "Include Python, filesystem WSL e motore scientifico; Windows puo' richiedere Internet "
                      "per i propri prerequisiti WSL. " +
                      ("L'installazione viene creata nella sottocartella **NewPat** della cartella estratta; "
                       "avviare il collegamento locale, senza menu Start. Se Windows segnala la provenienza "
                       "Internet, seguire la procedura di verifica e sblocco documentata. "
                       if requires_windows_bootstrap(version) else
                       "Aprire poi **NewPat ZIP** dal menu Start. ") +
                      "Il canale ZIP conserva la propria installazione e usa un feed aggiornamenti separato. "
                      "La compatibilita' con Smart App Control sul dispositivo finale resta da verificare.\n")
        notes = notes.strip()
        files = {path.name: path for path in output.iterdir()}
        operation = "prepare" if args.operation == "prepare-and-publish" else args.operation
        release = process_release(operation, files, commit, tag, manifest["version"], notes, root,
                                  channel=args.channel, draft_id=args.draft_release_id)
        if args.operation == "prepare-and-publish":
            # The explicit one-run mode retains the verified local bytes and
            # preparation commit. Publishing independently rereads that exact
            # draft and checks all remote digests, metadata and tag before PATCH.
            release = process_release("publish", files, commit, tag, manifest["version"], notes, root,
                                      channel=args.channel, draft_id=str(release["id"]))
        action = {"prepare": "Prepared private draft", "verify-public": "Verified existing public release"}.get(
            args.operation, "Published")
        report = (f"{action} [{tag}]({release['html_url']}) from `{commit}`.\n\n"
                  f"Build run: `{args.run_id}`; channel: `{args.channel}`; release ID: `{release['id']}`; "
                  f"preparation commit: `{publication_commit}`.\n\n"
                  f"All {len(files)} release assets match their verified SHA-256 digests.\n")
        if args.operation == "prepare":
            report += ("\nNo release was published. Review this draft, then run the manual workflow with operation=publish "
                       "and the same build run, source, channel, draft ID and preparation commit.\n")
        print(report)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write(report)


if __name__ == "__main__":
    main()
