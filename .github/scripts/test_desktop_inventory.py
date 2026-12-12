"""Published package readers operate on bytes in a private staging directory."""

import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import desktop_inventory as desktop
import release_inputs


def archive(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, value in entries:
            info = tarfile.TarInfo(name)
            if isinstance(value, bytes):
                info.size = len(value)
                tar.addfile(info, io.BytesIO(value))
            else:
                info.type, = value
                info.linkname = "../target"
                tar.addfile(info)
    stream.seek(0)
    return stream


class DesktopInventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_digest_verified_files_only_and_no_links_on_disk(self):
        listing = {"app/binary": {"sha256": hashlib.sha256(b"bytes").hexdigest()}, "alias": {"link": "../target"}}
        desktop.stage_files(archive([("./app/binary", b"bytes"), ("alias", (tarfile.SYMTYPE,))]), self.root, listing)
        self.assertEqual((self.root / "app/binary").read_bytes(), b"bytes")
        self.assertFalse((self.root / "alias").is_symlink())

    def test_missing_duplicate_special_oversize_or_inconsistent_member_blocks_scan(self):
        expected = {"a": {"sha256": hashlib.sha256(b"1").hexdigest()}}
        for i, (entries, inventory) in enumerate((
            ([("a", b"2")], expected), ([("b", b"1")], expected),
            ([("a", b"1")], {**expected, "missing": {}}), ([("a", b"1"), ("./a", b"1")], None),
            ([("a", b"too long")], None), ([("a", (tarfile.SYMTYPE,))], expected),
            ([("a", (tarfile.LNKTYPE,))], None), ([("a", (tarfile.FIFOTYPE,))], None),
            ([("../escape", b"1")], None), ([("/absolute", b"1")], None),
        )):
            with self.subTest(i=i), self.assertRaises(ValueError):
                desktop.stage_files(archive(entries), self.root / str(i), inventory, limit=4)
        self.assertFalse((self.root / "escape").exists())

    def test_missing_or_duplicate_xar_payload_is_rejected_before_decode(self):
        path = "NewPat-component.pkg/Payload"
        for listing in ("other", path + "\n" + path * 2):
            with patch.object(desktop.subprocess, "check_output", return_value=listing), \
                    patch.object(desktop.subprocess, "Popen") as run, self.assertRaisesRegex(ValueError, "ambiguous"):
                with desktop.package_stream(self.root / "sample.pkg"):
                    self.fail("Invalid XAR member reached the decoder")
            run.assert_not_called()

    def test_wrong_package_digest_or_architecture_stops_before_expansion(self):
        package = self.root / "mac.pkg"
        package.write_bytes(b"fixture")
        build = self.root / "build.json"
        manifest = {"version": "1.0.0", "source_commit": "a" * 40}
        record = {**manifest, "package": package.name, "package_size": 7, "package_sha256": desktop.sha256(package),
                  "architecture": "arm64", "scientific_platform": "linux/arm64"}
        inputs = {"macos_arm64": package, "macos_arm64_build": build}
        for change in ({"architecture": "x86_64"}, {"package_sha256": "f" * 64}, {"source_commit": "b" * 40},
                       {"scientific_platform": "linux/amd64"}, {"package_size": 0}):
            build.write_text(json.dumps({**record, **change}))
            with patch.object(desktop, "package_stream") as expand, self.assertRaisesRegex(ValueError, "identity"):
                desktop.mac_files(self.root, inputs, manifest, "arm64")
            expand.assert_not_called()

    def test_desktop_assets_are_bound_to_the_tag_and_missing_apple_silicon_cannot_be_substituted(self):
        tag = "v1.0.0"
        manifest = {"version": "1.0.0", "release_tag": tag, "source_commit": "d" * 40}
        names = ["installer-manifest.json", *(n.format(version="1.0.0") for n in release_inputs.DESKTOP_FILES.values())]
        assets = [{"name": name, "digest": "sha256:" + "e" * 64, "size": 4,
                   "browser_download_url": f"https://github.com/{release_inputs.REPOSITORY}/releases/download/{tag}/{name}"}
                  for name in names]
        record = {"tag_name": tag, "id": 11, "draft": False, "assets": assets}

        def place(url, file, digest, size):
            file.write_text(json.dumps(manifest))
            return file

        with patch.object(release_inputs, "official_release", return_value=(release_inputs.REPOSITORY, record)), \
                patch.object(release_inputs, "checked_download", side_effect=place):
            paths = release_inputs.release_inputs(tag, release_inputs.DESKTOP_FILES, self.root)
            self.assertEqual(paths["macos_arm64"].name, "NewPat-1.0.0-macos-arm64.pkg")
            self.assertEqual(paths["windows"].name, "NewPat-1.0.0-Windows-complete.zip")
            record["assets"] = [row for row in assets if row["name"] != paths["macos_arm64"].name]
            with self.assertRaisesRegex(ValueError, "Missing"):
                release_inputs.release_inputs(tag, release_inputs.DESKTOP_FILES, self.root)
        with patch.object(release_inputs, "official_release") as fetch, self.assertRaisesRegex(ValueError, "tag"):
            release_inputs.release_inputs("v1.0.0/other", [], self.root)
        fetch.assert_not_called()

    def test_duplicate_image_and_browser_binary_must_match_published_hash(self):
        file = self.root / "image.tar.gz"
        file.write_bytes(b"abc")
        asset = {"file": file.name, "sha256": desktop.sha256(file), "size": 3}
        desktop.check_image(file, asset)
        file.write_bytes(b"abd")
        with self.assertRaisesRegex(ValueError, "differs"):
            desktop.check_image(file, asset)
        vendor = self.root / "src/newpat/desktop/web/vendor"
        for name, folder in (("igv", vendor), ("pdfmake", vendor / "pdfmake")):
            folder.mkdir(parents=True)
            script = folder / (name + ".min.js")
            script.write_bytes(b"fixture")
            (folder / "manifest.json").write_text(json.dumps({
                "package": name, "version": "1.2.3", "assets": {script.name: {"sha256": desktop.sha256(script)}}}))
        self.assertEqual([v["purl"] for v in desktop.web_components(self.root)],
                         ["pkg:npm/igv@1.2.3", "pkg:npm/pdfmake@1.2.3"])
        (vendor / "igv.min.js").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            desktop.web_components(self.root)
