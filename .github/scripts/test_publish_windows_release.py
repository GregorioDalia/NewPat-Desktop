import copy
from contextlib import ExitStack
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
import tempfile
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
import zipfile

SPEC = importlib.util.spec_from_file_location("publisher", Path(__file__).with_name("publish_windows_release.py"))
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)
COMMIT = "a" * 40
OFFICIAL_CONTEXT = {"GITHUB_REPOSITORY": publisher.REPO, "GITHUB_REPOSITORY_ID": publisher.REPOSITORY_ID}
OFFICIAL_REPO = {"full_name": publisher.REPO, "id": int(publisher.REPOSITORY_ID)}


class ReleaseGuards(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.setup = self.root / "setup"
        self.runtime = self.root / "runtime"
        self.setup.mkdir()
        self.runtime.mkdir()
        self.sources = {
            "distribution-files.txt": b"distribution-files.txt\nREADME.md\npyproject.toml\n",
            "README.md": b"approved\n",
            "pyproject.toml": b'[project]\nversion = "0.3.0a1"\n',
        }
        self.manifest = {
            "schema_version": 1, "version": "0.3.0a1", "release_tag": "v0.3.0a1", "source_commit": COMMIT,
            "rootfs_provenance": {"source_commit": COMMIT},
            "source_sha256": {n: hashlib.sha256(b).hexdigest() for n, b in self.sources.items()}, "assets": {},
        }
        (self.setup / "NewPat-Setup.exe").write_bytes(b"installer fixture")
        for key, stem in (("rootfs", "newpat-wsl-rootfs"), ("scientific_image", "newpat-scientific-runtime")):
            name = f"{stem}-0.3.0a1-amd64.tar.gz"
            path = self.runtime / name
            path.write_bytes(key.encode())
            self.manifest["assets"][key] = {"file": name, "size": path.stat().st_size, "sha256": publisher.sha256(path),
                "url": f"https://github.com/{publisher.REPO}/releases/download/v0.3.0a1/{name}"}
        self.write_manifests()

    def write_manifests(self):
        data = json.dumps(self.manifest).encode()
        for folder in (self.setup, self.runtime):
            (folder / publisher.MANIFEST).write_bytes(data)
        for folder, names in ((self.setup, ["NewPat-Setup.exe"]), (self.runtime,
            [publisher.MANIFEST] + [a["file"] for a in self.manifest["assets"].values()])):
            (folder / "SHA256SUMS").write_text("".join(f"{publisher.sha256(folder/n)}  {n}\n" for n in names))

    def prepare(self, desktop=None):
        return publisher.prepare_assets(self.setup, self.runtime, self.root / "release", COMMIT,
                                        read_source=lambda commit, name: self.sources[name], desktop=desktop)

    def make_wsl_package(self, version):
        previous_version = self.manifest["version"]
        self.manifest["version"] = version
        self.manifest["release_tag"] = f"v{version}"
        self.manifest["runtime_image"] = "sha256:" + "b" * 64
        self.sources["pyproject.toml"] = f'[project]\nversion = "{version}"\n'.encode()
        self.manifest["source_sha256"]["pyproject.toml"] = hashlib.sha256(
            self.sources["pyproject.toml"]).hexdigest()
        for entry in self.manifest["assets"].values():
            old = entry["file"]
            entry["file"] = old.replace(previous_version, version)
            entry["url"] = entry["url"].replace(previous_version, version)
            (self.runtime / old).rename(self.runtime / entry["file"])
        self.write_manifests()
        (self.setup / "NewPat.exe").write_bytes(b"MZ launcher fixture")
        self.write_installer_evidence()

    def test_windows_review_stdin_entrypoint_verifies_sources_in_an_isolated_interpreter(self):
        workflow = (publisher.PROJECT / ".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
        step = workflow.split("- name: Verify the final WSL package without publishing", 1)[1].split("- name:", 1)[0]
        program = textwrap.dedent(re.search(r"@'\n(.*?)^ *'@ \| python -", step, re.M | re.S)[1])
        for folder in (".github/scripts", "src"):
            shutil.copytree(publisher.PROJECT / folder, self.root / folder,
                            ignore=shutil.ignore_patterns("__pycache__"))
        for name, data in self.sources.items():
            (self.root / name).write_bytes(data)
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                                            *args], cwd=self.root, text=True).strip()
        git("init", "--quiet")
        git("add", "--", *self.sources)
        git("commit", "-qm", "fixture")
        commit = git("rev-parse", "HEAD")
        self.manifest.update(source_commit=commit, rootfs_provenance={"source_commit": commit})
        self.write_manifests()
        build = self.root / "build"
        build.mkdir()
        self.runtime.rename(build / "assets")
        self.setup.rename(build / "output")
        def run_step():
            return subprocess.run([sys.executable, "-I", "-"], input=program, text=True, capture_output=True,
                                  cwd=self.root)
        check = run_step()
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual({path.name for path in build.iterdir()}, {"assets", "output"})
        linux = build / "linux"
        linux.mkdir()
        shutil.copyfile(build / "assets" / publisher.MANIFEST, linux / publisher.MANIFEST)
        rootfs = build / "assets" / self.manifest["assets"]["rootfs"]["file"]
        rootfs.write_bytes(b"X" * rootfs.stat().st_size)
        for expected in ("Runtime asset hash/size mismatch", "Invalid runtime asset"):
            with self.subTest(expected=expected):
                for result in (run_step(), subprocess.run([
                    sys.executable, str(publisher.PROJECT / ".github/scripts/verify_installer_set.py"),
                    "--windows-dir", "build/output", "--linux-dir", "build/linux", "--assets-dir", "build/assets",
                    "--output-dir", "build/verified", "--source-commit", commit,
                ], cwd=self.root, text=True, capture_output=True)):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"{expected}: {rootfs.name}", result.stderr)
            rootfs.unlink(missing_ok=True)
        (build / "output" / publisher.MANIFEST).write_bytes(b"altered")
        rejected = run_step()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Installer/runtime manifests differ", rejected.stderr)

    def test_in_place_checks_and_publication_stage_use_the_same_verified_files(self):
        def verify():
            return publisher.verify_assets(self.setup, self.runtime, COMMIT,
                                           read_source=lambda commit, name: self.sources[name])
        with patch.object(publisher.shutil, "copyfile", side_effect=AssertionError("unexpected copy")):
            manifest, files, digests = verify()
        self.assertEqual(self.prepare(), manifest)
        stage = self.root / "release"
        self.assertEqual(publisher.checksums(stage / "SHA256SUMS"), digests)
        self.assertEqual(set(files), {p.name for p in stage.iterdir()} - {"SHA256SUMS"})
        for name, source in files.items():
            self.assertEqual(source.read_bytes(), (stage / name).read_bytes())
        rootfs = files[manifest["assets"]["rootfs"]["file"]]
        rootfs.write_bytes(b"X" * rootfs.stat().st_size)
        with self.assertRaisesRegex(ValueError, "Runtime asset hash/size mismatch"):
            verify()
        rootfs.unlink()
        with self.assertRaisesRegex(ValueError, "Invalid runtime asset"):
            verify()

    def test_bootstrap_fingerprint_covers_exact_compiler_provisioning(self):
        path = publisher.PROJECT / ".github/scripts/windows_bootstrap.py"
        spec = importlib.util.spec_from_file_location("bootstrap_identity_contract", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(publisher.BOOTSTRAP_SOURCES, module.BOOTSTRAP_SOURCES)
        self.assertIn(".github/scripts/install_inno.ps1", publisher.BOOTSTRAP_SOURCES)

    def test_release_rejects_preexisting_installation_identity(self):
        self.make_desktop_package("0.9.99")
        expected = publisher.DESKTOP_INSTALLATION_PROFILE
        for key in ("app_id", "app_dir_name", "data_dir_name", "distro_prefix"):
            profile = dict(expected, **{key: "other-product"})
            self.manifest["installation_profile"] = profile
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, "isolated desktop namespace"):
                publisher.verify_installation_profile(self.manifest, COMMIT, lambda *_: json.dumps(profile))
        self.manifest["installation_profile"] = expected
        publisher.verify_installation_profile(self.manifest, COMMIT, lambda *_: json.dumps(expected))

    def test_online_bootstrap_is_bound_separately_from_versioned_payload(self):
        self.make_desktop_package("0.8.99")
        manifest_bytes = (self.setup / publisher.MANIFEST).read_bytes()
        for name in publisher.BOOTSTRAP_SOURCES:
            self.manifest["source_sha256"][name] = "a" * 64
        inventory = self.setup / "application-files.json"
        inventory.write_bytes(b"reviewed inventory fixture")
        payload = {"file": "NewPat-0.8.99-Windows-payload.zip", "sha256": "b" * 64,
                   "version": "0.8.99", "source_commit": COMMIT}
        inputs = {name: self.manifest["source_sha256"][name] for name in publisher.BOOTSTRAP_SOURCES}
        inputs[f".distribution/{publisher.PYTHON_NAME}"] = publisher.PYTHON_SHA256
        record = {
            "schema_version": 2, "distribution": "online-bootstrap", "bootstrap_version": "2.0.0",
            "version": "0.8.99", "source_commit": COMMIT, "file": "NewPat-Setup.exe",
            "sha256": publisher.sha256(self.setup / "NewPat-Setup.exe"),
            "size": (self.setup / "NewPat-Setup.exe").stat().st_size,
            "installer_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "application_inventory_sha256": publisher.sha256(inventory),
            "installation_profile": publisher.DESKTOP_INSTALLATION_PROFILE,
            "bootstrap_inputs_sha256": inputs, "payload_record": payload,
        }
        (self.setup / "NewPat.exe").unlink()
        path = self.setup / "installer-build.json"
        with patch.object(publisher, "verify_windows_payload", return_value=payload):
            path.write_text(json.dumps(record))
            publisher.verify_installer_build(self.setup, self.manifest, manifest_bytes, COMMIT)
            for field, value in (
                ("bootstrap_version", "0.8.99"), ("source_commit", "f" * 40),
                ("application_inventory_sha256", "0" * 64),
                ("bootstrap_inputs_sha256", dict(inputs, **{publisher.BOOTSTRAP_SOURCES[0]: "0" * 64})),
                ("payload_record", dict(payload, sha256="0" * 64)),
            ):
                path.write_text(json.dumps(dict(record, **{field: value})))
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "bootstrap/payload"):
                    publisher.verify_installer_build(self.setup, self.manifest, manifest_bytes, COMMIT)

    def make_dual_package(self, version="0.4.0"):
        self.make_wsl_package(version)
        self.desktop = self.root / "desktop"
        self.desktop.mkdir()
        self.package_name = f"NewPat-DockerDesktop-{version}-windows-x64.zip"
        launcher = (self.setup / "NewPat.exe").read_bytes()
        python_archive = b"portable Python fixture"
        python_hash = hashlib.sha256(python_archive).hexdigest()
        pin = patch.object(publisher, "PYTHON_SHA256", python_hash)
        pin.start()
        self.addCleanup(pin.stop)
        scientific = self.manifest["assets"]["scientific_image"]
        runtime = {
            "schema_version": 1, "image_id": self.manifest["runtime_image"],
            "source_reference": f"v{version}", "os": "linux", "architecture": "amd64",
            "archive_sha256": scientific["sha256"], "archive_bytes": scientific["size"],
            "source_commit": COMMIT, "installer_manifest_sha256": publisher.sha256(self.setup / publisher.MANIFEST),
        }
        release = {
            "schema_version": 1, "package_version": version,
            "source_git": {"commit": COMMIT, "dirty": False, "available": True},
            "source_sha256": self.manifest["source_sha256"], "runtime": runtime,
            "launcher": {"file": "NewPat.exe", "sha256": hashlib.sha256(launcher).hexdigest(), "size": len(launcher)},
            "python": {"version": "3.12.10", "architecture": "amd64", "archive_sha256": python_hash},
        }
        self.package_entries = {"newpat-desktop/" + name: contents for name, contents in self.sources.items()}
        self.package_entries.update({
            "newpat-desktop/release.json": json.dumps(release).encode(),
            "newpat-desktop/NewPat.exe": launcher,
            "newpat-desktop/.distribution/" + publisher.PYTHON_NAME: python_archive,
            "newpat-desktop/.distribution/runtime.tar": (self.runtime / scientific["file"]).read_bytes(),
            "newpat-desktop/.distribution/runtime.json": json.dumps(runtime).encode(),
        })
        self.write_package()

    def write_package(self):
        path = self.desktop / self.package_name
        with zipfile.ZipFile(path, "w") as archive:
            for name, contents in self.package_entries.items():
                archive.writestr(name, contents)
        evidence = {
            "schema_version": 1, "version": self.manifest["version"], "source_commit": COMMIT,
            "file": self.package_name, "sha256": publisher.sha256(path), "size": path.stat().st_size,
            "launcher_sha256": publisher.sha256(self.setup / "NewPat.exe"),
        }
        (self.desktop / "package-build.json").write_text(json.dumps(evidence), encoding="utf-8")
        self.write_installer_evidence()

    def write_installer_evidence(self):
        installer = self.setup / "NewPat-Setup.exe"
        evidence = {
            "schema_version": 1, "distribution": "self-contained-wsl",
            "version": self.manifest["version"], "source_commit": COMMIT,
            "file": "NewPat-Setup.exe", "sha256": publisher.sha256(installer), "size": installer.stat().st_size,
            "installer_manifest_sha256": publisher.sha256(self.setup / publisher.MANIFEST),
            "launcher_sha256": publisher.sha256(self.setup / "NewPat.exe"),
            "embedded_assets": {
                key: {field: self.manifest["assets"][key][field] for field in ("file", "sha256", "size")}
                for key in ("rootfs", "scientific_image")
            },
        }
        if "installation_profile" in self.manifest:
            evidence["installation_profile"] = self.manifest["installation_profile"]
        (self.setup / "installer-build.json").write_text(json.dumps(evidence), encoding="utf-8")

    def make_desktop_package(self, version="0.6.0"):
        # Stable publication tests must not inherit an experimental checkout identity.
        profile_bytes = json.dumps(publisher.DESKTOP_INSTALLATION_PROFILE).encode()
        self.sources[publisher.INSTALLATION_PROFILE_SOURCE] = profile_bytes
        self.sources["distribution-files.txt"] = ("\n".join(sorted(self.sources)) + "\n").encode()
        self.manifest["source_sha256"] = {
            name: hashlib.sha256(content).hexdigest() for name, content in self.sources.items()
        }
        self.manifest["installation_profile"] = json.loads(profile_bytes)
        self.make_wsl_package(version)

    def make_docker_installer(self):
        self.make_dual_package("0.4.1")
        (self.desktop / "NewPat-DockerDesktop-Setup.exe").write_bytes(b"Docker installer fixture")
        self.write_docker_installer_evidence()

    def write_docker_installer_evidence(self):
        installer = self.desktop / "NewPat-DockerDesktop-Setup.exe"
        package = self.desktop / self.package_name
        scientific = self.manifest["assets"]["scientific_image"]
        staged_hashes = {name.removeprefix("newpat-desktop/"): hashlib.sha256(contents).hexdigest()
                         for name, contents in self.package_entries.items()}
        staged_hashes[".distribution/docker-desktop.json"] = hashlib.sha256(
            b'{"schema_version":1,"distribution":"docker-desktop-installer"}\n').hexdigest()
        evidence = {
            "schema_version": 1, "distribution": "self-contained-docker-desktop",
            "version": self.manifest["version"], "source_commit": COMMIT,
            "file": installer.name, "sha256": publisher.sha256(installer), "size": installer.stat().st_size,
            "package_file": package.name, "package_sha256": publisher.sha256(package),
            "package_bytes": package.stat().st_size,
            "installer_manifest_sha256": publisher.sha256(self.setup / publisher.MANIFEST),
            "launcher_sha256": publisher.sha256(self.setup / "NewPat.exe"),
            "runtime_archive_sha256": scientific["sha256"], "runtime_archive_bytes": scientific["size"],
            "staged_files_sha256": staged_hashes,
        }
        (self.desktop / "docker-installer-build.json").write_text(json.dumps(evidence), encoding="utf-8")

    def joint_fixture(self, version="0.6.0"):
        self.make_desktop_package(version)
        linux = self.root / "linux"
        evidence = self.root / "pair"
        linux.mkdir()
        evidence.mkdir()
        package = linux / f"newpat-desktop_{version}_amd64.deb"
        package.write_bytes(b"deb fixture; actual package validation is covered by builder tests")
        for name in ("linux-installer-build.json", "linux-installation-check.json", "linux-dependency-check.json"):
            (linux / name).write_text("{}")
        actual = {
            "schema_version": 1, "version": version, "source_commit": COMMIT,
            "installer_manifest_sha256": publisher.sha256(self.setup / publisher.MANIFEST),
            "scientific_archive": self.manifest["assets"]["scientific_image"],
            "windows": {"file": "NewPat-Setup.exe", "sha256": publisher.sha256(self.setup / "NewPat-Setup.exe")},
            "linux": {"file": package.name, "sha256": publisher.sha256(package)},
            "publication_authorized": False,
        }
        (evidence / "installer-set-check.json").write_text(json.dumps(actual))
        validator = publisher.load_module("acceptance_fixture", Path(__file__).with_name("release_acceptance.py"))
        record = validator.template(actual, 123)
        record["decision"] = "accepted"
        for test in record["tests"].values():
            test.update(result="passed", tester="Test operator", tested_at="2026-01-01T12:00:00Z",
                        evidence=["https://github.com/example/repository/issues/1"])
        return linux, evidence, actual, validator, record

    def prepare_joint(self, linux, evidence, actual, validator, record):
        calls = []
        def verify_set(*args, **kwargs):
            calls.append((args, kwargs))
            return {key: value for key, value in actual.items() if not key.startswith("macos_")}
        original = publisher.prepare_assets
        original_load = publisher.load_module
        def prepare(*args, **kwargs):
            return original(*args, **kwargs, read_source=lambda commit, name: self.sources[name])
        def load(name, path):
            if path.name == "release_acceptance.py":
                return validator
            if path.name == "verify_installer_set.py":
                return SimpleNamespace(verify_set=verify_set,
                    requires_windows_audit=original_load(name, path).requires_windows_audit)
            return original_load(name, path)
        with patch.object(publisher, "load_module", side_effect=load), \
                patch.object(publisher, "prepare_assets", side_effect=prepare):
            result = publisher.prepare_installer_set(
                self.setup, self.runtime, linux, evidence, self.root / "release", COMMIT,
                record, json.dumps(record).encode(), 123, "b" * 40, self.root / "exact-built-source",
                macos=getattr(self, "native_directories", None))
        return result, calls

    def test_joint_assets_require_fresh_verification_and_publish_both_packages_and_evidence(self):
        parts = self.joint_fixture()
        result, calls = self.prepare_joint(*parts)
        self.assertEqual(result["version"], "0.6.0")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], {"project": self.root / "exact-built-source"})
        digests = publisher.checksums(self.root / "release/SHA256SUMS")
        self.assertIn("NewPat-Setup.exe", digests)
        self.assertIn(parts[2]["linux"]["file"], digests)
        for name in ("installer-set-check.json", "desktop-acceptance.json", "linux-dependency-check.json",
                     "linux-installation-check.json", "release-provenance.json", "update-manifest.json"):
            self.assertIn(name, digests)
            self.assertEqual(publisher.sha256(self.root / "release" / name), digests[name])
        provenance = json.loads((self.root / "release/release-provenance.json").read_text())
        self.assertEqual(provenance["source_commit"], COMMIT)
        self.assertEqual(provenance["publication_commit"], "b" * 40)
        self.assertFalse(any("DockerDesktop" in name for name in digests))
        update = json.loads((self.root / "release/update-manifest.json").read_text())
        self.assertEqual(update["product"], "newpat-desktop")
        self.assertEqual(update["channel"], "testing")
        self.assertEqual(update["source_commit"], COMMIT)
        self.assertEqual(update["minimum_updater_version"], 1)
        self.assertEqual({asset["platform"] for asset in update["assets"]},
                         {"windows-x86_64", "linux-x86_64"})
        for asset in update["assets"]:
            self.assertEqual(asset["sha256"], digests[asset["name"]])
            self.assertEqual(asset["size"], (self.root / "release" / asset["name"]).stat().st_size)
            self.assertEqual(asset["url"],
                f"https://github.com/{publisher.REPO}/releases/download/v0.6.0/{asset['name']}")

    def test_research_release_includes_limited_source_evidence_and_pinned_notes_provenance(self):
        parts = self.joint_fixture()
        record = parts[-1]
        record.pop("tests")
        evidence = ["https://github.com/example/repository/blob/commit/evidence.md"]
        record.update(schema_version=2, decision="accepted-for-research", scope="pre-1.0-research",
                      review={"reviewer": "Test reviewer", "reviewed_at": "2026-01-01T12:00:00Z",
                              "evidence": evidence},
                      observed_baseline={"source_commit": "c" * 40,
                          "observations": ["installation_ready", "scientific_self_tests"],
                          "evidence": evidence, "source_equivalence_scope": parts[-2].SOURCE_EQUIVALENCE_SCOPE},
                      deferred_desktop_scenarios=sorted(parts[-2].SCENARIOS),
                      domain_validation="planned-for-0.7")
        check = {"baseline_source_commit": "c" * 40, "source_commit": COMMIT,
                 "scope": parts[-2].SOURCE_EQUIVALENCE_SCOPE, "files_verified": 179}
        with patch.object(parts[-2], "verify_baseline", return_value=check) as compare:
            self.prepare_joint(*parts)
        compare.assert_called_once_with(record, publisher.source_bytes)
        output = self.root / "release"
        self.assertEqual(json.loads((output / "baseline-source-check.json").read_text()), check)
        self.assertEqual(publisher.checksums(output / "SHA256SUMS")["baseline-source-check.json"],
                         publisher.sha256(output / "baseline-source-check.json"))
        provenance = json.loads((output / "release-provenance.json").read_text())
        self.assertEqual(provenance["release_notes_commit"], "b" * 40)
        self.assertEqual(provenance["acceptance_scope"], "pre-1.0-research")
        self.assertEqual(json.loads((output / "desktop-acceptance.json").read_text()), record)

    def test_update_manifest_rejects_replaced_package_after_pair_verification(self):
        parts = self.joint_fixture()
        self.prepare_joint(*parts)
        (self.root / "release/NewPat-Setup.exe").write_bytes(b"different installer")
        with self.assertRaisesRegex(ValueError, "differs from the accepted build"):
            publisher.write_update_manifest(self.root / "release", self.manifest, parts[2], "testing")

    def test_reviewed_research_release_publishes_client_evidence_and_exact_delta(self):
        parts = self.joint_fixture("0.7.1")
        validator, record = parts[-2:]
        for name in ("windows-client-check.json", "application-files.json"):
            (self.setup / name).write_text(json.dumps({"fixture": name}), encoding="utf-8")
        record.pop("tests")
        evidence = ["https://github.com/example/repository/blob/commit/evidence.md"]
        delta = [{"path": "src/nipat/wizard.py", "before_sha256": "1" * 64, "after_sha256": "2" * 64}]
        record.update(schema_version=3, decision="accepted-for-research", scope="pre-1.0-research",
                      review={"reviewer": "Test reviewer", "reviewed_at": "2026-01-01T12:00:00Z",
                              "evidence": evidence},
                      observed_baseline={"source_commit": "c" * 40,
                          "observations": ["installation_ready", "automatic_workflow_sample_analysis"],
                          "evidence": evidence, "source_equivalence_scope": validator.REVIEWED_SOURCE_SCOPE},
                      deferred_desktop_scenarios=sorted(validator.SCENARIOS),
                      domain_validation="pending-domain-researchers", reviewed_source_changes=delta)
        check = {"baseline_source_commit": "c" * 40, "source_commit": COMMIT,
                 "scope": validator.REVIEWED_SOURCE_SCOPE, "unchanged_files_verified": 170,
                 "reviewed_source_changes": delta, "candidate_windows_installation_claimed": False}
        with patch.object(validator, "verify_baseline", return_value=check) as compare:
            self.prepare_joint(*parts)
        compare.assert_called_once_with(record, publisher.source_bytes)
        output = self.root / "release"
        self.assertEqual(json.loads((output / "baseline-source-check.json").read_text()), check)
        for name in ("windows-client-check.json", "application-files.json"):
            self.assertEqual((output / name).read_bytes(), (self.setup / name).read_bytes())
            self.assertEqual(publisher.checksums(output / "SHA256SUMS")[name], publisher.sha256(output / name))
        provenance = json.loads((output / "release-provenance.json").read_text())
        self.assertEqual(provenance["release_notes_commit"], "b" * 40)
        self.assertEqual(provenance["acceptance_scope"], "pre-1.0-research")
        update = json.loads((output / "update-manifest.json").read_text())
        self.assertEqual(update["version"], "0.7.1")
        self.assertEqual({asset["name"] for asset in update["assets"]},
                         {"NewPat-Setup.exe", "newpat-desktop_0.7.1_amd64.deb"})

    def test_07_joint_release_requires_retained_windows_evidence(self):
        parts = self.joint_fixture("0.7.1")
        with self.assertRaisesRegex(ValueError, "joint release asset"):
            self.prepare_joint(*parts)

    def reliability_fixture(self):
        parts = self.joint_fixture("0.7.2")
        linux, evidence, actual, validator, record = parts
        for name in ("windows-client-check.json", "application-files.json"):
            (self.setup / name).write_text(json.dumps({"fixture": name}), encoding="utf-8")
        upgrade = linux / "linux-upgrade-check.json"
        upgrade.write_text('{"fixture":"verified separately by the set validator"}')
        actual["linux_upgrade_check"] = {"file": upgrade.name, "sha256": publisher.sha256(upgrade)}
        inventory = self.runtime / "component-inventory.json"
        inventory.write_text('{"fixture":"verified separately by the set validator"}')
        actual["component_inventory"] = {"file": inventory.name, "sha256": publisher.sha256(inventory)}
        (evidence / "installer-set-check.json").write_text(json.dumps(actual))
        synthetic = self.root / "synthetic"
        synthetic.mkdir()
        (synthetic / "regression.log").write_text("PASS: expected synthetic counts matched\n")
        qualification = publisher.load_module("qualification_fixture", Path(__file__).with_name("qualification_evidence.py"))
        qualification.build(evidence, actual, {"synthetic": synthetic})
        record.pop("tests")
        links = ["https://github.com/example/repository/blob/commit/evidence.md"]
        record.update(schema_version=4, decision="accepted-for-research", scope="pre-1.0-research",
                      qualification_evidence_sha256=publisher.sha256(evidence / "qualification-evidence.zip"),
                      linux_upgrade_check_sha256=publisher.sha256(upgrade),
                      review={"reviewer": "Test reviewer", "reviewed_at": "2026-01-01T12:00:00Z", "evidence": links},
                      observed_baseline={"source_commit": "c" * 40,
                          "observations": ["installation_ready", "automatic_workflow_sample_analysis"],
                          "evidence": links, "source_comparison_scope": validator.RELIABILITY_SOURCE_SCOPE,
                          "role": "historical-platform-evidence"},
                      deferred_desktop_scenarios=sorted(validator.SCENARIOS),
                      domain_validation="pending-domain-researchers", reviewed_source_changes=[])
        return parts

    def test_reliability_release_preserves_exact_upgrade_and_permanent_qualification_evidence(self):
        parts = self.reliability_fixture()
        with patch.object(parts[-2], "verify_baseline", return_value={"operational_equivalence_claimed": False}):
            self.prepare_joint(*parts)
        output = self.root / "release"
        hashes = publisher.checksums(output / "SHA256SUMS")
        for name in ("linux-upgrade-check.json", "component-inventory.json", "qualification-evidence.json", "qualification-evidence.zip"):
            self.assertEqual(hashes[name], publisher.sha256(output / name))
        self.assertEqual(hashes["qualification-evidence.zip"], parts[-1]["qualification_evidence_sha256"])
        provenance = json.loads((output / "release-provenance.json").read_text())
        self.assertEqual(provenance["release_notes_commit"], "b" * 40)

    def test_reliability_rejects_changed_qualification_bytes_or_acceptance_digest(self):
        parts = self.reliability_fixture()
        archive = parts[1] / "qualification-evidence.zip"
        original = archive.read_bytes()
        archive.write_bytes(original + b"altered")
        with patch.object(parts[-2], "verify_baseline", return_value={}), self.assertRaisesRegex(ValueError, "archive bytes"):
            self.prepare_joint(*parts)
        self.assertFalse((self.root / "release").exists())
        archive.write_bytes(original)
        parts[-1]["qualification_evidence_sha256"] = "f" * 64
        with patch.object(parts[-2], "verify_baseline", return_value={}), self.assertRaisesRegex(ValueError, "differs from the accepted"):
            self.prepare_joint(*parts)

    def multiplatform_fixture(self, version="0.8.2"):
        linux, evidence, actual, validator, record = self.reliability_fixture()
        self.make_desktop_package(version)
        package = linux / f"newpat-desktop_{version}_amd64.deb"
        (linux / actual["linux"]["file"]).rename(package)
        actual.update(version=version, installer_manifest_sha256=publisher.sha256(self.setup / publisher.MANIFEST))
        actual["scientific_archive"] = {key: self.manifest["assets"]["scientific_image"][key]
                                        for key in ("file", "sha256", "size")}
        actual["windows"]["sha256"] = publisher.sha256(self.setup / "NewPat-Setup.exe")
        actual["linux"]["file"] = package.name
        native = publisher.load_module("mac_fixture", Path(__file__).with_name("test_macos_release.py"))
        helper = publisher.load_module("mac_release_fixture", Path(__file__).with_name("macos_release.py"))
        self.native_directories = {arch: native.native_fixture(self.root, arch, self.manifest)
                                   for arch in ("arm64", "x86_64")}
        actual = helper.extend_installer_set(actual, self.native_directories, self.manifest)
        (evidence / "installer-set-check.json").write_text(json.dumps(actual))
        for name in ("qualification-evidence.zip", "qualification-evidence.json"):
            (evidence / name).unlink()
        qualification = publisher.load_module("qualification_fixture", Path(__file__).with_name("qualification_evidence.py"))
        qualification.build(evidence, actual, {"synthetic": self.root / "synthetic"})
        record.update(validator.identity(actual))
        record.update(schema_version=5, qualification_evidence_sha256=publisher.sha256(evidence / "qualification-evidence.zip"),
                      macos_validation={arch: {"status": "not-performed", "evidence": []} for arch in ("arm64", "x86_64")})
        record["observed_baseline"]["source_comparison_scope"] = validator.MULTIPLATFORM_SOURCE_SCOPE
        return linux, evidence, actual, validator, record

    def test_four_installers_have_retained_native_reports_and_compatible_update_feeds(self):
        parts = self.multiplatform_fixture()
        with patch.object(parts[-2], "verify_baseline", return_value={"vendored_r_sources_unchanged": True}):
            self.prepare_joint(*parts)
        output = self.root / "release"
        hashes = publisher.checksums(output / "SHA256SUMS")
        windows_linux = json.loads((output / "update-manifest.json").read_text())
        macos = json.loads((output / "update-manifest-macos.json").read_text())
        self.assertEqual({entry["platform"] for entry in windows_linux["assets"]}, {"windows-x86_64", "linux-x86_64"})
        self.assertEqual({entry["platform"] for entry in macos["assets"]}, {"darwin-arm64", "darwin-x86_64"})
        self.assertEqual({key: value for key, value in windows_linux.items() if key != "assets"},
                         {key: value for key, value in macos.items() if key != "assets"})
        for arch in ("arm64", "x86_64"):
            for name in (f"NewPat-0.8.2-macos-{arch}.pkg", f"macos-{arch}-package-verification.json",
                         f"macos-{arch}-installer-build.json"):
                self.assertEqual(hashes[name], publisher.sha256(output / name))
        for entry in windows_linux["assets"] + macos["assets"]:
            self.assertEqual(entry["sha256"], hashes[entry["name"]])

    def test_10_update_feeds_identify_every_package_and_reject_a_missing_one(self):
        for version, channel in (("1.0.0", "testing"), ("1.0.0", "stable"), ("1.0.1", "stable")):
            with self.subTest(version=version, channel=channel):
                output = self.root / (version + "-" + channel)
                output.mkdir()
                names = {"windows": "NewPat-Setup.exe", "linux": f"newpat-desktop_{version}_amd64.deb",
                         "windows_zip": f"NewPat-{version}-Windows-complete.zip",
                         "windows_payload": f"NewPat-{version}-Windows-payload.zip",
                         "macos_arm64": f"NewPat-{version}-macos-arm64.pkg",
                         "macos_x86_64": f"NewPat-{version}-macos-x86_64.pkg"}
                manifest = {"version": version, "source_commit": COMMIT, "release_tag": "v" + version}
                installer_set = {"version": version, "source_commit": COMMIT}
                for key, name in names.items():
                    path = output / name
                    path.write_bytes(name.encode())
                    installer_set[key] = {"file": name, "sha256": publisher.sha256(path)}
                publisher.write_update_manifest(output, manifest, installer_set, channel)
                advertised = {}
                for feed in output.glob("update-manifest*.json"):
                    record = json.loads(feed.read_bytes())
                    self.assertEqual((record["version"], record["channel"]), (version, channel))
                    advertised.update({item["name"]: item["sha256"] for item in record["assets"]})
                self.assertEqual(advertised, {name: installer_set[key]["sha256"] for key, name in names.items()})
                for key in names:
                    incomplete = installer_set.copy()
                    del incomplete[key]
                    with self.subTest(missing=key), self.assertRaisesRegex(ValueError, "Missing verified installer"):
                        publisher.write_update_manifest(output, manifest, incomplete, channel)

    def test_diagnostic_release_keeps_testing_channel_and_exact_installer_identities(self):
        parts = self.multiplatform_fixture("0.8.5")
        with patch.object(parts[-2], "verify_baseline", return_value={"vendored_r_sources_unchanged": True}):
            self.prepare_joint(*parts)
        output = self.root / "release"
        manifests = [json.loads((output / name).read_text())
                     for name in ("update-manifest.json", "update-manifest-macos.json")]
        hashes = publisher.checksums(output / "SHA256SUMS")
        for manifest in manifests:
            self.assertEqual(manifest["version"], "0.8.5")
            self.assertEqual(manifest["channel"], "testing")
            for entry in manifest["assets"]:
                self.assertEqual(entry["sha256"], hashes[entry["name"]])
                self.assertIn("/releases/download/v0.8.5/", entry["url"])
        for name in ("NewPat-Setup.exe", "newpat-desktop_0.8.5_amd64.deb",
                     "NewPat-0.8.5-macos-arm64.pkg", "NewPat-0.8.5-macos-x86_64.pkg"):
            self.assertIn(name, hashes)

    def revised_r_fixture(self):
        parts = self.multiplatform_fixture("0.8.9")
        validator, record = parts[-2:]
        record["schema_version"] = 6
        record["observed_baseline"]["source_comparison_scope"] = validator.REVISED_R_SOURCE_SCOPE
        record["scientific_equivalence"] = {
            "reference_source_commit": validator.R_REFERENCE_COMMIT,
            "report_path": "scientific/r-equivalence/artifacts/r-equivalence.json",
            "report_sha256": "e" * 64, "runtime_image": self.manifest["runtime_image"],
        }
        return parts

    def test_revised_r_evidence_is_required_before_any_assets_are_staged(self):
        parts = self.revised_r_fixture()
        with patch.object(parts[-2], "verify_baseline", return_value={}), \
                patch.object(parts[-2], "verify_scientific_equivalence", side_effect=ValueError("scientific mismatch")) as verify:
            with self.assertRaisesRegex(ValueError, "scientific mismatch"):
                self.prepare_joint(*parts)
        verify.assert_called_once_with(parts[-1], parts[1], self.manifest, publisher.source_bytes)
        self.assertFalse((self.root / "release").exists())

    def test_revised_r_verification_result_is_permanent_and_hashed(self):
        parts = self.revised_r_fixture()
        check = {"source_commit": COMMIT, "report_sha256": "e" * 64, "scope": "synthetic-equivalence-only"}
        with patch.object(parts[-2], "verify_baseline", return_value={"vendored_r_sources_unchanged": False}), \
                patch.object(parts[-2], "verify_scientific_equivalence", return_value=check) as verify:
            self.prepare_joint(*parts)
        verify.assert_called_once()
        output = self.root / "release"
        self.assertEqual(json.loads((output / "scientific-equivalence-check.json").read_text()), check)
        provenance = json.loads((output / "release-provenance.json").read_text())
        self.assertEqual(provenance["scientific_equivalence_report_sha256"], "e" * 64)
        hashes = publisher.checksums(output / "SHA256SUMS")
        self.assertEqual(hashes["scientific-equivalence-check.json"],
                         publisher.sha256(output / "scientific-equivalence-check.json"))

    def test_four_platform_release_cannot_omit_or_replace_native_package(self):
        parts = self.multiplatform_fixture()
        package = next(self.native_directories["arm64"].glob("*.pkg"))
        package.write_bytes(b"different native package")
        with self.assertRaisesRegex(ValueError, "not bound"):
            self.prepare_joint(*parts)
        self.assertFalse((self.root / "release").exists())

    def test_update_manifest_requires_both_matching_source_and_installer_name(self):
        parts = self.joint_fixture()
        self.prepare_joint(*parts)
        for field, value in (("source_commit", "f" * 40), ("version", "0.7.0")):
            altered = copy.deepcopy(parts[2])
            altered[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "source differs"):
                publisher.write_update_manifest(self.root / "release", self.manifest, altered, "testing")
        altered = copy.deepcopy(parts[2])
        altered["linux"]["file"] = "../foreign.deb"
        with self.assertRaisesRegex(ValueError, "filename"):
            publisher.write_update_manifest(self.root / "release", self.manifest, altered, "testing")

    def test_joint_assets_reject_changed_pair_record_before_staging(self):
        parts = self.joint_fixture()
        (parts[1] / "installer-set-check.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "differs from the verified packages"):
            self.prepare_joint(*parts)
        self.assertFalse((self.root / "release").exists())

    def test_joint_assets_reject_other_accepted_installer_before_staging(self):
        parts = self.joint_fixture()
        parts[-1]["linux_installer_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "hashes do not identify"):
            self.prepare_joint(*parts)
        self.assertFalse((self.root / "release").exists())

    def test_joint_publication_requires_success_of_both_installers_and_pair_check(self):
        parts = self.joint_fixture()
        run = {"id": 123, "head_sha": COMMIT, "head_branch": "main", "status": "completed",
               "conclusion": "success", "event": "workflow_dispatch",
               "path": ".github/workflows/windows-installer.yml", "repository": OFFICIAL_REPO,
               "head_repository": OFFICIAL_REPO}
        required = ("windows-checks", "linux-runtime", "windows-installer", "linux-installer", "installer-required")
        for missing in ("linux-installer", "installer-required"):
            jobs = {"jobs": [{"name": name, "conclusion": "success"} for name in required if name != missing]}
            with self.subTest(missing=missing), \
                    patch("sys.argv", ["publisher", "--run-id", "123", "--source-commit", COMMIT]), \
                    patch.dict(os.environ, {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main",
                                            "GITHUB_EVENT_NAME": "workflow_dispatch"}), \
                    patch.object(publisher.subprocess, "run"), \
                    patch.object(publisher, "committed_version", return_value="0.6.0"), \
                    patch.object(publisher, "source_bytes", return_value=json.dumps(parts[-1]).encode()), \
                    patch.object(publisher, "api", side_effect=[run, jobs]), \
                    patch.object(publisher, "command", return_value="b" * 40) as command, \
                    patch.object(publisher, "create_draft") as create:
                with self.assertRaisesRegex(ValueError, f"Missing successful job: {missing}"):
                    publisher.main()
                command.assert_called_once_with("git", "rev-parse", "HEAD")
                create.assert_not_called()

    def test_invalid_pair_cannot_reach_tag_draft_or_upload_operations(self):
        parts = self.joint_fixture()
        run = {"id": 123, "head_sha": COMMIT, "head_branch": "feature/0.6-validation", "status": "completed",
               "conclusion": "success", "event": "workflow_dispatch",
               "path": ".github/workflows/windows-installer.yml", "repository": OFFICIAL_REPO,
               "head_repository": OFFICIAL_REPO}
        jobs = {"jobs": [{"name": name, "conclusion": "success"} for name in (
            "windows-checks", "linux-runtime", "windows-installer", "linux-installer", "installer-required")]}
        def command(*args):
            if args == ("git", "rev-parse", "HEAD"):
                return "b" * 40
            self.assertEqual(args[:3], ("gh", "run", "download"))
            if "newpat-runtime-assets" in args:
                shutil.copytree(self.runtime, Path(args[-1]) / "newpat-runtime-assets")
            return ""
        with patch("sys.argv", ["publisher", "--run-id", "123", "--source-commit", COMMIT]), \
                patch.dict(os.environ, {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main",
                                        "GITHUB_EVENT_NAME": "workflow_dispatch"}), \
                patch.object(publisher.subprocess, "run"), \
                patch.object(publisher, "committed_version", return_value="0.6.0"), \
                patch.object(publisher, "source_bytes", return_value=json.dumps(parts[-1]).encode()), \
                patch.object(publisher, "api", side_effect=[run, jobs]) as api, \
                patch.object(publisher, "command", side_effect=command), \
                patch.object(publisher, "extract_build_source"), \
                patch.object(publisher, "prepare_installer_set", side_effect=ValueError("corrupt pair")), \
                patch.object(publisher, "create_draft") as create, \
                patch.object(publisher, "check_tag") as tag:
            with self.assertRaisesRegex(ValueError, "corrupt pair"):
                publisher.main()
        self.assertEqual(api.call_count, 2)  # Run/jobs reads only.
        create.assert_not_called()
        tag.assert_not_called()

    def test_publication_requires_authorized_main_workflow_before_any_api_or_command(self):
        for operation in ("prepare", "prepare-and-publish"):
            for settings in ({}, {"GITHUB_REPOSITORY": publisher.REPO, "GITHUB_REPOSITORY_ID": "4",
                                  "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch"},
                             {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/feature/test",
                                  "GITHUB_EVENT_NAME": "workflow_dispatch"},
                             {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main",
                              "GITHUB_EVENT_NAME": "push"}):
                with self.subTest(operation=operation, settings=settings), patch.dict(os.environ, settings, clear=True), \
                        patch("sys.argv", ["publisher", "--operation", operation, "--run-id", "123", "--source-commit", COMMIT]), \
                        patch.object(publisher, "command") as command, patch.object(publisher, "api") as api:
                    with self.assertRaisesRegex(ValueError, "authorized workflow"):
                        publisher.main()
                    command.assert_not_called()
                    api.assert_not_called()

    def test_source_snapshot_uses_built_commit_when_publication_docs_changed(self):
        repository = self.root / "git-source"
        repository.mkdir()
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repository, text=True).strip()
        git("init", "-q")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        (repository / "README.md").write_text("built documentation")
        (repository / "distribution-files.txt").write_text("README.md\n")
        git("add", ".")
        git("commit", "-qm", "build")
        built = git("rev-parse", "HEAD")
        (repository / "README.md").write_text("later publication documentation")
        git("add", ".")
        git("commit", "-qm", "acceptance")
        snapshot = self.root / "snapshot"
        original = subprocess.run
        with patch.object(publisher.subprocess, "run", side_effect=lambda *a, **kw:
                          original(*a, **kw, cwd=repository)):
            publisher.extract_build_source(built, snapshot)
        self.assertEqual((snapshot / "README.md").read_text(), "built documentation")
        self.assertEqual((repository / "README.md").read_text(), "later publication documentation")

    def test_combines_both_checksum_lists_without_losing_exe(self):
        self.prepare()
        result = publisher.checksums(self.root / "release/SHA256SUMS")
        self.assertEqual(len(result), 4)
        self.assertIn("NewPat-Setup.exe", result)
        self.assertEqual(len(list((self.root / "release").iterdir())), 5)

    def test_rejects_corrupt_asset_before_staging(self):
        asset = self.manifest["assets"]["scientific_image"]["file"]
        (self.runtime / asset).write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "hash/size mismatch"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_rejects_wrong_exe_checksum(self):
        (self.setup / "NewPat-Setup.exe").write_bytes(b"different exe")
        with self.assertRaisesRegex(ValueError, "Installer checksum"):
            self.prepare()

    def test_rejects_mixed_build_manifests(self):
        (self.runtime / publisher.MANIFEST).write_text("{}")
        with self.assertRaisesRegex(ValueError, "manifests differ"):
            self.prepare()

    def test_rejects_changed_source_and_missing_source_entry(self):
        self.sources["README.md"] = b"different source"
        with self.assertRaisesRegex(ValueError, "Source hash mismatch"):
            self.prepare()
        del self.manifest["source_sha256"]["README.md"]
        self.write_manifests()
        with self.assertRaisesRegex(ValueError, "source list"):
            self.prepare()

    def test_rejects_wrong_rootfs_provenance(self):
        self.manifest["rootfs_provenance"]["source_commit"] = "b" * 40
        self.write_manifests()
        with self.assertRaisesRegex(ValueError, "Rootfs source mismatch"):
            self.prepare()

    def test_rootfs_component_is_bound_to_runtime_sources_without_app_commit(self):
        component = publisher.load_module("test_release_component", publisher.PROJECT / "installer/runtime/component.py")
        source = {name: (publisher.PROJECT / "installer/runtime" / name).read_bytes()
                  for name in component.SOURCE_FILES}
        provenance = {
            "schema_version": 2, "vendor": "newpat-desktop", "purpose": "dedicated-wsl-runtime",
            "source_sha256": {name: hashlib.sha256(value).hexdigest() for name, value in source.items()},
            "apt_packages": {"docker-ce": "29.9.1"}, "base_image": "debian@sha256:" + "d" * 64,
            "docker_engine_version": "Docker version 29.9.1", "compose_version": "2.40.3",
        }
        provenance["component_sha256"] = component.component_identity(provenance)
        read = lambda commit, path: source[Path(path).name]
        publisher.verify_rootfs_source(provenance, COMMIT, read)
        publisher.verify_rootfs_source(provenance, "c" * 40, read)
        changed = copy.deepcopy(provenance)
        changed["apt_packages"]["docker-ce"] = "changed"
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            publisher.verify_rootfs_source(changed, COMMIT, read)
        current = dict(provenance, schema_version=3, dpkg_other_states={"retired": {"version": "1", "status": "config-files"}})
        current["component_sha256"] = component.component_identity(current)
        publisher.verify_rootfs_source(current, COMMIT, read)
        source["newpat-engine"] += b"\n# unexpected\n"
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            publisher.verify_rootfs_source(provenance, COMMIT, read)

    def test_rootfs_unknown_schema_cannot_fall_back_to_commit_only(self):
        for schema in (True, 3.0, 4, "2"):
            with self.subTest(schema=schema), self.assertRaisesRegex(ValueError, "schema"):
                publisher.verify_rootfs_source({"schema_version": schema, "source_commit": COMMIT},
                                               COMMIT, lambda *_: b"")

    def test_new_release_requires_and_publishes_verified_docker_zip(self):
        self.make_dual_package()
        with self.assertRaisesRegex(ValueError, "Docker Desktop package is required"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())
        self.prepare(desktop=self.desktop)
        result = publisher.checksums(self.root / "release/SHA256SUMS")
        self.assertEqual(len(result), 5)
        self.assertIn(self.package_name, result)
        self.assertNotIn("NewPat.exe", result)  # It is included in each package, not a standalone release asset.
        self.assertEqual((self.root / "release" / self.package_name).read_bytes(),
                         (self.desktop / self.package_name).read_bytes())

    def test_041_publishes_both_installers_without_internal_zip(self):
        self.make_docker_installer()
        self.prepare(desktop=self.desktop)
        result = publisher.checksums(self.root / "release/SHA256SUMS")
        self.assertEqual(len(result), 5)
        self.assertIn("NewPat-Setup.exe", result)
        self.assertIn("NewPat-DockerDesktop-Setup.exe", result)
        self.assertNotIn(self.package_name, result)
        self.assertFalse((self.root / "release" / self.package_name).exists())
        self.assertFalse((self.root / "release/docker-installer-build.json").exists())

    def test_desktop_review_accepts_profile_bound_to_source_and_installer(self):
        self.make_desktop_package()
        result = self.prepare()
        self.assertEqual(result["installation_profile"]["channel"], "desktop")
        evidence = json.loads((self.setup / "installer-build.json").read_text())
        self.assertEqual(evidence["installation_profile"], result["installation_profile"])
        assets = publisher.checksums(self.root / "release/SHA256SUMS")
        self.assertEqual(set(assets), {
            "NewPat-Setup.exe", publisher.MANIFEST,
            "newpat-wsl-rootfs-0.6.0-amd64.tar.gz",
            "newpat-scientific-runtime-0.6.0-amd64.tar.gz",
        })

    def test_desktop_rejects_preview_identity_even_when_source_matches(self):
        self.make_desktop_package()
        profile = dict(publisher.PREVIEW_INSTALLATION_PROFILE)
        raw = json.dumps(profile).encode()
        self.sources[publisher.INSTALLATION_PROFILE_SOURCE] = raw
        self.manifest["source_sha256"][publisher.INSTALLATION_PROFILE_SOURCE] = hashlib.sha256(raw).hexdigest()
        self.manifest["installation_profile"] = profile
        self.write_manifests()
        self.write_installer_evidence()
        with self.assertRaisesRegex(ValueError, "required isolated desktop namespace"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_05_requires_wsl_evidence_independently_of_desktop_delivery(self):
        for version in ("0.6.0", "0.5.0", "1.0.0"):
            with self.subTest(version=version):
                self.assertTrue(publisher.requires_wsl_installer_evidence(version))
                self.assertFalse(publisher.requires_desktop_bundle(version))
                self.assertFalse(publisher.requires_desktop_installer(version))
        self.make_desktop_package()
        (self.setup / "installer-build.json").unlink()
        with self.assertRaisesRegex(ValueError, "Missing self-contained installer build evidence"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_desktop_rejects_mixed_wsl_build_inputs_without_desktop(self):
        self.make_desktop_package()
        path = self.setup / "installer-build.json"
        original = json.loads(path.read_text())
        for field in original:
            with self.subTest(field=field):
                evidence = copy.deepcopy(original)
                evidence[field] = "different build"
                path.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(ValueError, "installer build evidence mismatch"):
                    self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_desktop_rejects_explicit_or_stray_desktop_deliverables(self):
        self.make_desktop_package()
        desktop = self.root / "desktop"
        desktop.mkdir()
        with self.assertRaisesRegex(ValueError, "Docker Desktop deliverables are not supported"):
            self.prepare(desktop=desktop)
        for folder in (self.setup, self.runtime):
            for name in ("NewPat-DockerDesktop-Setup.exe", "NewPat-DockerDesktop-0.6.0-windows-x64.zip",
                         "package-build.json", "docker-installer-build.json"):
                with self.subTest(folder=folder.name, name=name):
                    path = folder / name
                    path.write_bytes(b"unexpected delivery")
                    with self.assertRaisesRegex(ValueError, "Docker Desktop deliverables are not supported"):
                        self.prepare()
                    path.unlink()
        self.assertFalse((self.root / "release").exists())

    def test_desktop_rejects_missing_or_foreign_manifest_profile(self):
        self.make_desktop_package()
        original = copy.deepcopy(self.manifest["installation_profile"])
        for key, value in (("channel", "stable"), ("app_dir_name", "NewPat"),
                           ("data_dir_name", "NewPat"), ("distro_prefix", "NewPat-Runtime-"),
                           ("resume_key", "NewPat-ResumeSetup"), ("schema_version", True)):
            with self.subTest(field=key):
                self.manifest["installation_profile"] = dict(original, **{key: value})
                self.write_manifests()
                self.write_installer_evidence()
                with self.assertRaisesRegex(ValueError, "required isolated desktop namespace"):
                    self.prepare()
        del self.manifest["installation_profile"]
        self.write_manifests()
        with self.assertRaisesRegex(ValueError, "required isolated desktop namespace"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_desktop_rejects_profile_not_bound_to_verified_source(self):
        self.make_desktop_package()
        changed = dict(self.manifest["installation_profile"], display_name="Other channel")
        source = publisher.INSTALLATION_PROFILE_SOURCE
        self.sources[source] = json.dumps(changed).encode()
        self.manifest["source_sha256"][source] = hashlib.sha256(self.sources[source]).hexdigest()
        self.write_manifests()
        self.write_installer_evidence()
        with self.assertRaisesRegex(ValueError, "profile differs from the built commit"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_desktop_rejects_profile_omitted_from_source_allowlist(self):
        self.make_desktop_package()
        source = publisher.INSTALLATION_PROFILE_SOURCE
        del self.sources[source]
        self.sources["distribution-files.txt"] = ("\n".join(sorted(self.sources)) + "\n").encode()
        self.manifest["source_sha256"] = {
            name: hashlib.sha256(content).hexdigest() for name, content in self.sources.items()
        }
        self.write_manifests()
        self.write_installer_evidence()
        with self.assertRaisesRegex(ValueError, "profile is missing from the verified source list"):
            self.prepare()

    def test_desktop_rejects_installer_evidence_missing_or_changing_profile(self):
        self.make_desktop_package()
        path = self.setup / "installer-build.json"
        original = json.loads(path.read_text())
        for mutation in ("missing", "foreign"):
            with self.subTest(mutation=mutation):
                evidence = copy.deepcopy(original)
                if mutation == "missing":
                    del evidence["installation_profile"]
                else:
                    evidence["installation_profile"]["app_dir_name"] = "NewPat"
                path.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(ValueError, "installer build evidence mismatch"):
                    self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_desktop_publication_stops_before_api_without_committed_acceptance(self):
        with patch("sys.argv", ["publisher", "--run-id", "123", "--source-commit", COMMIT]), \
                patch.dict(os.environ, {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main",
                                        "GITHUB_EVENT_NAME": "workflow_dispatch"}), \
                patch.object(publisher.subprocess, "run"), \
                patch.object(publisher, "committed_version", return_value="0.6.0") as version, \
                patch.object(publisher, "source_bytes", side_effect=subprocess.CalledProcessError(128, "git show")), \
                patch.object(publisher, "api") as api, \
                patch.object(publisher, "command", return_value="b" * 40) as command, \
                patch.object(publisher, "create_draft") as create, \
                patch.object(publisher, "check_tag") as tag:
            with self.assertRaisesRegex(ValueError, "Missing committed desktop acceptance"):
                publisher.main()
        version.assert_called_once_with(COMMIT)
        api.assert_not_called()
        command.assert_called_once_with("git", "rev-parse", "HEAD")
        create.assert_not_called()
        tag.assert_not_called()
        publisher.require_publication_supported("0.4.1")

    def test_manifest_cannot_downgrade_committed_version_to_desktop_protocol(self):
        self.make_docker_installer()
        self.sources["pyproject.toml"] = b'[project]\nversion = "0.6.0"\n'
        self.manifest["source_sha256"]["pyproject.toml"] = hashlib.sha256(
            self.sources["pyproject.toml"]).hexdigest()
        self.write_manifests()
        self.write_installer_evidence()
        with self.assertRaisesRegex(ValueError, "Manifest version differs from the built commit"):
            self.prepare(desktop=self.desktop)
        self.assertFalse((self.root / "release").exists())

    def test_committed_version_requires_numeric_project_version(self):
        for value in ('"latest"', 'true', '4'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Committed project version is invalid"):
                publisher.committed_version(COMMIT, lambda commit, name: f'[project]\nversion = {value}\n'.encode())

    def test_041_requires_docker_installer_and_bound_evidence(self):
        self.make_dual_package("0.4.1")
        with self.assertRaisesRegex(ValueError, "Docker installer"):
            self.prepare(desktop=self.desktop)
        (self.desktop / "NewPat-DockerDesktop-Setup.exe").write_bytes(b"Docker installer fixture")
        with self.assertRaisesRegex(ValueError, "Missing Docker installer build evidence"):
            self.prepare(desktop=self.desktop)
        self.assertFalse((self.root / "release").exists())

    def test_041_rejects_mixed_docker_installer_build_inputs(self):
        self.make_docker_installer()
        path = self.desktop / "docker-installer-build.json"
        original = json.loads(path.read_text())
        for key in original:
            with self.subTest(field=key):
                evidence = copy.deepcopy(original)
                evidence[key] = {} if key == "staged_files_sha256" else "different build"
                path.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(ValueError, "Docker installer build evidence mismatch"):
                    self.prepare(desktop=self.desktop)
        self.assertFalse((self.root / "release").exists())

    def test_041_rejects_staged_extra_changed_and_missing_files(self):
        self.make_docker_installer()
        path = self.desktop / "docker-installer-build.json"
        original = json.loads(path.read_text())
        for mutation in ("missing", "changed", "extra"):
            with self.subTest(mutation=mutation):
                evidence = copy.deepcopy(original)
                staged = evidence["staged_files_sha256"]
                if mutation == "missing":
                    del staged["README.md"]
                elif mutation == "changed":
                    staged[".distribution/docker-desktop.json"] = "0" * 64
                else:
                    staged["private-results.txt"] = "0" * 64
                path.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(ValueError, "Docker installer build evidence mismatch"):
                    self.prepare(desktop=self.desktop)

    def test_041_rejects_docker_exe_corruption_and_companion_slices(self):
        self.make_docker_installer()
        installer = self.desktop / "NewPat-DockerDesktop-Setup.exe"
        original = installer.read_bytes()
        installer.write_bytes(b"wrong executable")
        with self.assertRaisesRegex(ValueError, "Docker installer build evidence mismatch"):
            self.prepare(desktop=self.desktop)
        installer.write_bytes(original)
        (self.desktop / "NewPat-DockerDesktop-Setup-1.BIN").write_bytes(b"slice")
        with self.assertRaisesRegex(ValueError, "Docker installer cannot have companion"):
            self.prepare(desktop=self.desktop)

    def test_041_checks_docker_installer_limit_before_hashing(self):
        self.make_docker_installer()
        installer = self.desktop / "NewPat-DockerDesktop-Setup.exe"
        package = self.desktop / self.package_name
        with patch.object(publisher, "MAX_ASSET_BYTES", installer.stat().st_size), \
                patch.object(publisher, "sha256", side_effect=AssertionError("Must reject size before hashing")):
            with self.assertRaisesRegex(ValueError, ">= 2 GiB Docker installer"):
                publisher.verify_desktop_installer(self.desktop, self.setup, package, {}, self.manifest,
                                                  (self.setup / publisher.MANIFEST).read_bytes(), COMMIT)

    def test_new_release_requires_self_contained_installer_build_evidence(self):
        self.make_dual_package()
        (self.setup / "installer-build.json").unlink()
        with self.assertRaisesRegex(ValueError, "Missing self-contained installer build evidence"):
            self.prepare(desktop=self.desktop)
        self.assertFalse((self.root / "release").exists())

    def test_rejects_installer_bound_to_different_embedded_assets(self):
        self.make_dual_package()
        path = self.setup / "installer-build.json"
        evidence = json.loads(path.read_text())
        evidence["embedded_assets"]["rootfs"]["sha256"] = "0" * 64
        path.write_text(json.dumps(evidence))
        with self.assertRaisesRegex(ValueError, "installer build evidence mismatch"):
            self.prepare(desktop=self.desktop)

    def test_rejects_installer_companion_data_slices(self):
        self.make_dual_package()
        (self.setup / "NewPat-Setup-1.BIN").write_bytes(b"external payload")
        with self.assertRaisesRegex(ValueError, "companion data slices"):
            self.prepare(desktop=self.desktop)

    def test_rejects_installer_evidence_from_another_build(self):
        self.make_dual_package()
        path = self.setup / "installer-build.json"
        original = json.loads(path.read_text())
        for key, value in (("sha256", "0" * 64), ("source_commit", "e" * 40),
                           ("installer_manifest_sha256", "f" * 64), ("distribution", "download-only")):
            with self.subTest(key=key):
                evidence = copy.deepcopy(original)
                evidence[key] = value
                path.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(ValueError, "installer build evidence mismatch"):
                    self.prepare(desktop=self.desktop)

    def test_installer_size_limit_is_checked_before_hashing(self):
        limit = (self.setup / "NewPat-Setup.exe").stat().st_size
        with patch.object(publisher, "MAX_ASSET_BYTES", limit), \
                self.assertRaisesRegex(ValueError, ">= 2 GiB file: NewPat-Setup.exe"):
            self.prepare()
        self.assertFalse((self.root / "release").exists())

    def test_rejects_docker_zip_corruption_against_build_evidence(self):
        self.make_dual_package()
        with (self.desktop / self.package_name).open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "build hash/source/version"):
            self.prepare(desktop=self.desktop)
        self.assertFalse((self.root / "release").exists())

    def test_rejects_docker_source_different_from_verified_commit(self):
        self.make_dual_package()
        self.package_entries["newpat-desktop/README.md"] = b"changed source"
        self.write_package()
        with self.assertRaisesRegex(ValueError, "content hash mismatch: README"):
            self.prepare(desktop=self.desktop)

    def test_rejects_extra_docker_files_even_with_matching_outer_hash(self):
        self.make_dual_package()
        self.package_entries["newpat-desktop/data/patient.txt"] = b"unapproved data"
        self.write_package()
        with self.assertRaisesRegex(ValueError, "unexpected files"):
            self.prepare(desktop=self.desktop)

    def test_rejects_docker_launcher_different_from_wsl_launcher(self):
        self.make_dual_package()
        self.package_entries["newpat-desktop/NewPat.exe"] = b"MZ different binary"
        self.write_package()
        with self.assertRaisesRegex(ValueError, "Docker launcher size|content hash mismatch: NewPat"):
            self.prepare(desktop=self.desktop)

    def test_rejects_different_scientific_archive_inside_docker_package(self):
        self.make_dual_package()
        data = self.package_entries["newpat-desktop/.distribution/runtime.tar"]
        self.package_entries["newpat-desktop/.distribution/runtime.tar"] = b"x" * len(data)
        self.write_package()
        with self.assertRaisesRegex(ValueError, "content hash mismatch: .distribution/runtime.tar"):
            self.prepare(desktop=self.desktop)

    def test_rejects_mixed_docker_package_release_metadata(self):
        self.make_dual_package()
        entry = "newpat-desktop/release.json"
        original = json.loads(self.package_entries[entry])
        for key, changed in (("source_git", {"commit": "d" * 40, "dirty": False, "available": True}),
                             ("package_version", "0.3.0a1"), ("runtime", {}), ("python", {})):
            with self.subTest(key=key):
                release = copy.deepcopy(original)
                release[key] = changed
                self.package_entries[entry] = json.dumps(release).encode()
                self.write_package()
                with self.assertRaises(ValueError):
                    self.prepare(desktop=self.desktop)

    def test_build_must_be_successful_same_source_and_not_from_a_fork(self):
        run = {"id": 123, "head_sha": COMMIT, "status": "completed", "conclusion": "success", "event": "push",
               "path": ".github/workflows/windows-installer.yml", "repository": OFFICIAL_REPO,
               "head_repository": OFFICIAL_REPO}
        publisher.validate_run(run, COMMIT, 123)
        for key, value in (("head_sha", "b" * 40), ("conclusion", "failure"), ("event", "pull_request"),
                           ("head_repository", {"full_name": publisher.REPO, "id": 1}),
                           ("head_repository", {"full_name": "someone/fork"})):
            altered = copy.deepcopy(run)
            altered[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                publisher.validate_run(altered, COMMIT, 123)

    def test_resume_requires_matching_draft_and_uploaded_digests(self):
        path = self.setup / "NewPat-Setup.exe"
        files = {path.name: path}
        release = {"draft": True, "prerelease": True, "target_commitish": COMMIT,
                   "tag_name": "v0.3.0a1", "body": "notes", "assets": []}
        publisher.verify_uploaded(release, files, COMMIT, "v0.3.0a1", "notes")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            publisher.verify_uploaded(release, files, COMMIT, "v0.3.0a1", "notes", complete=True)
        release["assets"] = [{"name": path.name, "state": "uploaded", "size": path.stat().st_size,
                              "digest": f"sha256:{publisher.sha256(path)}"}]
        publisher.verify_uploaded(release, files, COMMIT, "v0.3.0a1", "notes", complete=True)
        release["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(ValueError, "integrity"):
            publisher.verify_uploaded(release, files, COMMIT, "v0.3.0a1", "notes")
        release["draft"] = False
        with self.assertRaisesRegex(ValueError, "not a draft"):
            publisher.verify_uploaded(release, files, COMMIT, "v0.3.0a1", "notes")

    def test_create_retains_response_id_without_waiting_for_release_list(self):
        payload = self.root / "create.json"
        response = {"id": 12345, "draft": True, "target_commitish": COMMIT}
        with patch.object(publisher, "command", return_value=json.dumps(response)) as call, \
                patch.object(publisher, "find_release", side_effect=AssertionError("list may be stale")):
            result = publisher.create_draft("v0.3.0a1", "0.3.0a1", COMMIT, "line one\nline two", payload)
        self.assertEqual(result["id"], 12345)
        sent = json.loads(payload.read_text())
        self.assertEqual(sent["target_commitish"], COMMIT)
        self.assertEqual(sent["body"], "line one\nline two")
        self.assertTrue(sent["draft"])
        self.assertTrue(sent["prerelease"])
        self.assertEqual(call.call_count, 1)

    def test_numeric_version_is_still_published_as_a_prerelease(self):
        payload = self.root / "create.json"
        with patch.object(publisher, "command", return_value='{"id": 12345}'):
            publisher.create_draft("v0.4.0", "0.4.0", COMMIT, "Domain validation", payload)
        sent = json.loads(payload.read_text())
        self.assertEqual(sent["tag_name"], "v0.4.0")
        self.assertTrue(sent["draft"])
        self.assertTrue(sent["prerelease"])
        self.assertEqual(sent["make_latest"], "false")
        release = dict(sent, assets=[])
        publisher.verify_uploaded(release, {}, COMMIT, "v0.4.0", "Domain validation", complete=True)
        release["prerelease"] = False
        with self.assertRaisesRegex(ValueError, "draft pre-release"):
            publisher.verify_uploaded(release, {}, COMMIT, "v0.4.0", "Domain validation", complete=True)

    def test_stable_channel_is_explicit_and_cannot_publish_a_prerelease_version(self):
        payload = self.root / "create.json"
        with patch.object(publisher, "command", return_value='{"id": 12345}') as command:
            with self.assertRaisesRegex(ValueError, "pre-release version"):
                publisher.create_draft("v0.6.0rc1", "0.6.0rc1", COMMIT, "notes", payload,
                                       channel="stable")
            command.assert_not_called()
            publisher.create_draft("v0.6.0", "0.6.0", COMMIT, "notes", payload, channel="stable")
        sent = json.loads(payload.read_text())
        self.assertFalse(sent["prerelease"])
        self.assertEqual(sent["make_latest"], "false")
        publisher.verify_uploaded(dict(sent, assets=[]), {}, COMMIT, "v0.6.0", "notes",
                                  complete=True, channel="stable")
        with self.assertRaisesRegex(ValueError, "selected channel"):
            publisher.verify_uploaded(dict(sent, assets=[]), {}, COMMIT, "v0.6.0", "notes",
                                      complete=True, channel="testing")

    def test_gui_previews_can_never_create_or_promote_a_stable_release(self):
        for version in ("0.9.0", "0.9.1", "0.9.5"):
            with self.subTest(version=version):
                self.check_gui_publication_channel(version)
        self.assertEqual(publisher.publication_channel("0.9.2", "stable"), "stable")

    def check_gui_publication_channel(self, version):
        payload = self.root / "create-gui.json"
        with patch.object(publisher, "command", return_value='{"id": 12345}') as command, \
                patch.object(publisher, "api") as api, patch.object(publisher, "check_tag") as tag:
            with self.assertRaisesRegex(ValueError, "testing publication"):
                publisher.create_draft("v" + version, version, COMMIT, "notes", payload, channel="stable")
            with self.assertRaisesRegex(ValueError, "testing publication"):
                publisher.process_release("publish", {}, COMMIT, "v" + version, version, "notes",
                                          self.root, channel="stable", draft_id="42")
            command.assert_not_called()
            api.assert_not_called()
            tag.assert_not_called()
            publisher.create_draft("v" + version, version, COMMIT, "notes", payload, channel="testing")
        sent = json.loads(payload.read_text())
        self.assertTrue(sent["prerelease"])
        self.assertEqual(sent["make_latest"], "false")
        self.assertIn(f"NewPat {version} Testing", sent["name"])

    def test_testing_entrypoint_is_bound_to_reviewed_scripts_and_exact_payloads(self):
        for version in ("0.9.0", "0.9.1", "0.9.5"):
            with self.subTest(version=version):
                self.check_testing_entrypoint(version)

    def check_testing_entrypoint(self, version):
        manifest = {"version": version, "source_commit": COMMIT}
        helper = publisher.load_module("testing_entrypoint_fixture",
                                       publisher.PROJECT / "installer/windows/testing_package.py")
        for filename in (f"NewPat-{version}-Windows-complete.zip", f"NewPat-{version}-Windows-payload.zip"):
            (self.setup / filename).write_bytes(filename.encode())
        expected = helper.build(publisher.PROJECT / "installer/windows", self.setup, manifest)
        self.assertEqual(publisher.verify_windows_testing(self.setup, manifest), expected)
        (self.setup / f"NewPat-{version}-Windows-payload.zip").write_bytes(b"replaced payload")
        with self.assertRaisesRegex(ValueError, "payload identity"):
            publisher.verify_windows_testing(self.setup, manifest)
        (self.setup / expected["file"]).unlink()
        with self.assertRaisesRegex(ValueError, "Missing or invalid Windows testing"):
            publisher.verify_windows_testing(self.setup, manifest)

    def test_gui_testing_publication_leaves_latest_pointer_untouched(self):
        for version in ("0.9.0", "0.9.1", "0.9.5"):
            with self.subTest(version=version):
                self.check_gui_latest_pointer(version)

    def check_gui_latest_pointer(self, version):
        files, prepared = self.prepared_draft("testing")
        prepared["tag_name"] = "v" + version
        published = dict(prepared, draft=False)
        with patch.object(publisher, "api", side_effect=[prepared, published]) as api, \
                patch.object(publisher, "check_tag"), patch.object(publisher, "command") as command:
            result = publisher.process_release("publish", files, COMMIT, "v" + version, version,
                                               "reviewed notes", self.root, channel="testing", draft_id="42")
        self.assertFalse(result["draft"])
        self.assertTrue(result["prerelease"])
        self.assertEqual(json.loads((self.root / "publish-release.json").read_text()),
                         {"draft": False, "prerelease": True, "make_latest": "false"})
        self.assertTrue(all(call.args[0] != "releases/latest" for call in api.call_args_list))
        command.assert_called_once()

    def prepared_draft(self, channel="testing"):
        path = self.setup / "NewPat-Setup.exe"
        files = {path.name: path}
        release = {
            "id": 42, "draft": True, "prerelease": channel == "testing", "target_commitish": COMMIT,
            "tag_name": "v0.6.0", "body": "reviewed notes", "html_url": "https://github.com/example/draft/42",
            "assets": [{"name": path.name, "state": "uploaded", "size": path.stat().st_size,
                        "digest": f"sha256:{publisher.sha256(path)}"}],
        }
        return files, release

    def test_prepare_creates_complete_private_draft_without_publication(self):
        files, prepared = self.prepared_draft()
        empty = dict(prepared, assets=[])
        with patch.object(publisher, "find_release", return_value=None), \
                patch.object(publisher, "create_draft", return_value=empty) as create, \
                patch.object(publisher, "api", return_value=prepared), \
                patch.object(publisher, "check_tag"), patch.object(publisher, "command") as command:
            result = publisher.process_release("prepare", files, COMMIT, "v0.6.0", "0.6.0",
                                               "reviewed notes", self.root)
        self.assertTrue(result["draft"])
        create.assert_called_once()
        command.assert_called_once_with("gh", "release", "upload", "v0.6.0",
                                        str(files["NewPat-Setup.exe"]), "--repo", publisher.REPO)

    def test_prepare_resumes_complete_draft_without_reuploading(self):
        files, prepared = self.prepared_draft()
        with patch.object(publisher, "api", return_value=prepared), \
                patch.object(publisher, "check_tag"), patch.object(publisher, "command") as command, \
                patch.object(publisher, "create_draft") as create:
            result = publisher.process_release("prepare", files, COMMIT, "v0.6.0", "0.6.0",
                                               "reviewed notes", self.root, draft_id="42")
        self.assertTrue(result["draft"])
        command.assert_not_called()
        create.assert_not_called()

    def run_single_pass_publication(self, *, tamper=None, qualification_error=False, upload_error=False, decision=None,
                                    retry=False, manual_check=None, split_runtime=False):
        """Exercise main, package qualification and both phases with a fake remote."""
        linux, evidence, actual, validator, record = self.multiplatform_fixture()
        if decision is not None:
            record["decision"] = decision
        fixtures = {"newpat-windows-setup": self.setup, "newpat-runtime-assets": self.runtime,
                    "newpat-linux-setup": linux, "newpat-installer-set-evidence": evidence,
                    **{f"newpat-macos-setup-{arch}": path for arch, path in self.native_directories.items()}}
        if split_runtime:
            wsl = self.root / "wsl"
            wsl.mkdir()
            name = self.manifest["assets"]["rootfs"]["file"]
            (self.runtime / name).rename(wsl / name)
            fixtures["newpat-wsl-rootfs"] = wsl
        self.single_pass = state = {"downloads": [], "mutations": [], "reads": 0, "release": None}
        version = self.manifest["version"]
        preparation_commit = "b" * 40
        procedure_commit = preparation_commit
        run = {"id": 123, "head_sha": COMMIT, "status": "completed", "conclusion": "success",
               "event": "workflow_dispatch", "path": ".github/workflows/windows-installer.yml",
               "repository": OFFICIAL_REPO, "head_repository": OFFICIAL_REPO,
               "html_url": f"https://github.com/{publisher.REPO}/actions/runs/123"}

        def command(*args):
            if args == ("git", "rev-parse", "HEAD"):
                return procedure_commit
            if args[:3] == ("gh", "run", "download"):
                for index, value in enumerate(args):
                    if value == "--name":
                        name = args[index + 1]
                        state["downloads"].append(name)
                        destination = Path(args[-1])
                        if args.count("--name") > 1:
                            destination /= name
                        shutil.copytree(fixtures[name], destination, dirs_exist_ok=True)
                return ""
            if args[:3] == ("gh", "release", "upload"):
                state["mutations"].append("upload")
                if upload_error:
                    raise OSError("Upload interrupted")
                for value in args[4:args.index("--repo")]:
                    path = Path(value)
                    state["release"]["assets"].append({"name": path.name, "state": "uploaded",
                        "size": path.stat().st_size, "digest": "sha256:" + publisher.sha256(path)})
                return ""
            if args[:3] == ("gh", "api", f"repos/{publisher.REPO}/releases?per_page=100"):
                return "[]"
            if args[:3] == ("gh", "api", f"repos/{publisher.REPO}/releases"):
                self.assertEqual(args[3:5], ("--method", "POST"))
                state["mutations"].append("create")
                state["release"] = dict(json.loads(Path(args[-1]).read_text()), id=42, assets=[],
                    html_url=f"https://github.com/{publisher.REPO}/releases/tag/v{version}")
                return json.dumps(state["release"])
            if args[:3] == ("gh", "api", f"repos/{publisher.REPO}/releases/42"):
                self.assertEqual(args[3:5], ("--method", "PATCH"))
                state["mutations"].append("publish")
                payload = json.loads(Path(args[-1]).read_text())
                self.assertEqual(payload, {"draft": False, "prerelease": False, "make_latest": "true"})
                state["release"].update(payload)
                return json.dumps(state["release"])
            raise AssertionError(args)

        def api(path):
            if path == "actions/runs/123":
                return run
            if path == "actions/runs/123/jobs?per_page=100":
                return {"jobs": [{"name": name, "conclusion": "success"}
                                 for name in publisher.required_build_jobs(version)]}
            if path == f"git/matching-refs/tags/v{version}":
                return ([{"ref": f"refs/tags/v{version}", "object": {"type": "commit", "sha": COMMIT}}]
                        if "publish" in state["mutations"] else [])
            if path == "releases/42":
                state["reads"] += 1
                if state["reads"] == 2 and tamper:
                    tamper(state["release"])
                return copy.deepcopy(state["release"])
            if path == "releases/latest":
                return copy.deepcopy(state["release"])
            raise AssertionError(path)

        original_load, original_prepare = publisher.load_module, publisher.prepare_assets
        qualification = original_load("single_pass_qualification", Path(__file__).with_name("qualification_evidence.py"))
        def load(name, path):
            if path.name == "release_acceptance.py":
                return validator
            if path.name == "qualification_evidence.py":
                return qualification
            if path.name == "verify_installer_set.py":
                return SimpleNamespace(verify_set=verify_set,
                    requires_windows_audit=original_load(name, path).requires_windows_audit)
            return original_load(name, path)

        def source_at(revision, path):
            if path.startswith(".github/release-acceptance/"):
                acceptance = json.dumps(record).encode()
                if manual_check == "changed-acceptance" and revision != preparation_commit:
                    return acceptance + b"\n"
                return acceptance
            return b"reviewed notes" if revision == preparation_commit else b"later notes"

        with ExitStack() as stack:
            stack.enter_context(patch("sys.argv", ["publisher", "--operation", "prepare-and-publish", "--run-id", "123",
                "--source-commit", COMMIT, "--channel", "stable"]))
            stack.enter_context(patch.dict(os.environ, {**OFFICIAL_CONTEXT,
                "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=True))
            git = stack.enter_context(patch.object(publisher.subprocess, "run"))
            stack.enter_context(patch.object(publisher, "committed_version", return_value=version))
            stack.enter_context(patch.object(publisher, "source_bytes", side_effect=source_at))
            stack.enter_context(patch.object(publisher, "command", side_effect=command))
            stack.enter_context(patch.object(publisher, "current_latest", return_value=None))
            stack.enter_context(patch.object(publisher, "api", side_effect=api))
            stack.enter_context(patch.object(publisher, "extract_build_source"))
            stack.enter_context(patch.object(publisher, "load_module", side_effect=load))
            stack.enter_context(patch.object(publisher, "prepare_assets", side_effect=lambda *a, **kw:
                original_prepare(*a, **kw, read_source=lambda commit, name: self.sources[name])))
            stack.enter_context(patch.object(validator, "verify_baseline", return_value={"verified": True}))
            verify_set = Mock(return_value={key: value for key, value in actual.items() if not key.startswith("macos_")})
            verify_bundle = stack.enter_context(patch.object(qualification, "verify", wraps=qualification.verify))
            if qualification_error:
                verify_bundle.side_effect = ValueError("Qualification mismatch")
            phases = stack.enter_context(patch.object(publisher, "process_release", wraps=publisher.process_release))
            try:
                publisher.main()
                if retry or manual_check:
                    from automatic_release import publication_arguments
                    self.assertCountEqual(state["downloads"], fixtures)
                    state["downloads"].clear()
                    args = publication_arguments(record, state["release"])
                    if manual_check:
                        procedure_commit = "c" * 40
                        if manual_check == "changed-provenance":
                            asset = next(a for a in state["release"]["assets"] if a["name"] == "release-provenance.json")
                            asset["digest"] = "sha256:" + "f" * 64
                        publisher.main([*args, "--preparation-commit", preparation_commit])
                        git.assert_any_call(["git", "merge-base", "--is-ancestor", preparation_commit, "HEAD"], check=True)
                        git.assert_any_call(["git", "merge-base", "--is-ancestor", COMMIT, preparation_commit], check=True)
                    else:
                        event_file = self.root / "event.json"
                        event_file.write_text("{}")
                        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_run", "GITHUB_EVENT_PATH": str(event_file)}), \
                                patch("automatic_release.accepted_paths", return_value=[validator.acceptance_path(version)]), \
                                patch("acceptance_ci.read_record", return_value=record):
                            publisher.main(args)
            finally:
                state.update(set_verifications=verify_set.call_count, bundle_verifications=verify_bundle.call_count,
                             phases=[call.args[0] for call in phases.call_args_list])
        self.assertCountEqual(state["downloads"], fixtures)

    def test_single_pass_downloads_and_qualifies_once_then_publishes_exact_draft(self):
        self.run_single_pass_publication()
        self.assertEqual(self.single_pass["set_verifications"], 1)
        self.assertEqual(self.single_pass["bundle_verifications"], 1)
        self.assertEqual(self.single_pass["phases"], ["prepare", "publish"])
        self.assertEqual(self.single_pass["mutations"], ["create", "upload", "publish"])
        self.assertFalse(self.single_pass["release"]["draft"])

    def test_public_retry_reconstructs_the_complete_accepted_set_with_no_second_write(self):
        self.run_single_pass_publication(retry=True)
        self.assertEqual(self.single_pass["phases"], ["prepare", "publish", "verify-public"])
        self.assertEqual(self.single_pass["mutations"], ["create", "upload", "publish"])
        self.assertEqual(self.single_pass["set_verifications"], 2)
        self.assertEqual(self.single_pass["bundle_verifications"], 2)

    def test_publication_and_read_only_verification_reconstruct_split_runtime(self):
        self.run_single_pass_publication(split_runtime=True, retry=True)
        name = self.manifest["assets"]["rootfs"]["file"]
        published = {entry["name"]: entry["digest"] for entry in self.single_pass["release"]["assets"]}
        self.assertEqual(published[name], "sha256:" + self.manifest["assets"]["rootfs"]["sha256"])
        self.assertEqual(self.single_pass["mutations"], ["create", "upload", "publish"])

    def test_manual_public_verification_uses_original_preparation_from_later_main(self):
        self.run_single_pass_publication(manual_check="intact")
        self.assertEqual(self.single_pass["phases"], ["prepare", "publish", "verify-public"])
        self.assertEqual(self.single_pass["mutations"], ["create", "upload", "publish"])

    def test_manual_public_verification_rejects_changed_acceptance(self):
        with self.assertRaisesRegex(ValueError, "acceptance changed"):
            self.run_single_pass_publication(manual_check="changed-acceptance")
        self.assertEqual(self.single_pass["mutations"], ["create", "upload", "publish"])

    def test_manual_public_verification_rejects_changed_provenance(self):
        with self.assertRaisesRegex(ValueError, "integrity mismatch"):
            self.run_single_pass_publication(manual_check="changed-provenance")
        self.assertEqual(self.single_pass["mutations"], ["create", "upload", "publish"])

    def test_manual_public_verification_requires_a_trusted_preparation_on_main(self):
        args = ["--operation", "verify-public", "--run-id", "123", "--source-commit", COMMIT, "--release-id", "42"]
        env = {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch"}
        with patch.dict(os.environ, env, clear=True), patch.object(publisher, "api") as remote:
            for value, reason in (("", "original preparation SHA"), ("malformed", "Full preparation SHA")):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, reason):
                    publisher.main([*args, "--preparation-commit", value])
            foreign = "e" * 40
            with patch.object(publisher, "command", return_value="c" * 40), \
                    patch.object(publisher.subprocess, "run", side_effect=[None, subprocess.CalledProcessError(1, "git")]) as git, \
                    self.assertRaises(subprocess.CalledProcessError):
                publisher.main([*args, "--preparation-commit", foreign])
            git.assert_called_with(["git", "merge-base", "--is-ancestor", foreign, "HEAD"], check=True)
            remote.assert_not_called()

    def test_single_pass_does_not_prepare_or_publish_failed_qualification(self):
        with self.assertRaisesRegex(ValueError, "Qualification mismatch"):
            self.run_single_pass_publication(qualification_error=True)
        self.assertEqual(self.single_pass["phases"], [])
        self.assertEqual(self.single_pass["mutations"], [])

    def test_single_pass_does_not_download_without_approved_acceptance(self):
        with self.assertRaisesRegex(ValueError, "pending, rejected"):
            self.run_single_pass_publication(decision="pending")
        self.assertEqual(self.single_pass["downloads"], [])
        self.assertEqual(self.single_pass["mutations"], [])

    def test_single_pass_does_not_publish_after_interrupted_preparation(self):
        with self.assertRaisesRegex(OSError, "Upload interrupted"):
            self.run_single_pass_publication(upload_error=True)
        self.assertEqual(self.single_pass["phases"], ["prepare"])
        self.assertEqual(self.single_pass["mutations"], ["create", "upload"])

    def test_single_pass_cannot_reuse_a_different_preparation_commit(self):
        with patch("sys.argv", ["publisher", "--operation", "prepare-and-publish", "--run-id", "123",
                "--source-commit", COMMIT, "--preparation-commit", "c" * 40]), \
                patch.dict(os.environ, {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main",
                                       "GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=True), \
                patch.object(publisher, "command", return_value="b" * 40) as command, \
                patch.object(publisher, "api") as api:
            with self.assertRaisesRegex(ValueError, "leave preparation_commit empty"):
                publisher.main()
        command.assert_called_once_with("git", "rev-parse", "HEAD")
        api.assert_not_called()

    def test_single_pass_rechecks_uploaded_digest_before_publication(self):
        with self.assertRaisesRegex(ValueError, "integrity mismatch"):
            self.run_single_pass_publication(tamper=lambda release:
                release["assets"][0].update(digest="sha256:" + "0" * 64))
        self.assertEqual(self.single_pass["phases"], ["prepare", "publish"])
        self.assertEqual(self.single_pass["mutations"], ["create", "upload"])

    def test_single_pass_rejects_replaced_draft_identity_before_publication(self):
        with self.assertRaisesRegex(ValueError, "Unexpected draft release ID"):
            self.run_single_pass_publication(tamper=lambda release: release.update(id=99))
        self.assertEqual(self.single_pass["mutations"], ["create", "upload"])

    def test_publish_requires_explicit_draft_and_preparation_identity_before_network(self):
        for additional in ([], ["--draft-release-id", "42"], ["--preparation-commit", "b" * 40]):
            with self.subTest(additional=additional), \
                    patch("sys.argv", ["publisher", "--operation", "publish", "--run-id", "123",
                                       "--source-commit", COMMIT, *additional]), \
                    patch.object(publisher, "command") as command, patch.object(publisher, "api") as api:
                with self.assertRaisesRegex(ValueError, "draft ID and preparation commit"):
                    publisher.main()
                command.assert_not_called()
                api.assert_not_called()

    def test_publish_blocks_revoked_or_changed_acceptance_before_network(self):
        parts = self.joint_fixture()
        original = parts[-1]
        changed = copy.deepcopy(original)
        changed["tests"]["windows_clean_wsl"]["tester"] = "Different operator"
        for current in (changed, dict(original, decision="pending")):
            with self.subTest(decision=current["decision"]), \
                    patch("sys.argv", ["publisher", "--operation", "publish", "--run-id", "123",
                                       "--source-commit", COMMIT, "--draft-release-id", "42",
                                       "--preparation-commit", "c" * 40]), \
                    patch.dict(os.environ, {**OFFICIAL_CONTEXT, "GITHUB_REF": "refs/heads/main",
                                            "GITHUB_EVENT_NAME": "workflow_dispatch"}), \
                    patch.object(publisher.subprocess, "run"), \
                    patch.object(publisher, "committed_version", return_value="0.6.0"), \
                    patch.object(publisher, "source_bytes", side_effect=lambda commit, path:
                                 json.dumps(original if commit == "c" * 40 else current).encode()), \
                    patch.object(publisher, "command", return_value="b" * 40) as command, \
                    patch.object(publisher, "api") as api:
                with self.assertRaisesRegex(ValueError, "changed since preparation|pending or rejected"):
                    publisher.main()
                command.assert_called_once_with("git", "rev-parse", "HEAD")
                api.assert_not_called()

    def test_publish_rejects_any_changed_or_incomplete_draft_without_repair(self):
        files, prepared = self.prepared_draft()
        changes = {
            "digest": lambda value: value["assets"][0].update(digest="sha256:" + "0" * 64),
            "missing_asset": lambda value: value.update(assets=[]),
            "source": lambda value: value.update(target_commitish="d" * 40),
            "tag": lambda value: value.update(tag_name="v0.6.1"),
            "notes": lambda value: value.update(body="unreviewed notes"),
            "notes_whitespace": lambda value: value.update(body="reviewed notes\n"),
            "channel": lambda value: value.update(prerelease=False),
            "published": lambda value: value.update(draft=False),
            "identity": lambda value: value.update(id=99),
        }
        for name, change in changes.items():
            altered = copy.deepcopy(prepared)
            change(altered)
            with self.subTest(change=name), patch.object(publisher, "api", return_value=altered), \
                    patch.object(publisher, "check_tag"), patch.object(publisher, "command") as command, \
                    patch.object(publisher, "create_draft") as create:
                with self.assertRaises(ValueError):
                    publisher.process_release("publish", files, COMMIT, "v0.6.0", "0.6.0",
                                              "reviewed notes", self.root, draft_id="42")
                command.assert_not_called()
                create.assert_not_called()

    def test_publish_promotes_only_verified_stable_draft_to_latest(self):
        for version, channel in (("0.6.0", "testing"), ("0.6.0", "stable"), ("1.0.0", "testing"),
                                 ("1.0.0", "stable"), ("1.0.1", "stable")):
            files, prepared = self.prepared_draft(channel)
            prepared["tag_name"] = "v" + version
            published = dict(prepared, draft=False)
            responses = [prepared, published] + ([published] if channel == "stable" else [])
            with self.subTest(version=version, channel=channel), patch.object(publisher, "current_latest", return_value=None), \
                    patch.object(publisher, "api", side_effect=responses) as api, \
                    patch.object(publisher, "check_tag") as tag, \
                    patch.object(publisher, "command") as command, patch.object(publisher, "create_draft") as create:
                result = publisher.process_release("publish", files, COMMIT, "v" + version, version,
                                                   "reviewed notes", self.root, channel=channel, draft_id="42")
            self.assertFalse(result["draft"])
            command.assert_called_once_with("gh", "api", f"repos/{publisher.REPO}/releases/42",
                                            "--method", "PATCH", "--input", str(self.root / "publish-release.json"))
            payload = json.loads((self.root / "publish-release.json").read_text())
            self.assertEqual(payload, {"draft": False, "prerelease": channel == "testing",
                                       "make_latest": "true" if channel == "stable" else "false"})
            self.assertEqual(api.call_args.args[0], "releases/latest" if channel == "stable" else "releases/42")
            tag.assert_called_with("v" + version, COMMIT, required=True)
            create.assert_not_called()

    def test_latest_lookup_distinguishes_first_release_from_api_failure(self):
        for status in (404, 403, 500):
            error = publisher.HTTPError("https://api.github.com/", status, "fixture", {}, None)
            with self.subTest(status=status), patch("scientific_reuse.fetch_json", side_effect=error):
                if status == 404:
                    self.assertIsNone(publisher.current_latest())
                else:
                    with self.assertRaises(publisher.HTTPError):
                        publisher.current_latest()

    def test_stable_publication_keeps_highest_numeric_latest(self):
        files, draft = self.prepared_draft("stable")
        for candidate, previous, promote in (("0.9.19", "0.9.100", False), ("0.9.100", "0.9.19", True)):
            with self.subTest(candidate=candidate):
                tag = "v" + candidate
                prepared = dict(draft, tag_name=tag)
                published = dict(prepared, draft=False)
                old = {"tag_name": "v" + previous, "id": 99}
                expected = published if promote else old
                with patch.object(publisher, "current_latest", return_value=old), \
                        patch.object(publisher, "api", side_effect=[prepared, published, expected]), \
                        patch.object(publisher, "check_tag"), patch.object(publisher, "command"):
                    publisher.process_release("publish", files, COMMIT, tag, candidate, "reviewed notes",
                                              self.root, channel="stable", draft_id="42")
                payload = json.loads((self.root / "publish-release.json").read_text())
                self.assertEqual(payload["make_latest"], "true" if promote else "false")

    def test_publish_checks_result_assets_and_latest_pointer(self):
        files, prepared = self.prepared_draft("stable")
        published = dict(prepared, draft=False)
        tampered = copy.deepcopy(published)
        tampered["assets"][0]["digest"] = "sha256:" + "0" * 64
        for responses, error in (([prepared, tampered], "integrity"),
                                 ([prepared, published, {"id": 99}], "Latest")):
            with self.subTest(error=error), patch.object(publisher, "current_latest", return_value=None), \
                    patch.object(publisher, "api", side_effect=responses), \
                    patch.object(publisher, "check_tag"), patch.object(publisher, "command"):
                with self.assertRaisesRegex(ValueError, error):
                    publisher.process_release("publish", files, COMMIT, "v0.6.0", "0.6.0",
                                              "reviewed notes", self.root, channel="stable", draft_id="42")


class ResearchSourceGuards(unittest.TestCase):
    def test_observed_pr_commit_is_fetched_only_if_missing_and_reverified(self):
        record = {"schema_version": 2, "observed_baseline": {"source_commit": "c" * 40}}
        validator = SimpleNamespace(verify_baseline=lambda value, reader: {"verified": value == record})
        for present in (True, False):
            with self.subTest(present=present), patch.object(publisher.subprocess, "run") as run:
                run.return_value.returncode = 0 if present else 1
                self.assertEqual(publisher.verify_research_baseline(record, validator), {"verified": True})
                self.assertEqual(run.call_count, 1 if present else 2)
                if not present:
                    self.assertEqual(run.call_args.args[0], ["git", "fetch", "--no-tags", "origin", "c" * 40])
                    self.assertTrue(run.call_args.kwargs["check"])

    def test_missing_or_different_baseline_never_succeeds(self):
        record = {"schema_version": 2, "observed_baseline": {"source_commit": "c" * 40}}
        validator = SimpleNamespace(verify_baseline=lambda *_: (_ for _ in ()).throw(ValueError("different bytes")))
        with patch.object(publisher.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
                self.assertRaisesRegex(ValueError, "different bytes"):
            publisher.verify_research_baseline(record, validator)

    def test_schema_three_fetches_and_verifies_baseline_instead_of_skipping_it(self):
        record = {"schema_version": 3, "observed_baseline": {"source_commit": "c" * 40}}
        calls = []
        validator = SimpleNamespace(verify_baseline=lambda value, reader: calls.append((value, reader)))
        with patch.object(publisher.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            publisher.verify_research_baseline(record, validator)
        self.assertEqual(calls, [(record, publisher.source_bytes)])
        with patch.object(publisher.subprocess, "run", side_effect=[SimpleNamespace(returncode=1),
                subprocess.CalledProcessError(1, ["git", "fetch"])]), self.assertRaises(subprocess.CalledProcessError):
            publisher.verify_research_baseline(record, validator)

    def test_baseline_fetch_rejects_non_sha_input(self):
        with patch.object(publisher.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "baseline source"):
            publisher.verify_research_baseline(
                {"schema_version": 2, "observed_baseline": {"source_commit": "--upload-pack=unexpected"}}, None)
        run.assert_not_called()

    def test_notes_are_pinned_to_preparation_for_research_and_built_source_for_full_acceptance(self):
        for schema, expected in ((1, COMMIT), (2, "b" * 40), (3, "b" * 40)):
            with self.subTest(schema=schema), patch.object(publisher, "source_bytes",
                    return_value=b"# Release\n\n[Guide](USER_GUIDE.md)\n") as read:
                notes = publisher.release_notes(COMMIT, "b" * 40, "0.6.0", {"schema_version": schema})
            read.assert_called_once_with(expected, "docs/RELEASE_0.6.0.md")
            self.assertIn(f"/blob/{expected}/docs/USER_GUIDE.md", notes)


if __name__ == "__main__":
    unittest.main()
