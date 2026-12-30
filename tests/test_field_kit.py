import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile


KIT = Path(__file__).resolve().parents[1] / "scripts" / "field_kit"


def load(name):
    spec = importlib.util.spec_from_file_location("newpat_field_kit_" + name, KIT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with patch.object(sys, "path", list(sys.path)):
    launch = load("avvio")
builder = load("build")


class FieldKitTests(unittest.TestCase):
    def test_extracted_kit_checks_exact_version_and_commit_on_both_platforms(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "pyproject.toml"
            project.write_text('[project]\nversion = "1.0.1"\n', encoding="utf-8")
            kit = root / "field kit.zip"
            with patch.object(builder, "PROJECT", project):
                builder.build(kit, "d" * 40)
            with zipfile.ZipFile(kit) as z:
                z.extractall(root)
            self.assertEqual((root / "source-version.txt").read_text().strip(), "1.0.1")
            dist = root / "application/.distribution"
            dist.mkdir(parents=True)
            for name in ("installer-manifest.json", "macos-manifest.json"):
                (dist / name).write_text(json.dumps({"version": "1.0.1", "source_commit": "d" * 40,
                                                     "architecture": "arm64"}))
            # Use only the files in the ZIP, as in the embedded interpreter.
            check = """
import json, os, platform, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import avvia_kit, avvio, field_benchmark, version_comparison
platform.machine = lambda: 'arm64'
app = Path('application')
for system in ('win32', 'darwin'):
    sys.platform = system
    path = field_benchmark.manifest_path(app)
    original = avvio.read_identity(app)
    assert original == field_benchmark.read_identity(Path.cwd(), app)
    for bad in ({'version':'1.0.0'}, {'source_commit':'c'*40}):
        path.write_text(json.dumps({**original, **bad}))
        try:
            avvio.read_identity(app)
        except ValueError:
            pass
        else:
            raise AssertionError('Mismatched installed package accepted')
    path.write_text(json.dumps(original))
sys.platform = 'win32'
os.environ['SYSTEMROOT'] = str(Path('Windows root').resolve())
files = [Path(name).resolve() for name in ('legacy/current.json', 'sample.bam', 'ref.fa', 'dnp.txt', 'snp.txt')]
for file in files:
    file.parent.mkdir(exist_ok=True)
    file.touch()
selected = iter(files)
def choose_file(command, *, env, stdout, encoding):
    assert Path(command[0]) == Path(os.environ['SYSTEMROOT']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    assert command[1:] == ['-NoProfile', '-STA', '-Command', avvio.DIALOG_WINDOWS]
    assert env['NEWPAT_KIT_DIALOG_TITLE'] and env['NEWPAT_KIT_DIALOG_FILTER']
    return subprocess.CompletedProcess(command, 0, str(next(selected)) + '\\r\\n')
avvio.subprocess.run = choose_file
version_comparison.baseline_app = lambda path: None
def check_selected(opts, selected_app, output):
    assert opts.baseline == files[0] and selected_app == app.resolve()
    assert opts.bam == [files[1]] and opts.reference == files[2]
    assert opts.dnp_panel == files[3] and opts.snp_panel == files[4]
    assert opts.rounds == 4
    return 17
version_comparison.run = check_selected
assert avvia_kit.main(['--app',str(app),'--choose-versions','--output','reports']) == 17
# Explicit PowerShell call used in the field. The dialog iterator is exhausted.
def check_explicit(opts, selected_app, output):
    assert not opts.choose_versions and opts.baseline == files[0]
    assert opts.bam == [files[1]] and opts.reference == files[2]
    assert opts.dnp_panel == files[3] and opts.snp_panel == files[4]
    assert (opts.rounds, opts.cpus, opts.memory_mb) == (4, None, None)
    assert selected_app == app.resolve() and output == Path('prove separate').resolve()
    return 19
version_comparison.run = check_explicit
args = ['--app', str(app), '--baseline', str(files[0]), '--bam', str(files[1]),
        '--reference', str(files[2]), '--dnp-panel', str(files[3]), '--snp-panel', str(files[4]),
        '--rounds', '4', '--output', 'prove separate']
assert avvia_kit.main(args) == 19
try:
    avvia_kit.main(['--app', str(app), '--choose-versions', '--bam', str(files[1])])
except ValueError as exc:
    assert 'finestre' in str(exc)
else:
    raise AssertionError('Mixed interactive and explicit input selection accepted')
for name in ('source-version.txt', 'source-commit.txt'):
    stamp = Path(name)
    data = stamp.read_bytes()
    stamp.unlink()
    try:
        avvio.read_identity(app)
    except FileNotFoundError:
        pass
    else:
        raise AssertionError('Unbound kit accepted')
    stamp.write_bytes(data)
"""
            subprocess.run([sys.executable, "-I", "-B", "-c", check], cwd=root, check=True)

    def test_builder_never_emits_an_unbound_kit(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "kit.zip"
            for commit in (None, "", "a" * 39, "g" * 40):
                with self.assertRaises(ValueError):
                    builder.build(output, commit)
            self.assertFalse(output.exists())

    def test_archive_contains_only_kit_and_driver_with_cross_platform_permissions(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            code = directory / "code"
            code.mkdir()
            for name in builder.DRIVERS:
                (code / name).write_text("pass\n")
            (code / "test_private.py").write_text("pass\n")
            (code / "sample.bam").write_bytes(b"local only")
            kit = directory / "kit.zip"
            with patch.object(builder, "RUNNER", code):
                builder.build(kit, "a" * 40)
            with zipfile.ZipFile(kit) as z:
                drivers = {"field_benchmark/" + name for name in builder.DRIVERS}
                self.assertEqual(set(z.namelist()), set(builder.LAUNCHERS) | drivers | {"source-commit.txt", "source-version.txt"})
                cmd = z.getinfo("Avvia-Collaudo-Mac.command")
                self.assertEqual(cmd.create_system, 3)
                self.assertEqual(cmd.external_attr >> 16 & 0o777, 0o755)
                self.assertTrue(z.read(cmd).startswith(b"#!/bin/sh\n"))
                self.assertIn(b"\r\n", z.read("Avvia-Collaudo-Windows.cmd"))
                self.assertEqual(z.read("source-commit.txt").strip(), b"a" * 40)

    def test_windows_compact_run_passes_only_three_user_inputs_and_checks_build(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / "app"
            dist = project / ".distribution"
            dist.mkdir(parents=True)
            (dist / "installer-manifest.json").write_text(json.dumps({
                "version": "1.0.0", "source_commit": "b" * 40}))
            (root / "source-commit.txt").write_text("b" * 40)
            (root / "source-version.txt").write_text("1.0.0")
            (root / "field_benchmark").mkdir()
            driver = root / "field_benchmark/field_benchmark.py"
            driver.write_text("pass\n")
            paths = [root / n for n in ("ID16_11.bam", "genome ref.fa", "DNPs.txt")]
            for path in paths:
                path.touch()
            cli = ["--app", str(project), "--id16", str(paths[0]), "--reference", str(paths[1]),
                   "--dnp-panel", str(paths[2]), "--output", str(root / "results")]
            with (patch.object(sys, "platform", "win32"), patch.object(launch, "KIT", root),
                  patch.object(launch, "select_file", side_effect=AssertionError),
                  patch("builtins.input", side_effect=AssertionError),
                  patch.object(launch.subprocess, "run") as run):
                run.return_value.returncode = 7
                self.assertEqual(launch.run(launch.arguments(cli)), 7)
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index(str(driver)) + 1:], cli)
                (root / "source-commit.txt").write_text("a" * 40)
                with self.assertRaisesRegex(ValueError, "build"):
                    launch.run(launch.arguments(cli))
                self.assertEqual(run.call_count, 1)

    def test_mac_discovers_id16_and_its_reference_and_panel_without_prompts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = root / "app"
            dist = app / ".distribution"
            dist.mkdir(parents=True)
            (dist / "macos-manifest.json").write_text(json.dumps({
                "version": "1.0.0", "source_commit": "c" * 40, "architecture": "arm64"}))
            (root / "source-commit.txt").write_text("c" * 40)
            (root / "source-version.txt").write_text("1.0.0")
            (root / "field_benchmark").mkdir()
            (root / "field_benchmark/field_benchmark.py").touch()
            inputs = root / "Downloads" / "FileSapienzaTest"
            inputs.mkdir(parents=True)
            bam = inputs / "ID16_11.bam"
            reference = inputs / "Homo_sapiens.GRCh37.dna.primary_assembly.fa"
            dnp = inputs / "DNPs_list_newpat_.txt"
            for path in (bam, reference, dnp):
                path.touch()
            with (patch.object(sys, "platform", "darwin"), patch.object(launch.kit_identity.platform, "machine", return_value="arm64"),
                  patch.object(launch, "KIT", root), patch.object(Path, "home", return_value=root),
                  patch.object(launch, "select_file", side_effect=AssertionError),
                  patch("builtins.input", side_effect=AssertionError),
                  patch.object(launch.subprocess, "run") as run):
                run.return_value.returncode = 0
                options = launch.arguments(["--app", str(app)])
                self.assertEqual(launch.run(options), 0)
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index("--app"):], [
                    "--app", str(app), "--id16", str(bam), "--reference", str(reference),
                    "--dnp-panel", str(dnp), "--output", str(root / "Downloads" / "Collaudi-NewPat")])
                other = root / "other.bam"
                other.touch()
                options.id16 = other
                with self.assertRaisesRegex(ValueError, "ID16_11.bam"):
                    launch.run(options)
                self.assertEqual(run.call_count, 1)
