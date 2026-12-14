"""Regression checks for executable examples and packaged documentation."""
from contextlib import chdir, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import check_documentation_package as docs
from newpat.cli import main
from newpat.experiments.transport import DockerTransport
from newpat.paths import ProjectLayout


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

    def test_macos_launcher_separates_runtime_management_from_cli_options(self):
        guide = '''```bash
"$newpat_cli" --runtime status
"$newpat_cli" doctor --runtime
```'''
        self.assertEqual(list(docs.commands(guide)), [(3, ["doctor", "--runtime"])])

    def test_documented_example_plans_the_shipped_trio_without_a_runtime(self):
        guide = (docs.ROOT / "docs/USER_GUIDE.md").read_text(encoding="utf-8")
        prefix = ["--dry-run", "workflow", "analyze", "--caller", "tables"]
        examples = [args for _, args in docs.commands(guide) if args[:len(prefix)] == prefix]
        self.assertEqual(len(examples), 2)
        powershell, unix = examples
        self.assertEqual(powershell, [arg.removeprefix("$PWD/") for arg in unix])
        # A quoted expansion must remain one argument even in a folder with spaces.
        expanded = guide.replace("$PWD", "/example folder")
        self.assertIn([arg.replace("$PWD", "/example folder") for arg in unix],
                      [args for _, args in docs.commands(expanded)])
        for launcher, args in (("Windows", powershell), ("macOS", unix)):
            for marker in ("dnp", "snp"):
                with self.subTest(launcher=launcher, marker=marker), tempfile.TemporaryDirectory() as tmp:
                    self.check_trio_plan(Path(tmp).resolve(), launcher, marker, args)

    def check_trio_plan(self, root, launcher, marker, args):
        app = root / "app"
        app.mkdir()
        layout = ProjectLayout(app, root, root / "data", root / "runs", app / "compose.yaml")
        with ZipFile(docs.ROOT / "examples/newpat-synthetic-trio.zip") as archive:
            archive.extractall(root / "example folder")
        trio = root / "example folder/synthetic-trio"
        # Expand the documented paths before the installed Mac launcher changes directory.
        args = [arg.replace("dnp", marker).replace("$PWD", str(trio)) for arg in args]
        layout.data_dir.mkdir()
        cwd = layout.data_dir if launcher == "macOS" else trio
        with chdir(cwd), redirect_stdout(StringIO()), \
                patch.object(ProjectLayout, "discover", return_value=layout), \
                patch.object(DockerTransport, "from_environment", return_value=DockerTransport(dry_run=True)):
            self.assertEqual(main(args), 0)
        run, = layout.runs_dir.iterdir()
        self.assertEqual(json.loads((run / "run.json").read_bytes())["status"], "planned")
        steps = json.loads((run / "work/engine-plan.json").read_bytes())["steps"]
        self.assertEqual([step["id"] for step in steps], [f"{marker}_{m}" for m in ("contamination", "cpi", "cpin")])
        self.assertEqual([cutoff["label"] for cutoff in steps[1]["inputs"]["cutoffs"]], ["Full", "First"])
        self.assertFalse((run / "output/workflow").exists())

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
                docs.offline_targets(root, files)
            files["quickstart.md"] = quickstart
            self.assertEqual(docs.offline_targets(root, files), {"quickstart.md"})
            quickstart.write_text("[Inputs](examples/)", encoding="utf-8")
            (root / "examples").mkdir()
            (root / "examples/input.tsv").write_text("data", encoding="utf-8")
            files["examples-old/input.tsv"] = root / "examples-old/input.tsv"
            with self.assertRaisesRegex(ValueError, "quickstart.md:1:.*examples"):
                docs.offline_targets(root, files)
            files["examples/input.tsv"] = root / "examples/input.tsv"
            self.assertEqual(docs.offline_targets(root, files), {"quickstart.md", "examples/input.tsv"})
