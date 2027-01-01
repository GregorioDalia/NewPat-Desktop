import copy
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("component_inventory", Path(__file__).with_name("component_inventory.py"))
inventory = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inventory)


class ComponentInventoryTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[2] / "docker/scientific-runtime/Dockerfile"
        pins = dict(re.findall(r"^ARG LIBDEFLATE_(\w+)=(\S+)$", source.read_text(), re.M))
        self.codec = {"version": pins["VERSION"], "source_sha256": pins["SHA256"], "linkage": "static"}

    def test_scientific_image_must_match_the_reviewed_static_decoder(self):
        for change in ({"version": "0.0"}, {"source_sha256": "0" * 64}, {"linkage": "shared"},
                       {"version": 127}, {"source_sha256": "short"}):
            with self.subTest(change=change), patch.object(inventory, "run",
                    return_value=json.dumps({**self.codec, **change})), self.assertRaisesRegex(ValueError, "libdeflate"):
                inventory.image_codec("science")

    def test_current_inventory_generation_preserves_dpkg_states_and_rejects_mismatch(self):
        packages = "python3\t3.11\tinstalled\nlibx:amd64\t2\tinstalled\nlibx:i386\t1\tconfig-files\n"
        marker = {"schema_version": 3, "apt_packages": {"python3": "3.11", "libx:amd64": "2"},
                  "dpkg_other_states": {"libx:i386": {"status": "config-files", "version": "1"}}}
        ids = {"science": "sha256:" + "b" * 64, "wsl": "sha256:" + "c" * 64}
        manifest = {"source_commit": "a" * 40, "runtime_image": ids["science"], "rootfs_provenance": marker}
        def image_command(image, command, *args):
            self.assertIn(image, ids.values())
            if command == "cat" and args == ("/etc/newpat-runtime.json",):
                return json.dumps(marker)
            if command == "cat" and args == ("/opt/newpat-libdeflate/source.json",):
                self.assertEqual(image, ids["science"])
                return json.dumps(self.codec)
            if command in {"cat", "dpkg-query"}:
                return packages
            if command == "Rscript":
                return "Package\tVersion\tLicense\nbase\t4.4.2\tPart of R\n"
            if command == "samtools":
                return "samtools 1.25\nFeatures: libdeflate=yes"
            raise AssertionError(command)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inventory.json"
            args = ["inventory", "--scientific-image", "science", "--rootfs-image", "wsl",
                    "--source-commit", manifest["source_commit"], "--output", str(path)]
            with patch.object(sys, "argv", args), patch.object(inventory, "run", side_effect=image_command), \
                    patch.object(inventory, "image_id", side_effect=ids.__getitem__):
                inventory.main()
            value = json.loads(path.read_text())
            self.assertEqual(value["schema_version"], 3)
            self.assertEqual(value["scientific"]["libdeflate"], self.codec)
            self.assertEqual(value["scientific"]["apt_packages_tsv"], packages)
            self.assertEqual(inventory.verify(path, manifest)["file"], path.name)
            for component, tsv in (("scientific", "python3\t3.11"), ("scientific", packages + packages),
                                   ("scientific", packages.replace("config-files", "unknown")),
                                   ("wsl", packages.replace("config-files", "installed"))):
                broken = copy.deepcopy(value)
                broken[component]["apt_packages_tsv"] = tsv
                path.write_text(json.dumps(broken))
                with self.subTest(component=component, tsv=tsv), self.assertRaises(ValueError):
                    inventory.verify(path, manifest)
            for change in ({"samtools_version": "libdeflate=no"}, {"libdeflate": {}}, {"libdeflate": None}):
                broken = copy.deepcopy(value)
                broken["scientific"].update(change)
                path.write_text(json.dumps(broken))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    inventory.verify(path, manifest)
            del value["scientific"]["libdeflate"]
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                inventory.verify(path, manifest)
            value["schema_version"] = 2
            path.write_text(json.dumps(value))
            self.assertEqual(inventory.verify(path, manifest)["file"], path.name)
            value["schema_version"] = 1
            value["scientific"]["apt_packages_tsv"] = value["wsl"]["apt_packages_tsv"] = "python3\t3.11"
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError, "component provenance"):
                inventory.verify(path, manifest)
        with patch.object(inventory, "run", side_effect=[packages, packages.replace("config-files", "installed")]):
            with self.assertRaisesRegex(ValueError, "image dpkg database"):
                inventory.image_packages("science")

    @unittest.skipUnless(shutil.which("dpkg-query"), "requires dpkg-query")
    def test_both_dockerfiles_record_actual_mixed_database_states(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            records = [("libsample", "amd64", "install ok installed", "2"),
                       ("libsample", "i386", "deinstall ok config-files", "1"),
                       ("waiting", "amd64", "install ok unpacked", "1.5")]
            status = "\n".join(f"Package: {name}\nStatus: {state}\nArchitecture: {arch}\nMulti-Arch: same\n"
                               f"Version: {version}\nMaintainer: Test <a@example.org>\nDescription: fixture\n"
                               for name, arch, state, version in records)
            (Path(directory) / "status").write_text(status)
            for file in ("installer/runtime/Dockerfile", "docker/scientific-runtime/Dockerfile"):
                formats = re.findall(r"dpkg-query -W -f='([^']+)'", (root / file).read_text())
                self.assertEqual(formats, [inventory.DPKG_FORMAT])
            actual = subprocess.check_output(["dpkg-query", "--admindir=" + directory, "-W",
                                              "-f=" + inventory.DPKG_FORMAT], text=True)
            self.assertEqual(inventory.component.dpkg_inventory(actual), (
                {"libsample:amd64": "2"}, {"libsample:i386": {"version": "1", "status": "config-files"},
                                          "waiting:amd64": {"version": "1.5", "status": "unpacked"}}))

    def test_inventory_binds_source_scientific_image_and_exact_wsl_packages(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "component-inventory.json"
            provenance = {"apt_packages": {"docker-ce": "29.9.1", "python3": "3.11"},
                          "component_sha256": "d" * 64}
            manifest = {"source_commit": "a" * 40, "runtime_image": "sha256:" + "b" * 64,
                        "rootfs_provenance": {**provenance, "rootfs_image_id": "sha256:" + "e" * 64}}
            value = {"schema_version": 1, "source_commit": "a" * 40,
                     "scientific": {"image_id": "sha256:" + "b" * 64, "apt_packages_tsv": "python3\t3.12\n",
                                    "r_packages_tsv": "Package\tVersion\tLicense\nbase\t4.4.2\tPart of R\n",
                                    "samtools_version": "samtools 1.21"},
                     "wsl": {"image_id": "sha256:" + "c" * 64,
                             "apt_packages_tsv": "docker-ce\t29.9.1\npython3\t3.11\n",
                             "component_provenance": provenance}, "scope": "inventory"}
            path.write_text(json.dumps(value))
            self.assertEqual(inventory.verify(path, manifest)["file"], path.name)
            for change in ("source", "image", "packages", "provenance", "empty-r", "escaped-tsv", "malformed-apt"):
                broken = copy.deepcopy(value)
                if change == "source":
                    broken["source_commit"] = "f" * 40
                elif change == "image":
                    broken["scientific"]["image_id"] = "sha256:" + "f" * 64
                elif change == "packages":
                    broken["wsl"]["apt_packages_tsv"] = "docker-ce\t0.1\n"
                elif change == "provenance":
                    broken["wsl"]["component_provenance"]["component_sha256"] = "f" * 64
                elif change == "empty-r":
                    broken["scientific"]["r_packages_tsv"] = ""
                elif change == "escaped-tsv":
                    broken["scientific"]["r_packages_tsv"] = broken["scientific"]["r_packages_tsv"].replace("\t", "\\t")
                else:
                    broken["scientific"]["apt_packages_tsv"] = "python3 3.12\n"
                path.write_text(json.dumps(broken))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    inventory.verify(path, manifest)

    def test_read_only_inventory_probe_has_temporary_space_for_r(self):
        with patch.object(inventory.subprocess, "check_output", return_value="value") as probe:
            self.assertEqual(inventory.run("image", "Rscript", "-e", "installed.packages()"), "value")
        command = probe.call_args.args[0]
        self.assertIn("--read-only", command)
        self.assertEqual(command[command.index("--tmpfs") + 1], "/tmp:rw,noexec,nosuid,size=256m")
        self.assertEqual(command[command.index("--env") + 1], "TMPDIR=/tmp")


if __name__ == "__main__":
    unittest.main()
