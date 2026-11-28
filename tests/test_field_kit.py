import importlib.util
import json
from pathlib import Path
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


launch = load("avvio")
builder = load("build")


class FieldKitTests(unittest.TestCase):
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
                self.assertEqual(set(z.namelist()), set(builder.LAUNCHERS) | drivers | {"source-commit.txt"})
                cmd = z.getinfo("Avvia-Collaudo-Mac.command")
                self.assertEqual(cmd.create_system, 3)
                self.assertEqual(cmd.external_attr >> 16 & 0o777, 0o755)
                self.assertTrue(z.read(cmd).startswith(b"#!/bin/sh\n"))
                self.assertIn(b"\r\n", z.read("Avvia-Collaudo-Windows.cmd"))
                self.assertEqual(z.read("source-commit.txt").strip(), b"a" * 40)

    def test_quick_uses_only_id16_reference_and_dnp_without_requesting_snp(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "app"
            dist = project / ".distribution"
            dist.mkdir(parents=True)
            (dist / "installer-manifest.json").write_text(json.dumps({
                "version": launch.VERSION, "source_commit": "b" * 40}))
            (root / "field_benchmark").mkdir()
            (root / "field_benchmark/field_benchmark.py").write_text("pass\n")
            inputs = {n: root / n for n in ("ID16_11.bam", "ref.fa", "DNPs.txt")}
            for path in inputs.values():
                path.touch()
            args = ["avvio.py", "--app", str(project), "--id16", str(inputs["ID16_11.bam"]),
                    "--reference", str(inputs["ref.fa"]), "--dnp-panel", str(inputs["DNPs.txt"]),
                    "--output", str(root / "out"), "--profile", "quick"]
            with (patch.object(sys, "argv", args), patch.object(launch, "KIT", root),
                  patch.object(sys, "platform", "win32"), patch("builtins.input", side_effect=AssertionError),
                  patch.object(launch.subprocess, "run") as run):
                run.return_value.returncode = 0
                self.assertEqual(launch.run(launch.arguments()), 0)
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index("--profile") + 1], "quick")
                self.assertIn("--id16", argv)
                self.assertNotIn("--id22", argv)
                self.assertNotIn("--snp-panel", argv)
                (root / "source-commit.txt").write_text("a" * 40)
                with self.assertRaisesRegex(ValueError, "build"):
                    launch.run(launch.arguments())
                self.assertEqual(run.call_count, 1)
