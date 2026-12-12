import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("security_inventory", Path(__file__).with_name("security_inventory.py"))
security = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(security)


def docker_tar():
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w") as archive:
        data = b'[{"Config":"config.json","RepoTags":[],"Layers":[]}]'
        member = tarfile.TarInfo("manifest.json")
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    return content.getvalue()


class AssociationSummaryTests(unittest.TestCase):
    artifact = {"type": "binary", "name": "tool", "version": "1.2", "purl": "pkg:generic/tool@1.2"}
    advisory = {"namespace": "vendor", "id": "test-1",
                "fix": {"state": "fixed", "versions": ["1.3", "2.0"]}}

    def test_group_only_matching_identities_and_keep_all_report_bytes(self):
        match = {"artifact": self.artifact, "vulnerability": self.advisory}
        matches = [match, {"artifact": dict(self.artifact, locations=[{"path": "/second"}]),
                           "vulnerability": dict(self.advisory, fix={"state": "fixed", "versions": ["2.0", "1.3"]})}]
        for field in ("name", "version", "type", "purl"):
            matches.append(dict(match, artifact=dict(self.artifact, **{field: "different"})))
        for field in ("namespace", "id"):
            matches.append(dict(match, vulnerability=dict(self.advisory, **{field: "different"})))
        matches.extend([dict(match, artifact=dict(self.artifact, purl=purl)) for purl in ("", None)])
        report = json.dumps({"matches": matches, "descriptor": {"db": {"status": {"valid": True}}}}).encode()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sbom = root / "example.syft.json"
            sbom.write_bytes(b"{}")
            summary = {"archives": {}}
            scan = security.ReleaseScan(root, summary, "syft", "grype")
            with patch.object(security, "run_to_file", side_effect=lambda command, path: path.write_bytes(report)):
                for name in ("first", "second"):
                    scan.check(name, sbom, 10, [name])
                    record = summary["archives"][name]
                    self.assertEqual((root / (name + ".grype.json")).read_bytes(), report)
                    self.assertEqual(record["vulnerability_report_sha256"], hashlib.sha256(report).hexdigest())
                    self.assertEqual(record["candidate_associations"], 10)
                    self.assertEqual(record["association_summary"], {
                        "groups": 8, "additional_occurrences": 2, "ungrouped_occurrences": 0,
                        "groups_without_purl": 1, "groups_with_fix_version": 8,
                        "groups_without_reported_fix": 0, "groups_unknown_fix": 0,
                    })

    def test_incomplete_identity_is_not_an_empty_report(self):
        malformed = [None, {}, {"artifact": [], "vulnerability": self.advisory},
                     {"artifact": self.artifact, "vulnerability": dict(self.advisory, namespace=" ")}]
        for field in ("name", "version", "type", "purl"):
            malformed.append({"artifact": dict(self.artifact, **{field: []}), "vulnerability": self.advisory})
        result = security.association_summary(malformed)
        self.assertEqual(result["ungrouped_occurrences"], len(malformed))
        self.assertEqual((result["groups"], result["additional_occurrences"]), (0, 0))
        self.assertEqual(security.association_summary([])["ungrouped_occurrences"], 0)

    def test_unknown_fix_and_conflicting_duplicates_are_distinct_from_explicit_negatives(self):
        fixes = [{"state": "not-fixed", "versions": []}, {"state": "wont-fix", "versions": []},
                 None, {}, {"state": "", "versions": []}, {"state": "fixed", "versions": []},
                 {"state": "fixed", "versions": [" "]}, {"state": "fixed", "versions": "1.4"},
                 {"state": "not-fixed", "versions": ["1.5"]}]
        matches = [{"artifact": self.artifact, "vulnerability": dict(self.advisory, id=str(i), fix=fix)}
                   for i, fix in enumerate(fixes)]
        valid = {"artifact": self.artifact, "vulnerability": self.advisory}
        conflicting = dict(valid, vulnerability=dict(self.advisory, fix={"state": "fixed", "versions": ["1.4"]}))
        for duplicate in ([valid, conflicting, valid], [conflicting, valid, valid]):
            result = security.association_summary(matches + duplicate)
            self.assertEqual(result["groups"], 10)
            self.assertEqual(result["groups_with_fix_version"], 0)
            self.assertEqual(result["groups_without_reported_fix"], 2)
            self.assertEqual(result["groups_unknown_fix"], 8)


class ScientificRComparisonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pins = self.root / "pins.tsv"
        self.pins.write_bytes(b"Package\tVersion\nlib\t2.1\n")
        self.amd = {"runtime_image": "sha256:" + "a" * 64,
                    "source_sha256": {security.R_PINS: hashlib.sha256(self.pins.read_bytes()).hexdigest()}}
        self.arm = {"runtime_image": "sha256:" + "b" * 64}
        self.archives = {}
        self.write_image("amd64", [self.package("lib", "2.1")])
        self.write_image("arm64", [self.package("lib", "2.1")])

    @staticmethod
    def package(name, version, built="4.4.2"):
        return {"type": "R-package", "name": name, "version": version,
                "metadata": {"built": f"R {built}; platform; timestamp; unix"} if built else {}}

    def write_image(self, arch, packages):
        name, record = ("scientific", self.amd) if arch == "amd64" else ("scientific_arm64", self.arm)
        contents = json.dumps({
            "source": {"metadata": {"architecture": arch, "os": "linux", "imageID": record["runtime_image"]}},
            "artifacts": [self.package("base", "4.4.2"), {"type": "deb", "name": "other"}, *packages],
        }).encode()
        (self.root / (name + ".syft.json")).write_bytes(contents)
        self.archives[name] = {"sbom_sha256": hashlib.sha256(contents).hexdigest()}

    def compare(self):
        return security.compare_r_inventories(self.root, self.archives, self.amd, self.arm, pins=self.pins)

    def test_build_r_is_independent_of_package_versions_and_pins(self):
        self.write_image("amd64", [self.package("example", "1", None), self.package("lib", "2.1", "4.4.0")])
        result = self.compare()
        self.assertEqual(result["inventories"]["amd64"], {"built_packages": 2, "without_build_metadata": ["example"]})
        self.assertEqual(result["package_differences"], {})
        self.assertEqual(result["build_r_differences"], {"lib": {"amd64": "4.4.0", "arm64": "4.4.2"}})
        self.assertEqual(result["direct_pins"]["differences"], {})
        self.assertEqual(result["direct_pins"]["count"], 1)

    def test_missing_and_unexpected_versions_including_shared_drift(self):
        self.write_image("amd64", [self.package("lib", "2.2"), self.package("extra", "3")])
        self.write_image("arm64", [self.package("lib", "2.2")])
        result = self.compare()
        self.assertEqual(result["package_differences"], {"extra": {"amd64": "3", "arm64": None}})
        self.assertEqual(result["direct_pins"]["differences"],
                         {"lib": {"expected": "2.1", "amd64": "2.2", "arm64": "2.2"}})
        self.write_image("arm64", [self.package("lib", "2.1", None)])
        self.assertIsNone(self.compare()["direct_pins"]["differences"]["lib"]["arm64"])

    def test_mismatched_pin_digest_or_duplicate_names_do_not_override_release(self):
        self.pins.write_bytes(b"Package\tVersion\nlib\t2.2\nlib\t2.1\n")
        self.assertEqual(self.compare()["direct_pins"]["status"], "unavailable")
        self.amd["source_sha256"][security.R_PINS] = hashlib.sha256(self.pins.read_bytes()).hexdigest()
        result = self.compare()
        self.assertEqual(result["direct_pins"]["status"], "unavailable")
        self.assertEqual(result["status"], "compared")

    def test_wrong_image_changed_sbom_and_ambiguous_records_cannot_report_agreement(self):
        self.archives["scientific_arm64"]["sbom_sha256"] = "0" * 64
        self.assertEqual(self.compare()["status"], "unavailable")
        for records in ([self.package("lib", "1"), self.package("lib", "2")],
                        [self.package("lib", "1", "unknown")]):
            self.write_image("arm64", records)
            self.assertEqual(self.compare()["status"], "unavailable")
        self.write_image("arm64", [self.package("lib", "2.1")])
        self.arm["runtime_image"] = self.amd["runtime_image"]
        self.assertEqual(self.compare()["status"], "unavailable")


class ScientificScanInputTests(unittest.TestCase):
    def test_incomplete_scan_fails_the_monitoring_job_and_retains_diagnostics(self):
        workflow = (Path(__file__).resolve().parents[1] / "workflows/security-monitoring.yml").read_text()
        steps = workflow.split("      - name: ")
        scan = next(step for step in steps if "id: scan" in step)
        upload = next(step for step in steps if "uses: actions/upload-artifact@" in step)
        summary = next(step for step in steps if "GITHUB_STEP_SUMMARY" in step)
        self.assertNotIn("continue-on-error:", scan)
        self.assertIn("run: python .github/scripts/security_inventory.py", scan)
        self.assertIn("if: always()", upload)
        self.assertIn("build/security-report/*.json", upload)
        self.assertIn("if: always()", summary)
        self.assertIn("steps.scan.outcome", summary)
        self.assertIn('--tag "$SCAN_TAG" --include-desktop', scan)
        self.assertIn("inputs.tag || 'latest'", scan)
        self.assertNotIn("inputs.tag", scan.split("run: ", 1)[1])

    def test_missing_scanner_data_is_never_an_empty_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            summary = {"release": {"tag": "v1.0.0"}, "archives": {}}
            scan = security.ReleaseScan(output, summary, "syft", "grype")
            valid = {"artifacts": [{"name": "a"}]}
            for syft, grype in (({}, {}), ({"artifacts": []}, {}), (valid, {}), (valid, {"matches": []}),
                                (valid, {"matches": [], "descriptor": {"db": {"status": {"valid": False}}}})):
                def invalid(command, path):
                    path.write_text(json.dumps(syft if command[0] == "syft" else grype))
                with patch.object(security, "run_to_file", side_effect=invalid), self.assertRaises(ValueError):
                    scan.scan("scientific_arm64", "docker-archive:unused", ["macos_arm64"])
            self.assertEqual(summary["archives"], {})

    def test_declared_bom_binds_parent_package_and_separates_scanner_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            source = {"file": "mac-arm.pkg", "sha256": "a" * 64}
            summary = {"release": {"tag": "v1.0.0", "files": {"macos_arm64": source}}, "archives": {}}
            scan = security.ReleaseScan(output, summary, "syft", "grype")
            result = json.dumps({"matches": [], "descriptor": {"db": {"status": {"valid": True}}}})
            with patch.object(security, "run_to_file", side_effect=lambda command, path: path.write_text(result)):
                scan.declared("macos_arm64", [{"name": "Lima", "type": "library", "version": "2.2.1"}])
            record = summary["archives"]["macos_arm64_declared"]
            bom = output / record["sbom"]
            component = json.loads(bom.read_bytes())["metadata"]["component"]
            self.assertEqual(component["hashes"][0]["content"], source["sha256"])
            self.assertEqual(record["sbom_sha256"], hashlib.sha256(bom.read_bytes()).hexdigest())
            self.assertEqual((record["components"], record["candidate_associations"]), (1, 0))

    def test_unavailable_release_inputs_leave_a_failed_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "report"
            with patch.object(security.release, "release_inputs", side_effect=OSError("inputs unavailable")), \
                    patch("sys.argv", ["security_inventory.py", "--output-dir", str(output)]), \
                    self.assertRaisesRegex(OSError, "inputs unavailable"):
                security.main()
            summary = json.loads((output / "security-summary.json").read_text())
            self.assertEqual(summary["status"], "failed")
            self.assertEqual(summary["error"]["message"], "inputs unavailable")
            self.assertEqual(summary["archives"], {})

    def test_real_gzip_is_unwrapped_as_plain_tar_without_extracting_members(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "published.tar.gz"
            raw = docker_tar()
            compressed = gzip.compress(raw)
            source.write_bytes(compressed)
            with security.scientific_scan_tar(source, root) as target:
                self.assertEqual(target.read_bytes(), raw)
                with tarfile.open(target, "r:") as archive:
                    self.assertEqual(archive.getnames(), ["manifest.json"])
                self.assertFalse((target.parent / "manifest.json").exists())
            self.assertFalse(target.exists())
            self.assertEqual(source.read_bytes(), compressed)
            self.assertEqual(list(root.iterdir()), [source])

    def test_wsl_layout_binds_compressed_asset_and_uncompressed_tar_then_cleans_up(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "wsl.tar.gz"
            original = docker_tar()
            source.write_bytes(gzip.compress(original))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            with security.wsl_scan_layout(source, root, digest) as layout:
                blobs = layout / "blobs/sha256"
                def read(item):
                    data = (blobs / item["digest"].removeprefix("sha256:")).read_bytes()
                    self.assertEqual(len(data), item["size"])
                    self.assertEqual("sha256:" + hashlib.sha256(data).hexdigest(), item["digest"])
                    return data
                entry, = json.loads((layout / "index.json").read_bytes())["manifests"]
                manifest = json.loads(read(entry))
                layer, = manifest["layers"]
                self.assertEqual(read(layer), source.read_bytes())
                config = json.loads(read(manifest["config"]))
                self.assertEqual(config["rootfs"]["diff_ids"], ["sha256:" + hashlib.sha256(original).hexdigest()])
            self.assertFalse(layout.exists())
            for expected, limit in ((digest, 10), ("a" * 64, len(original))):
                with self.assertRaises(ValueError), security.wsl_scan_layout(source, root, expected, maximum=limit):
                    self.fail("Invalid WSL input reached scanner")
            self.assertEqual(list(root.iterdir()), [source])

    def test_corrupt_truncated_empty_or_oversized_gzip_is_rejected_and_removed(self):
        compressed = gzip.compress(docker_tar())
        corrupt = compressed[:-8] + bytes([compressed[-8] ^ 1]) + compressed[-7:]
        for data, maximum in ((corrupt, 20000), (compressed[:-4], 20000),
                              (gzip.compress(b""), 20000), (compressed, 10)):
            with self.subTest(data=data[:8], maximum=maximum), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / "published.tar.gz"
                source.write_bytes(data)
                with self.assertRaises((OSError, EOFError, ValueError)):
                    with security.scientific_scan_tar(source, root, maximum=maximum):
                        self.fail("Invalid scan input must never reach the scanner")
                self.assertEqual(list(root.iterdir()), [source])
                self.assertEqual(source.read_bytes(), data)

    def test_disk_reserve_and_scanner_failure_remove_temporary_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "published.tar.gz"
            source.write_bytes(gzip.compress(docker_tar()))
            with patch.object(security.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
                with self.assertRaisesRegex(ValueError, "free space"):
                    with security.scientific_scan_tar(source, root):
                        self.fail("The scanner cannot run without temporary space")
            with self.assertRaisesRegex(RuntimeError, "scanner failed"):
                with security.scientific_scan_tar(source, root) as target:
                    self.assertTrue(target.is_file())
                    raise RuntimeError("scanner failed")
            self.assertFalse(target.exists())
            self.assertEqual(list(root.iterdir()), [source])

    def test_report_passes_plain_tar_to_syft_and_preserves_published_identity(self):
        for outcome in ("clean", "findings", "database-unavailable"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as temporary:
                complete = outcome != "database-unavailable"
                output = Path(temporary) / "report"
                raw = docker_tar()
                compressed = gzip.compress(raw)
                expected_hash = hashlib.sha256(compressed).hexdigest()
                scanned = []

                def fetch_inputs(tag, kinds, destination):
                    destination.mkdir()
                    scientific = destination / "scientific.tar.gz"
                    scientific.write_bytes(compressed)
                    rootfs = destination / "rootfs.tar.gz"
                    rootfs.write_bytes(gzip.compress(b"rootfs fixture"))
                    (destination / "release-inputs.json").write_text(json.dumps({
                        "tag": "v0.7.2", "files": {"scientific_image": {"sha256": expected_hash},
                                                   "rootfs": {"sha256": hashlib.sha256(rootfs.read_bytes()).hexdigest()}},
                    }))
                    return {"rootfs": rootfs, "scientific_image": scientific}

                def scanner(command, destination):
                    if command[0] == "syft" and command[1].startswith("docker-archive:"):
                        target = Path(command[1].removeprefix("docker-archive:"))
                        scanned.append(target)
                        self.assertEqual(target.read_bytes(), raw)
                    if not complete and destination.name == "wsl.grype.json":
                        raise subprocess.CalledProcessError(1, command)
                    matches = [{"id": "test-association"}] if outcome == "findings" else []
                    destination.write_text(json.dumps({"artifacts": [{"name": "sample"}],
                                                       "matches": matches, "descriptor": {"db": {"status": {"valid": True}}}}))

                with patch.object(security.release, "release_inputs", side_effect=fetch_inputs), \
                        patch.object(security, "install_tool", side_effect=lambda name, _: Path(name)), \
                        patch.object(security, "run_to_file", side_effect=scanner), \
                        patch.object(security.subprocess, "run") as docker, \
                        patch("sys.argv", ["security_inventory.py", "--output-dir", str(output)]):
                    if not complete:
                        with self.assertRaises(subprocess.CalledProcessError):
                            security.main()
                    else:
                        security.main()
                summary = json.loads((output / "security-summary.json").read_text())
                self.assertEqual(summary["status"], "completed" if complete else "failed")
                self.assertEqual(summary["release"]["files"]["scientific_image"]["sha256"], expected_hash)
                expected_archives = {"scientific", "wsl"} if complete else {"scientific"}
                self.assertEqual(set(summary["archives"]), expected_archives)
                self.assertTrue((output / "scientific.grype.json").is_file())
                for archive in summary["archives"].values():
                    self.assertEqual(archive["candidate_associations"], 1 if outcome == "findings" else 0)
                    self.assertEqual(archive["association_summary"]["ungrouped_occurrences"],
                                     1 if outcome == "findings" else 0)
                self.assertEqual((output / "inputs/scientific.tar.gz").read_bytes(), compressed)
                self.assertEqual(len(scanned), 1)
                self.assertFalse(scanned[0].exists())
                self.assertEqual(list(output.glob("scan-input-*")), [])
                self.assertEqual(list(output.glob("scan-wsl-*")), [])
                docker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
