"""Regression checks for executable examples and packaged documentation."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import check_documentation_package as docs


class DocumentationPackageTests(unittest.TestCase):
    def test_installer_guides_use_the_latest_stable_downloads(self):
        latest = "https://github.com/GregorioDalia/NewPat-Desktop/releases/latest"
        stable_urls = {latest, latest + "/download/NewPat-Setup.exe", latest + "/download/SHA256SUMS"}
        readme = (docs.ROOT / "README.md").read_text(encoding="utf-8")
        download_section = readme.split("## Download\n", 1)[1].split("\n## ", 1)[0]
        windows_guide = (docs.ROOT / "docs/WINDOWS_INSTALLER.md").read_text(encoding="utf-8")
        for text in (download_section, windows_guide):
            release_urls = {url for _, url in docs.local_links(text) if "/releases/" in url}
            self.assertEqual(release_urls, stable_urls)
            self.assertIn("NewPat-<version>-Windows-complete.zip", text)
        for package in ("NewPat-<version>-macos-arm64.pkg", "NewPat-<version>-macos-x86_64.pkg",
                        "newpat-desktop_<version>_amd64.deb"):
            self.assertIn(package, download_section)

    def test_windows_zip_launcher_is_a_documented_cli_entry(self):
        text = r'''~~~powershell
.\newpat.cmd dnp-call --bam "C:\example data\sample.bam"
~~~'''
        self.assertEqual(list(docs.commands(text)),
                         [(2, ["dnp-call", "--bam", r"C:\example data\sample.bam"])])

    def test_multiline_examples_are_parsed_in_their_own_shell(self):
        text = """```powershell
& $newpat workflow snp-batch --bam ".\\space here.bam" `
    --panel ".\\panel.tsv"
```

```sh
newpat settings \\
  cpin
```
```text
newpat fictional-command
```
"""
        self.assertEqual(list(docs.commands(text)), [
            (2, ["workflow", "snp-batch", "--bam", ".\\space here.bam", "--panel", ".\\panel.tsv"]),
            (7, ["settings", "cpin"]),
        ])

    def test_continuation_requires_a_line_in_the_same_block(self):
        with self.assertRaisesRegex(ValueError, "Unfinished command"):
            list(docs.commands("```powershell\n& $newpat doctor `\n```\n"))

    def test_invalid_option_fails_with_guide_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp) / "guide.md"
            guide.write_text("```sh\nnewpat dnp-call --impossible-option\n```", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"guide.md:2:"):
                docs.check_examples(guide, docs.build_parser())

    def test_package_readme_must_match_reviewed_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            readme = Path(tmp) / "zip-readme.txt"
            readme.write_bytes(b"expected\r\n")
            package = Path(tmp) / "windows.zip"
            with ZipFile(package, "w") as archive:
                archive.writestr("README.txt", b"expected\n")
            with self.assertRaisesRegex(ValueError, "README.txt"):
                docs.check_members(package, {"README.txt": readme})

    def test_complete_zip_for_both_release_lines_and_legacy_testing_zip_only_for_09(self):
        for version in ("0.9.100", "1.0.0", "1.0.1"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                notes = f"docs/RELEASE_{version}.md"
                files = {"distribution-files.txt", "README.md", notes, "LICENSE", "THIRD_PARTY_NOTICES.md",
                         "examples/newpat-synthetic-trio.zip", "examples/newpat-synthetic-trio.zip.sha256",
                         "installer/windows/zip-install.cmd", "installer/windows/zip-readme.txt"}
                if version == "1.0.0":
                    files.add("installer/windows/testing-readme.txt")
                if version == "0.9.100":
                    files.update("installer/windows/" + name for name in docs.testing_package.sources(version).values())
                for name in files:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes((name + "\r\n").encode())
                (root / "distribution-files.txt").write_text("\n".join(sorted(files)), encoding="utf-8")
                work = root / "work"
                with patch.object(docs, "__version__", version), patch.object(docs, "GUIDES", ("README.md", notes)):
                    docs.check_package(root, work)
                packages = work / "packages"
                with ZipFile(packages / f"NewPat-{version}-Windows-complete.zip") as archive:
                    self.assertEqual(archive.read("README.txt"), (root / "installer/windows/zip-readme.txt").read_bytes())
                    self.assertEqual(archive.read("app/" + notes), (root / notes).read_bytes())
                    manifest = json.loads(archive.read("app/.distribution/installer-manifest.json"))
                    self.assertEqual(manifest["version"], version)
                    if "installer/windows/testing-readme.txt" in files:
                        self.assertEqual(archive.read("app/installer/windows/testing-readme.txt"),
                                         (root / "installer/windows/testing-readme.txt").read_bytes())
                if version == "0.9.100":
                    with ZipFile(packages / f"NewPat-{version}-Testing-installer.zip") as archive:
                        self.assertEqual(archive.read("README.txt"),
                                         (root / "installer/windows/testing-readme.txt").read_bytes())
                else:
                    self.assertEqual({p.name for p in packages.iterdir()},
                                     {f"NewPat-{version}-Windows-complete.zip", "windows-zip-build.json"})

    def test_a_required_text_present_on_disk_but_not_in_manifest_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("NewPat", encoding="utf-8")
            (root / "distribution-files.txt").write_text("distribution-files.txt\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"Missing.*README.md"):
                docs.check_package(root, root / "work")

    def test_offline_guide_links_must_resolve_in_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            guide = root / "guide.md"
            guide.write_text("[Start](./quickstart.md#demo) · [Online](https://example.org)", encoding="utf-8")
            quickstart = root / "quickstart.md"
            quickstart.write_text("# Demo", encoding="utf-8")
            files = {"guide.md": guide}
            with self.assertRaisesRegex(ValueError, "guide.md:1:.*quickstart.md"):
                docs.offline_targets(root, files, ["guide.md"])
            files["quickstart.md"] = quickstart
            self.assertEqual(docs.offline_targets(root, files, ["guide.md"]), {"quickstart.md"})
