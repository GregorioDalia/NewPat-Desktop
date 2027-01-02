from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import inspect
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from snp_output_helpers import write_snp_auxiliary


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = PROJECT_ROOT / "engine" / "main.py"
SPEC = importlib.util.spec_from_file_location("newpat_bundled_engine", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
engine = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(engine)


class EngineInventoryTests(unittest.TestCase):
    def test_scientific_modules_ship_in_the_installer_and_the_runtime(self):
        source = PROJECT_ROOT / "src" / "newpat_scientific"
        required = {path.relative_to(PROJECT_ROOT).as_posix()
                    for pattern in ("*.py", "*.c", "*.R", "*.json", "catalog_data/*.json")
                    for path in source.glob(pattern)}
        shipped = set((PROJECT_ROOT / "distribution-files.txt").read_text(encoding="utf-8").splitlines())
        dockerfile = PROJECT_ROOT / "docker/scientific-runtime/Dockerfile"
        runtime = set()
        for line in dockerfile.read_text(encoding="utf-8").splitlines():
            if not line.startswith("COPY src/newpat_scientific/"):
                continue
            *sources, destination = line.split()[1:]
            for path in sources:
                target = "/opt/newpat/lib/" + path.removeprefix("src/")
                if path.endswith("/"):
                    self.assertEqual(destination, target)
                    runtime.update(item for item in required if item.startswith(path))
                else:
                    self.assertEqual(destination + Path(path).name, target)
                    runtime.add(path)
        with self.subTest(bundle="installer"):
            self.assertEqual(required - shipped, set())
        with self.subTest(bundle="scientific runtime"):
            self.assertEqual(required - runtime, set())
        with self.subTest(bundle="engine verification"):
            inventory = {f"src/newpat_scientific/{name}"
                         for name in (*engine.PREPARATION_FILES, *engine.CATALOG_FILES)}
            self.assertEqual(inventory, required)


class EnginePackageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="newpat engine ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / "engine").mkdir()
        shutil.copyfile(MODULE_PATH, self.root / "engine" / "main.py")
        shutil.copytree(PROJECT_ROOT / "src" / "newpat_scientific",
                        self.root / "lib" / "newpat_scientific",
                        ignore=shutil.ignore_patterns("__pycache__"))
        scientific = self.root / "scientific"
        scientific.mkdir()
        lines = []
        for workflow, relative in engine.SCRIPT_PATHS.items():
            source = scientific / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            # The relocated bundle carries the actual reviewed sources, so the
            # source-bound catalog can be checked without a desktop checkout.
            shutil.copyfile(PROJECT_ROOT / "scientific" / relative, source)
            lines.append(f"{hashlib.sha256(source.read_bytes()).hexdigest()}  {relative}\n")
        self.manifest = scientific / "SHA256SUMS"
        self.manifest.write_text("".join(lines), encoding="utf-8")

    def call_main(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(engine, "BUNDLE_ROOT", self.root):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = engine.main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_describe_verifies_and_identifies_each_source(self):
        code, output, errors = self.call_main(["describe", "--json"])
        self.assertEqual(code, 0, errors)
        metadata = json.loads(output)
        self.assertEqual(metadata["schema_version"], 1)
        self.assertEqual(metadata["interface"], "native-r-v1")
        self.assertEqual(metadata["manifest"]["sha256"],
                         hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.assertEqual(set(metadata["workflows"]), set(engine.SCRIPT_PATHS))
        self.assertEqual(metadata["workflow_interfaces"], {
            "contamination": "contamination-v2", "snp-call": "snp-call-v3", "dnp-call": "dnp-call-v2",
            "cpi": "cpi-v5", "cpin": "cpin-v3", "fetal-sex": "fetal-sex-v4",
        })
        self.assertEqual(metadata["plan_execution"], {
            "interface": "workflow-plan-execution-v2", "schema_version": 1,
            "workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"], "scheduling": "dependency-order-with-bounded-independent-snp", "resume": False,
        })
        self.assertEqual(metadata["preparation"]["interface"], "workflow-preparation-v1")
        self.assertEqual(metadata["scientific_validation"], {
            "interface": "scientific-validation-v1",
            "input_workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"],
            "output_workflows": ["dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"],
            "snp_alleles": "uppercase-working-copy",
            "snp_model": "SNPcall-2.0", "snp_output_columns": 17,
            "snp_panel_formats": ["chr-pos-ref-alt", "legacy-chr:pos-ref-alt", "headerless-Y-chr-pos-ref-alt",
                                  "headerless-chr-pos-ref-alt", "headerless-chr:pos-ref-alt"],
        })
        self.assertNotIn("experimental_index_reuse", metadata)
        hashes = metadata["preparation"]["file_sha256"]
        self.assertNotIn("lib/newpat_scientific/index_reuse.py", hashes)
        self.assertEqual(len(hashes), 1 + len(engine.PREPARATION_FILES) + len(engine.CATALOG_FILES))
        self.assertIn("lib/newpat_scientific/performance.py", hashes)
        for name in ("caller_budget.py", "scratch.py", "overlap.py", "dnp_pileup.py", "dnp_blocks.R", "progress.py", "progress.R", "parallel.py", "parallel.R"):
            self.assertIn(f"lib/newpat_scientific/{name}", hashes)
        self.assertIn("engine/main.py", hashes)
        self.assertEqual(metadata["dnp_index_reader"], "dnp-block-index-v1")
        self.assertIn("lib/newpat_scientific/dnp_index.c", hashes)
        self.assertIn("lib/newpat_scientific/contamination.py", hashes)
        self.assertIn("lib/newpat_scientific/snp.py", hashes)
        self.assertIn("lib/newpat_scientific/dnp.py", hashes)
        self.assertIn("lib/newpat_scientific/cpi.py", hashes)
        self.assertIn("lib/newpat_scientific/cpi_frequencies.py", hashes)
        self.assertIn("lib/newpat_scientific/cpin_precision.py", hashes)
        self.assertIn("lib/newpat_scientific/dnp_frequency_usage.py", hashes)
        self.assertIn("lib/newpat_scientific/catalog.py", hashes)
        self.assertIn("lib/newpat_scientific/plan.py", hashes)
        self.assertEqual(metadata["caller_coordination"], "caller-coordination-v1")
        self.assertIn("lib/newpat_scientific/coordination.py", hashes)
        self.assertIn("lib/newpat_scientific/executor.py", hashes)
        self.assertIn("lib/newpat_scientific/desktop_scheduling.py", hashes)
        for workflow in engine.SCRIPT_PATHS:
            self.assertIn(f"lib/newpat_scientific/catalog_data/{workflow}.json", hashes)
        for relative, digest in hashes.items():
            self.assertEqual(hashlib.sha256((self.root / relative).read_bytes()).hexdigest(), digest)
        for workflow, relative in engine.SCRIPT_PATHS.items():
            actual = metadata["workflows"][workflow]
            self.assertEqual(actual["script"], f"scientific/{relative}")
            self.assertEqual(actual["sha256"],
                             hashlib.sha256((self.root / actual["script"]).read_bytes()).hexdigest())

    def test_image_plan_gate_accepts_inferred_marker_and_rejects_wrong_marker(self):
        spec = importlib.util.spec_from_file_location(
            "newpat_package_plan_gate", PROJECT_ROOT / "scripts/verify_engine_package.py")
        helper = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(PROJECT_ROOT / "scripts"), *sys.path]):
            spec.loader.exec_module(helper)

        def run_image(identifier, arguments, *, inputs, expected_returncode=0):
            # The request itself uses platform-independent container paths; the
            # host temporary filename is only passed to argparse's --plan file.
            code, output, errors = self.call_main(["validate-plan", "--plan", str(inputs / "plan.json")])
            self.assertEqual(code, expected_returncode, errors)
            return output if code == 0 else output + errors

        root = self.root / "valid plan check"
        root.mkdir()
        with patch.object(helper, "run_image", side_effect=run_image):
            helper.check_plan_contract("fixture-image", root)

        def wrong_marker(*args, **kwargs):
            report = json.loads(run_image(*args, **kwargs))
            report["plan"]["steps"][1]["parameters"]["marker_type"] = "SNP"
            return json.dumps(report)

        invalid = self.root / "wrong marker check"
        invalid.mkdir()
        with patch.object(helper, "run_image", side_effect=wrong_marker), \
                self.assertRaisesRegex(ValueError, "unexpected plan"):
            helper.check_plan_contract("fixture-image", invalid)

    def test_numeric_regression_provenance_accepts_complete_engine_source_inventory(self):
        from newpat.errors import ValidationError
        from newpat.paths import ProjectLayout

        spec = importlib.util.spec_from_file_location(
            "newpat_regression_provenance", PROJECT_ROOT / "scripts/verify_contamination_update.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        code, output, errors = self.call_main(["describe", "--json"])
        self.assertEqual(code, 0, errors)
        metadata = json.loads(output)
        layout = ProjectLayout(self.root, self.root, self.root / "data", self.root / "runs",
                               self.root / "compose.yaml")
        run = self.root / "runs/provenance"
        (run / "work").mkdir(parents=True)
        compose = run / "work/engine-compose.json"
        compose.write_text(json.dumps({"services": {"scientific": {
            "read_only": True, "network_mode": "none", "volumes": [{
                "type": "bind", "source": str(run), "target": str(layout.container_path(run)),
                "bind": {"create_host_path": False},
            }, {"type": "volume", "target": "/scratch", "read_only": False}],
        }}}), encoding="utf-8")
        record = {"status": "succeeded", "workflow": "contamination", "source": {"role": "client"},
                  "input_mounts": [], "runtime": {"engine": metadata, "image_id": "sha256:" + "a" * 64},
                  "commands": [{"argv": ["docker", "compose", "-f", str(compose), "run", "scientific",
                                           "python3", "/opt/newpat/engine/main.py", "execute", "contamination"]}]}
        (run / "run.json").write_text(json.dumps(record), encoding="utf-8")
        helper.check_bundled_run(run, layout)
        del metadata["preparation"]["file_sha256"]["lib/newpat_scientific/outputs.py"]
        (run / "run.json").write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "preparazione"):
            helper.check_bundled_run(run, layout)

    def test_rejected_snp_inputs_must_not_reach_the_bundled_r_caller(self):
        with patch.object(sys, "path", [str(PROJECT_ROOT / "scripts"), *sys.path]):
            import verify_engine_package as verifier
        output = self.root / "output"
        output.mkdir()
        verifier.check_snp_rejected_before_r("samtools failed", output)
        source = (self.root / "scientific" / engine.SCRIPT_PATHS["snp-call"]).read_text(encoding="utf-8")
        marker = ">> SNPcall 2.0 started"
        self.assertIn(f'cat("{marker}\\n")', source)
        with self.assertRaisesRegex(ValueError, "reached R"):
            verifier.check_snp_rejected_before_r(f"engine\n{marker}\nerror", output)
        (output / "partial.tsv").touch()
        with self.assertRaisesRegex(ValueError, "output"):
            verifier.check_snp_rejected_before_r("samtools failed", output)

    def test_snp_plan_accepts_anonymous_scratch_without_relaxing_input_isolation(self):
        from newpat.paths import ProjectLayout

        spec = importlib.util.spec_from_file_location(
            "newpat_snp_plan_provenance", PROJECT_ROOT / "scripts/verify_snp_workflow.py")
        helper = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(PROJECT_ROOT / "scripts"), *sys.path]):
            spec.loader.exec_module(helper)
        layout = ProjectLayout(self.root, self.root, self.root / "data", self.root / "runs",
                               self.root / "compose.yaml")
        run = self.root / "runs/snp-plan"
        (run / "work").mkdir(parents=True)
        record = {
            "status": "succeeded", "source": {"role": "client"},
            "commands": [{"argv": ["python3", "/opt/newpat/engine/main.py", "execute-plan"]}],
            "runtime": {"engine": {"plan_execution": {"workflows": ["snp-call"]}}},
            "input_mounts": [{"container_path": "/inputs/sample.bam"}],
        }
        (run / "run.json").write_text(json.dumps(record), encoding="utf-8")
        original = {"type": "bind", "source": str(self.root / "original.bam"),
                    "target": "/inputs/sample.bam", "read_only": True,
                    "bind": {"create_host_path": False}}
        current_run = {"type": "bind", "source": str(run),
                       "target": str(layout.container_path(run)), "read_only": False,
                       "bind": {"create_host_path": False}}
        scratch = {"type": "volume", "target": "/scratch", "read_only": False}
        compose = run / "work/engine-compose.json"

        def write_mounts(volumes):
            compose.write_text(json.dumps({"services": {"scientific": {
                "read_only": True, "network_mode": "none", "volumes": volumes,
            }}}), encoding="utf-8")

        write_mounts([original, current_run, scratch])
        self.assertEqual(helper._client_record(run, layout), record)
        for label, replacement in {
            "missing": [],
            "host bind": [{**scratch, "type": "bind", "source": str(self.root)}],
            "named volume": [{**scratch, "source": "shared-scratch"}],
            "duplicate": [scratch, scratch],
            "read-only": [{**scratch, "read_only": True}],
        }.items():
            with self.subTest(scratch=label):
                write_mounts([original, current_run, *replacement])
                with self.assertRaisesRegex(ValueError, "anonymous scratch"):
                    helper._client_record(run, layout)
        write_mounts([{**original, "read_only": False}, current_run, scratch])
        with self.assertRaisesRegex(ValueError, "original input writable"):
            helper._client_record(run, layout)

    def test_modified_or_missing_script_prevents_execution(self):
        source = self.root / "scientific" / engine.SCRIPT_PATHS["cpi"]
        for condition in ("modified", "missing"):
            with self.subTest(condition=condition):
                if condition == "modified":
                    source.write_text("# unexpected change\n", encoding="utf-8")
                else:
                    source.unlink()
                with patch.object(engine.os, "execvp") as execute:
                    code, _, errors = self.call_main(["run", "snp-call", "--", "--help"])
                self.assertEqual(code, 2)
                self.assertIn(engine.SCRIPT_PATHS["cpi"], errors)
                execute.assert_not_called()

    def test_missing_manifest_prevents_execution(self):
        self.manifest.unlink()
        with patch.object(engine.os, "execvp") as execute:
            code, _, errors = self.call_main(["run", "cpi", "--", "--help"])
        self.assertEqual(code, 2)
        self.assertIn("Cannot read scientific manifest", errors)
        execute.assert_not_called()

    def test_incomplete_duplicate_and_invalid_manifests_are_rejected(self):
        original = self.manifest.read_text(encoding="utf-8")
        cases = {
            "empty": "",
            "missing": "".join(original.splitlines(keepends=True)[1:]),
            "duplicate": original + original.splitlines(keepends=True)[0],
            "invalid digest": original.replace(original[:64], "not-a-sha256", 1),
            "unexpected path": original + f"{'0' * 64}  ../outside.R\n",
        }
        for label, contents in cases.items():
            with self.subTest(case=label):
                self.manifest.write_text(contents, encoding="utf-8")
                with patch.object(engine.os, "execvp") as execute:
                    code, _, _ = self.call_main(["run", "cpi", "--", "--help"])
                self.assertEqual(code, 2)
                execute.assert_not_called()

    def test_script_symlink_cannot_escape_bundle(self):
        source = self.root / "scientific" / engine.SCRIPT_PATHS["cpi"]
        external = self.root / "outside.R"
        external.write_bytes(source.read_bytes())
        source.unlink()
        try:
            source.symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest("Creating symbolic links is unavailable on this platform.")
        with patch.object(engine.os, "execvp") as execute:
            code, _, errors = self.call_main(["run", "cpi", "--", "--help"])
        self.assertEqual(code, 2)
        self.assertIn("escapes its bundle", errors)
        execute.assert_not_called()

    def test_native_arguments_are_forwarded_without_a_shell(self):
        native = ["--pileup_dir", "/inputs/sample files", "--pairs", "A:A,B:B", "--literal=$(echo x)"]
        with patch.object(engine.os, "execvp", side_effect=SystemExit(37)) as execute:
            with self.assertRaises(SystemExit) as exited:
                self.call_main(["run", "cpi", "--", *native])
        self.assertEqual(exited.exception.code, 37)
        execute.assert_called_once_with("Rscript", [
            "Rscript", str(self.root / "scientific" / engine.SCRIPT_PATHS["cpi"]), *native,
        ])

    def test_missing_rscript_produces_a_clear_failure(self):
        with patch.object(engine.os, "execvp", side_effect=FileNotFoundError("Rscript")):
            code, _, errors = self.call_main(["run", "cpi"])
        self.assertEqual(code, 2)
        self.assertIn("Rscript", errors)

    def test_unknown_workflow_is_rejected_before_execution(self):
        with patch.object(engine.os, "execvp") as execute:
            with self.assertRaises(SystemExit) as exited:
                self.call_main(["run", "unknown"])
        self.assertEqual(exited.exception.code, 2)
        execute.assert_not_called()

    def test_bundle_location_does_not_depend_on_working_directory_or_pythonpath(self):
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(self.root / "nonexistent host project")
        result = subprocess.run(
            [sys.executable, str(self.root / "engine" / "main.py"), "describe", "--json"],
            cwd=self.root / "engine", env=environment, capture_output=True, text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["interface"], "native-r-v1")

    def test_missing_bundled_preparation_module_does_not_fall_back_to_host(self):
        (self.root / "lib" / "newpat_scientific" / "contamination.py").unlink()
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(PROJECT_ROOT / "src")
        result = subprocess.run(
            [sys.executable, str(self.root / "engine" / "main.py"), "describe", "--json"],
            cwd=self.root, env=environment, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("Cannot read preparation module: contamination.py", result.stderr)

    @unittest.skipIf(os.name == "nt", "POSIX fixture exercises the in-image preparation entry point.")
    def test_relocated_execute_prepares_inputs_and_preserves_r_exit_code(self):
        inputs = self.root / "selected"
        inputs.mkdir()
        panel = inputs / "panel.txt"
        panel.write_text("pos2\tchr\tpos1\n101\tchr1\t100\n", encoding="utf-8")
        sample = inputs / "sample.tsv"
        sample.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\n"
                          "chr1\t100\t101\tAA\tCC\t95\t5\t0\n", encoding="utf-8")
        results = self.root / "results"
        (results / "work").mkdir(parents=True)
        (results / "output").mkdir()
        request = results / "work" / "request.json"
        request.write_text(json.dumps({
            "schema_version": 1, "workflow": "contamination", "panel": str(panel),
            "samples": [{"path": str(sample), "name": "sample with spaces.txt"}],
            "work_dir": str(results / "work"), "out_dir": str(results / "output"),
        }), encoding="utf-8")
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_rscript = fake_bin / "Rscript"
        fake_rscript.write_text(
            "#!/bin/sh\n"
            '[ "$#" -eq 5 ] || exit 99\n'
            '[ -f "$2" ] || exit 98\n'
            '[ -f "$3/sample with spaces.txt" ] || exit 97\n'
            '[ -d "$4" ] || exit 96\n'
            "exit 37\n", encoding="utf-8",
        )
        fake_rscript.chmod(0o755)
        environment = os.environ.copy()
        environment["PATH"] = str(fake_bin) + os.pathsep + environment.get("PATH", "")
        environment["PYTHONPATH"] = str(self.root / "absent application")
        result = subprocess.run(
            [sys.executable, str(self.root / "engine" / "main.py"), "execute",
             "contamination", "--request", str(request)], cwd=inputs, env=environment,
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual((results / "work/inputs/sample with spaces.txt").read_bytes(),
                         sample.read_bytes())
        self.assertIn("DNP001\tchr1\t100\t101", (results / "work/DNPpanel.txt").read_text())

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture exercises container process replacement.")
    def test_process_replacement_preserves_rscript_exit_status_and_arguments(self):
        from newpat_scientific.parallel import THREAD_LIMITS

        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_rscript = fake_bin / "Rscript"
        fake_rscript.write_text(
            "#!/bin/sh\n"
            '[ "$#" -eq 3 ] || exit 99\n'
            '[ "$2" = "argument with spaces" ] || exit 98\n'
            '[ "$3" = "literal;value" ] || exit 97\n'
            + "".join(f'[ "${name}" = "1" ] || exit 96\n' for name in THREAD_LIMITS)
            + "exit 37\n",
            encoding="utf-8",
        )
        fake_rscript.chmod(0o755)
        environment = os.environ.copy()
        environment.update({name: "8" for name in THREAD_LIMITS})
        environment["NEWPAT_EXECUTION_MODE"] = "serial"
        environment["NEWPAT_MAX_WORKERS"] = "8"
        # The native engine must use its own bundled helper when no desktop
        # installation is available on the import path.
        environment["PYTHONPATH"] = str(self.root / "absent application")
        environment["PATH"] = str(fake_bin) + os.pathsep + environment.get("PATH", "")
        result = subprocess.run(
            [sys.executable, str(self.root / "engine" / "main.py"), "run", "cpi", "--",
             "argument with spaces", "literal;value"],
            cwd=self.root, env=environment, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 37, result.stderr)

    def test_repository_scientific_manifest_matches_all_supported_workflows(self):
        metadata = engine.verify_bundle(PROJECT_ROOT)
        self.assertEqual(set(metadata["workflows"]), set(engine.SCRIPT_PATHS))

    def relocated_command(self, *arguments, extra_env=None):
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(PROJECT_ROOT / "src")
        environment.update(extra_env or {})
        return subprocess.run(
            [sys.executable, str(self.root / "engine/main.py"), *arguments],
            cwd=self.root / "engine", env=environment, capture_output=True,
            text=True, check=False, timeout=15,
        )

    def test_relocated_catalog_matches_sources_without_desktop_or_checkout(self):
        self.assertFalse((self.root / "src").exists())
        self.assertFalse((self.root / "lib/newpat").exists())
        result = self.relocated_command("catalog", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = json.loads(result.stdout)
        self.assertEqual(catalog["interface"], "scientific-catalog-v1")
        self.assertEqual(set(catalog["workflows"]), set(engine.SCRIPT_PATHS))
        for workflow, relative in engine.SCRIPT_PATHS.items():
            self.assertEqual(
                catalog["workflows"][workflow]["source"]["sha256"],
                hashlib.sha256((self.root / "scientific" / relative).read_bytes()).hexdigest(),
            )
        selected = self.relocated_command("catalog", "cpi", "--json")
        self.assertEqual(selected.returncode, 0, selected.stderr)
        self.assertEqual(set(json.loads(selected.stdout)["workflows"]), {"cpi"})

    def test_catalog_json_preserves_unicode_on_an_ascii_output_stream(self):
        result = self.relocated_command("catalog", "--json",
                                        extra_env={"PYTHONIOENCODING": "ascii"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.isascii())
        expected = {
            workflow: json.loads((self.root / "lib/newpat_scientific/catalog_data" /
                                  f"{workflow}.json").read_text(encoding="utf-8"))
            for workflow in engine.SCRIPT_PATHS
        }
        self.assertFalse(json.dumps(expected, ensure_ascii=False).isascii())
        self.assertEqual(json.loads(result.stdout)["workflows"], expected)

    def test_missing_catalog_never_falls_back_to_checkout(self):
        path = self.root / "lib/newpat_scientific/catalog_data/cpi.json"
        path.unlink()
        result = self.relocated_command("catalog", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("cpi.json", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_catalog_rejects_changed_source_even_with_updated_scientific_manifest(self):
        relative = engine.SCRIPT_PATHS["cpi"]
        source = self.root / "scientific" / relative
        source.write_bytes(source.read_bytes() + b"\n# Changed after the catalog review.\n")
        lines = [
            f"{hashlib.sha256((self.root / 'scientific' / path).read_bytes()).hexdigest()}  {path}\n"
            for path in engine.SCRIPT_PATHS.values()
        ]
        self.manifest.write_text("".join(lines), encoding="utf-8")
        result = self.relocated_command("catalog", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_relocated_plan_validation_does_not_create_outputs_or_require_input_files(self):
        plan = {
            "schema_version": 1,
            "samples": [{"id": "sample_a", "kind": "bam", "path": "/absent/sample_a.bam"}],
            "steps": [{"id": "dnp", "workflow": "dnp-call", "inputs": {
                "samples": ["sample_a"], "reference": "/absent/reference.fa",
                "panel": "/absent/dnp.tsv",
            }, "parameters": {"parallel": False}}],
        }
        plan_file = self.root / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        before = {path.relative_to(self.root) for path in self.root.rglob("*")}
        result = self.relocated_command("validate-plan", "--plan", str(plan_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        validated = json.loads(result.stdout)
        self.assertEqual(validated["execution_order"], ["dnp"])
        self.assertEqual(validated["plan"], plan)
        # Imports may populate Python's bytecode cache, but validation creates
        # neither work directories nor scientific outputs.
        after = {path.relative_to(self.root) for path in self.root.rglob("*")
                 if "__pycache__" not in path.parts}
        self.assertEqual(after, {path for path in before if "__pycache__" not in path.parts})
        plan["steps"][0]["workflow"] = "arbitrary-command"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        invalid = self.relocated_command("validate-plan", "--plan", str(plan_file))
        self.assertEqual(invalid.returncode, 2)
        self.assertEqual(invalid.stdout, "")

    def test_execute_plan_dispatches_only_verified_bundled_scripts_and_exit_code(self):
        plan_file = self.root / "plan.json"
        document = {"schema_version": 1, "samples": [], "steps": []}
        plan_file.write_text(json.dumps(document), encoding="utf-8")
        run_dir = self.root / "new-workflow"
        report = {"status": "failed", "exit_code": 37}
        with patch("newpat_scientific.executor.execute_plan", return_value=report) as execute:
            code, output, errors = self.call_main([
                "execute-plan", "--plan", str(plan_file), "--run-dir", str(run_dir), "--json",
            ])
        self.assertEqual(code, 37, errors)
        self.assertEqual(json.loads(output), report)
        execute.assert_called_once_with(document, run_dir=run_dir, script_paths={
            name: self.root / "scientific" / engine.SCRIPT_PATHS[name]
            for name in engine.SCRIPT_PATHS
        })
        self.assertFalse(run_dir.exists())

    def test_execute_plan_default_output_is_a_short_status_and_report_location(self):
        plan_file = self.root / "plan.json"
        plan_file.write_text("{}", encoding="utf-8")
        run_dir = self.root / "new-workflow"
        with patch("newpat_scientific.executor.execute_plan", return_value={
            "status": "failed", "exit_code": 37, "error": "Scientific child failed.",
        }):
            code, output, errors = self.call_main([
                "execute-plan", "--plan", str(plan_file), "--run-dir", str(run_dir),
            ])
        self.assertEqual(code, 37)
        self.assertEqual(output.splitlines(), ["Workflow: failed", f"Report: {run_dir / 'workflow-state.json'}"])
        self.assertIn("Scientific child failed.", errors)

    def test_execute_plan_malformed_json_does_not_create_a_run(self):
        plan_file = self.root / "plan.json"
        plan_file.write_text("{not JSON}", encoding="utf-8")
        run_dir = self.root / "new-workflow"
        with patch("newpat_scientific.executor.execute_plan") as execute:
            code, output, errors = self.call_main([
                "execute-plan", "--plan", str(plan_file), "--run-dir", str(run_dir),
            ])
        self.assertEqual(code, 2)
        self.assertIn("NewPat scientific engine:", errors)
        self.assertEqual(output, "")
        execute.assert_not_called()
        self.assertFalse(run_dir.exists())

    def test_modified_source_prevents_plan_execution(self):
        source = self.root / "scientific" / engine.SCRIPT_PATHS["dnp-call"]
        source.write_bytes(source.read_bytes() + b"\n# changed\n")
        with patch("newpat_scientific.executor.execute_plan") as execute:
            code, _, errors = self.call_main([
                "execute-plan", "--plan", str(self.root / "absent-plan.json"),
                "--run-dir", str(self.root / "new-workflow"),
            ])
        self.assertEqual(code, 2)
        self.assertIn("does not match its manifest", errors)
        execute.assert_not_called()

    @unittest.skipIf(os.name == "nt", "POSIX fixture exercises the scientific image process runner.")
    def test_relocated_execute_plan_retains_real_child_failure_without_host_sources(self):
        inputs = self.root / "plan-inputs"
        inputs.mkdir()
        panel = inputs / "panel.tsv"
        panel.write_text("chr\tpos1\tpos2\nchr1\t100\t101\n", encoding="utf-8")
        sample = inputs / "sample.tsv"
        sample.write_text("chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\n"
                          "chr1\t100\t101\tAA\tCC\t95\t5\t0\n", encoding="utf-8")
        plan = {
            "schema_version": 1,
            "samples": [{"id": "sample_a", "kind": "dnp-table", "path": str(sample)}],
            "steps": [{"id": "contamination", "workflow": "contamination", "inputs": {
                "samples": [{"sample": "sample_a"}], "panel": str(panel),
            }, "parameters": {}}],
        }
        plan_file = inputs / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_rscript = fake_bin / "Rscript"
        fake_rscript.write_text("#!/bin/sh\necho retained-scientific-diagnostic\nexit 37\n", encoding="utf-8")
        fake_rscript.chmod(0o755)
        run_dir = self.root / "workflow-results"
        result = self.relocated_command(
            "execute-plan", "--plan", str(plan_file), "--run-dir", str(run_dir), "--json",
            extra_env={"PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                       "PYTHONPATH": str(self.root / "absent-desktop")},
        )
        self.assertEqual(result.returncode, 37, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["steps"][0]["status"], "failed")
        self.assertEqual(report, json.loads((run_dir / "workflow-state.json").read_text()))
        self.assertIn("retained-scientific-diagnostic", (run_dir / report["steps"][0]["log"]).read_text())
        self.assertEqual((run_dir / "steps/contamination/work/inputs/table_0001.txt").read_bytes(),
                         sample.read_bytes())
        self.assertFalse((self.root / "src").exists())
        self.assertFalse((self.root / "lib/newpat").exists())

    def cpi_request(self):
        inputs = self.root / "CPI original inputs ,= è"
        inputs.mkdir()
        samples = []
        for number, name in enumerate(("A.txt", "--FatherB.txt")):
            path = inputs / f"alias_{number:04d}.tsv"
            path.write_bytes(b"chr pos1 pos2 REF ALT N_REF N_ALT N_Other total_count\r\n"
                             b"chr1 100 101 AC GT 98 2 0 100\r\n")
            samples.append({"path": str(path), "name": name})
        panel = inputs / "panel ,=.tsv"
        panel.write_text("chr\tpos1\tpos2\nchr1\t100\t101\n", encoding="utf-8")
        popfreq = inputs / "population ,=.tsv"
        popfreq.write_text("chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\nchr1\t100\t101\t0.8\t0.2\n",
                           encoding="utf-8")
        run = self.root / "CPI run è"
        request = {
            "schema_version": 1, "workflow": "cpi", "samples": samples,
            "pairs": " A : B ", "mother_prefix": "", "father_prefix": "--Father",
            "popfreq": str(popfreq), "cutoff_mode": "named",
            "cutoffs": [{"label": "-Panel è", "path": str(panel)}], "err_const": 0.01,
            "work_dir": str(run / "work"), "out_dir": str(run / "output"),
        }
        request_file = self.root / "cpi-request.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        return request_file, request

    def test_settings_normalization_resolves_auto_marker_and_preserves_requested_object(self):
        _file, request = self.cpi_request()
        request["marker_type"] = "auto"
        before = json.dumps(request, sort_keys=True)
        normalized = engine.normalize_request_settings(request, "cpi")
        self.assertEqual(normalized["marker_type"], "DNP")
        self.assertEqual(normalized["scientific_settings"]["err_const_dnp"], 0.01)
        self.assertEqual(normalized["scientific_settings"]["err_const_snp"], 0.001)
        self.assertEqual(json.dumps(request, sort_keys=True), before)
        self.assertFalse(Path(request["work_dir"]).exists())
        for invalid in ({}, [], {"workflow": "cpin"}, {**request, "workflow": "snp-call"}):
            with self.subTest(request=invalid), self.assertRaises(engine.BundleError):
                engine.normalize_request_settings(invalid, "cpi")

    def cpi_tools(self):
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        executable = fake_bin / "Rscript"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import argparse, json, os, sys\nfrom pathlib import Path\n"
            "parser = argparse.ArgumentParser()\n"
            "for key in ('pileup_dir','out_dir','pairs','mother_prefix','father_prefix','popfreq','err_const','min_fetal_reads','cutoff_map'):\n"
            "    parser.add_argument('--' + key, required=True)\n"
            "args = parser.parse_args(sys.argv[2:])\n"
            "samples = {p.name: p.read_bytes().hex() for p in Path(args.pileup_dir).iterdir()}\n"
            "Path(os.environ['CPI_TEST_EVENTS']).write_text(json.dumps({\n"
            "    'argv': sys.argv, 'args': vars(args), 'samples': samples,\n"
            "    'output': Path(args.out_dir).is_dir(),\n"
            "    'panel': Path(args.cutoff_map.split('=', 1)[1]).read_text(),\n"
            "}))\n"
            "sys.exit(37)\n", encoding="utf-8",
        )
        executable.chmod(0o755)
        environment = os.environ.copy()
        environment["PATH"] = str(fake_bin) + os.pathsep + environment.get("PATH", "")
        environment["PYTHONPATH"] = str(self.root / "absent application")
        environment["CPI_TEST_EVENTS"] = str(self.root / "cpi-events.json")
        return environment

    @unittest.skipIf(os.name == "nt", "POSIX fixture exercises the Linux image entry point.")
    def test_relocated_cpi_stages_and_preserves_native_values_and_r_exit(self):
        request_file, request = self.cpi_request()
        environment = self.cpi_tools()
        result = subprocess.run(
            [sys.executable, str(self.root / "engine/main.py"), "execute", "cpi",
             "--request", str(request_file)], cwd=self.root / "engine", env=environment,
            capture_output=True, text=True, check=False, timeout=10,
        )
        self.assertEqual(result.returncode, 37, result.stderr)
        event = json.loads(Path(environment["CPI_TEST_EVENTS"]).read_text())
        self.assertEqual(event["argv"][1], str(self.root / "scientific" / engine.SCRIPT_PATHS["cpi"]))
        self.assertEqual(event["args"], {
            "pileup_dir": str(Path(request["work_dir"]) / "inputs"), "out_dir": request["out_dir"],
            "pairs": "A:B", "mother_prefix": "", "father_prefix": "--Father",
            "popfreq": request["popfreq"], "err_const": "0.01", "min_fetal_reads": "2",
            "cutoff_map": f"-Panel è={Path(request['work_dir']) / 'cutoff_001.tsv'}",
        })
        self.assertEqual(event["samples"], {
            item["name"]: Path(item["path"]).read_bytes().hex() for item in request["samples"]
        })
        self.assertTrue(event["output"])
        self.assertEqual(event["panel"], "n°DNP\tchr\tpos1\tpos2\nDNP001\tchr1\t100\t101\n")

    @unittest.skipIf(os.name == "nt", "POSIX fixture exercises the Linux image entry point.")
    def test_invalid_cpi_request_prevents_r_and_native_staging(self):
        request_file, request = self.cpi_request()
        request["err_const"] = -1
        request_file.write_text(json.dumps(request), encoding="utf-8")
        environment = self.cpi_tools()
        result = subprocess.run(
            [sys.executable, str(self.root / "engine/main.py"), "execute", "cpi",
             "--request", str(request_file)], cwd=self.root, env=environment,
            capture_output=True, text=True, check=False, timeout=10,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("limite ammesso", result.stderr)
        self.assertFalse(Path(environment["CPI_TEST_EVENTS"]).exists())
        self.assertFalse(Path(request["work_dir"]).parent.exists())

    def dnp_request(self, parallel=False):
        # Container aliases are deliberately shell-safe even when the bundled
        # application, source panel and run root have arbitrary user names.
        temporary = tempfile.TemporaryDirectory(prefix="newpat_dnp_aliases_")
        self.addCleanup(temporary.cleanup)
        inputs = Path(temporary.name).resolve()
        panel = self.root / "selected panel = à.txt"
        panel.write_text("chr1 100 101 ac gt\n", encoding="utf-8")
        samples = []
        for number in range(1, 3):
            sample_id = f"sample_{number:04d}"
            bam = inputs / f"{sample_id}.bam"
            bam.write_bytes(f"BAM fixture {number}".encode())
            samples.append({"path": str(bam), "sample_id": sample_id})
        reference = inputs / "genome.fa"
        reference.write_text(">chr1\n" + "ACGT" * 50 + "\n", encoding="utf-8", newline="\n")
        Path(str(reference) + ".fai").write_text("chr1\t200\t6\t200\t201\n", encoding="utf-8")
        run = self.root / "run with spaces = à"
        request = {
            "schema_version": 1, "workflow": "dnp-call", "panel": str(panel),
            "samples": samples, "reference": str(reference), "parallel": parallel,
            "work_dir": str(run / "work"), "out_dir": str(run / "output"),
        }
        request_file = self.root / "dnp-request.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        return request_file, request

    def dnp_tools(self):
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        executable = fake_bin / "Rscript"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\nfrom pathlib import Path\n"
            "Path(os.environ['DNP_TEST_EVENTS']).write_text(json.dumps({\n"
            "    'argv': sys.argv, 'cwd': str(Path.cwd()),\n"
            "    'panel': Path('work/DNP_list.txt').read_text(),\n"
            "    'bamlist': Path('work/bamlist.txt').read_text(),\n"
            "    'output': Path('output').is_dir(),\n"
            "}))\n"
            "sys.exit(37)\n", encoding="utf-8",
        )
        executable.chmod(0o755)
        environment = os.environ.copy()
        environment["PATH"] = str(fake_bin) + os.pathsep + environment.get("PATH", "")
        environment["PYTHONPATH"] = str(self.root / "absent application")
        environment["DNP_TEST_EVENTS"] = str(self.root / "dnp-events.json")
        return environment

    @unittest.skipIf(os.name == "nt", "POSIX fixture exercises the Linux image entry point.")
    def test_relocated_dnp_uses_run_root_native_arguments_and_preserves_r_exit_code(self):
        request_file, request = self.dnp_request(parallel=True)
        environment = self.dnp_tools()
        result = subprocess.run(
            [sys.executable, str(self.root / "engine/main.py"), "execute", "dnp-call",
             "--request", str(request_file)], cwd=self.root / "engine", env=environment,
            capture_output=True, text=True, check=False, timeout=10,
        )
        self.assertEqual(result.returncode, 37, result.stderr)
        event = json.loads(Path(environment["DNP_TEST_EVENTS"]).read_text())
        self.assertEqual(event["cwd"], str(Path(request["work_dir"]).parent))
        self.assertEqual(event["argv"][1:], [
            str(self.root / "scientific" / engine.SCRIPT_PATHS["dnp-call"]),
            "--bamlist=work/bamlist.txt", "--DNPs=work/DNP_list.txt",
            "--out=output", f"--reference={request['reference']}", "--parallel",
        ])
        self.assertEqual(event["panel"], "chr1\t100\t101\tAC\tGT\n")
        self.assertEqual(event["bamlist"].splitlines(), [item["path"] for item in request["samples"]])
        self.assertTrue(event["output"])
        self.assertEqual(Path(request["panel"]).read_text(), "chr1 100 101 ac gt\n")

    @unittest.skipUnless(os.name == "posix", "Exercise scientific engine signals.")
    def test_both_callers_stop_inside_reference_check_before_creating_a_work_directory(self):
        from newpat_scientific import reference_index

        original = reference_index._HashedReader.readinto
        previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

        def stop(reader, buffer):
            count = original(reader, buffer)
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGTERM)
            return count

        for path, request in (self.dnp_request(), self.snp_request()):
            with self.subTest(workflow=request["workflow"]), patch.object(sys, "path", list(sys.path)), \
                    patch.object(reference_index._HashedReader, "readinto", stop), \
                    patch("newpat_scientific.executor._run_process") as runner:
                code, _, errors = self.call_main(["execute", request["workflow"], "--request", str(path)])
                self.assertEqual(code, 130, errors)
                self.assertFalse(Path(request["work_dir"]).exists())
                runner.assert_not_called()
                self.assertEqual({sig: signal.getsignal(sig) for sig in previous}, previous)

    @unittest.skipUnless(os.name == "posix", "Exercise real signal handling in the standalone engine.")
    def test_dnp_stop_after_staging_prevents_r_and_restores_the_parent(self):
        import newpat_scientific.dnp as dnp

        request_file, request = self.dnp_request()
        real_prepare = dnp.prepare_dnp
        parent = Path.cwd()
        previous = signal.getsignal(signal.SIGTERM)

        def stop(*args, **kwargs):
            prepared = real_prepare(*args, **kwargs)
            signal.raise_signal(signal.SIGTERM)
            return prepared

        with patch.object(dnp, "prepare_dnp", side_effect=stop), \
                patch("newpat_scientific.executor._run_process") as runner, \
                patch.object(sys, "path", list(sys.path)):
            code, _, errors = self.call_main(["execute", "dnp-call", "--request", str(request_file)])
        self.assertEqual(code, 143, errors)
        runner.assert_not_called()
        self.assertEqual(Path.cwd(), parent)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        work = Path(request["work_dir"])
        report = json.loads((work / "caller-coordination.json").read_bytes())
        self.assertEqual((report["status"], report["stage"], report["commands"]), ("cancelled", "preparation", []))
        self.assertFalse((work / "scientific-validation.json").exists())

    @unittest.skipUnless(os.name == "posix", "The engine runs inside the Linux image.")
    def test_standalone_dnp_has_private_scopes_even_when_called_twice_in_one_process(self):
        request_file, request = self.dnp_request()
        parent = Path.cwd()
        scratch = self.root / "scratch"
        scratch.mkdir()
        old = self.root / "prior-indexes"
        old.mkdir()
        (old / "sentinel").write_bytes(b"untouched")
        indexes = []

        def run(command, cwd, log, cancellation):
            self.assertEqual(Path.cwd(), parent)
            self.assertEqual(cwd, Path(request["work_dir"]).parent)
            private = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
            self.assertNotEqual(private, old)
            self.assertEqual(list(private.iterdir()), [])
            (private / "test").write_text("private")
            indexes.append(private)
            Path(os.environ["NEWPAT_DNP_SCRATCH"], "partial").touch()
            return 37

        with patch.dict(os.environ, NEWPAT_INPUT_INDEX_DIR=str(old), NEWPAT_SCRATCH_ROOT=str(scratch)), \
                patch("newpat_scientific.executor._run_process", side_effect=run), \
                patch.object(sys, "path", list(sys.path)):
            for name in ("first", "second"):
                run_dir = self.root / name
                request.update(work_dir=str(run_dir / "work"), out_dir=str(run_dir / "output"))
                request_file.write_text(json.dumps(request))
                code, _, errors = self.call_main(["execute", "dnp-call", "--request", str(request_file)])
                self.assertEqual(code, 37, errors)
                report = json.loads((run_dir / "work/caller-coordination.json").read_bytes())
                self.assertEqual((report["status"], report["exit_code"], report["stage"]), ("failed", 37, "r-execution"))
                self.assertEqual(list(scratch.iterdir()), [])
                self.assertEqual(os.environ["NEWPAT_INPUT_INDEX_DIR"], str(old))
                self.assertEqual(Path.cwd(), parent)
        self.assertEqual(len(set(indexes)), 2)
        self.assertEqual((old / "sentinel").read_bytes(), b"untouched")

    @unittest.skipIf(os.name == "nt", "POSIX fixture exercises the Linux image entry point.")
    def test_invalid_dnp_request_prevents_r_and_native_staging(self):
        request_file, request = self.dnp_request()
        request["parallel"] = "false"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        environment = self.dnp_tools()
        result = subprocess.run(
            [sys.executable, str(self.root / "engine/main.py"), "execute", "dnp-call",
             "--request", str(request_file)], cwd=self.root, env=environment,
            capture_output=True, text=True, check=False, timeout=10,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("booleana", result.stderr)
        self.assertFalse(Path(environment["DNP_TEST_EVENTS"]).exists())
        self.assertFalse(Path(request["work_dir"]).parent.exists())

    def snp_request(self, mode="bam"):
        inputs = self.root / "selected SNP inputs"
        inputs.mkdir()
        panel = inputs / "panel.tsv"
        panel.write_text("pos\tref\talt\nchr1:100\tA\tC\n", encoding="utf-8")
        bam = inputs / "sample.bam"
        bam.write_bytes(b"samtools fixture")
        reference = inputs / "genome.fa"
        reference.write_text(">chr1\n" + "A" * 200 + "\n", encoding="utf-8", newline="\n")
        Path(str(reference) + ".fai").write_text("chr1\t200\t6\t200\t201\n", encoding="utf-8")
        pileup = inputs / "pileup.txt"
        pileup.write_text("chr1\t100\tA\t1\t.\tI\tread1\n", encoding="utf-8")
        request = {
            "schema_version": 1, "workflow": "snp-call", "mode": mode,
            "panel": str(panel), "bam": str(bam) if mode == "bam" else None,
            "reference": str(reference) if mode == "bam" else None,
            "pileup": str(pileup) if mode == "pileup" else None,
            "work_dir": str(self.root / "snp-results/work"),
            "out_dir": str(self.root / "snp-results/output"),
        }
        request_file = self.root / "snp-request.json"
        request_file.write_text(json.dumps(request), encoding="utf-8")
        return request_file, request

    def snp_tools(self, samtools_body, r_body="sys.exit(37)\n"):
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        header = (
            f"#!{sys.executable}\n"
            "import json, os, sys\nfrom pathlib import Path\n"
            "with Path(os.environ['SNP_TEST_EVENTS']).open('a') as log:\n"
            "    log.write(json.dumps(sys.argv) + '\\n')\n"
        )
        samtools_header = (
            "if sys.argv[1] == 'index':\n"
            "    Path(sys.argv[sys.argv.index('-o') + 1]).write_bytes(b'BAI')\n"
            "    sys.exit(0)\n"
            "if sys.argv[1] == 'view':\n"
            "    Path(sys.argv[sys.argv.index('-o') + 1]).write_text('@SQ\\tSN:chr1\\tLN:200\\n')\n"
            "    sys.exit(0)\n"
        )
        for name, body in (("samtools", samtools_header + samtools_body), ("Rscript", r_body)):
            executable = fake_bin / name
            executable.write_text(header + body, encoding="utf-8")
            executable.chmod(0o755)
        environment = os.environ.copy()
        environment["PATH"] = str(fake_bin) + os.pathsep + environment.get("PATH", "")
        environment["PYTHONPATH"] = str(self.root / "absent application")
        environment["SNP_TEST_EVENTS"] = str(self.root / "events.jsonl")
        return environment

    def run_snp_request(self, request_file, environment):
        return subprocess.run(
            [sys.executable, str(self.root / "engine/main.py"), "execute", "snp-call",
             "--request", str(request_file)], cwd=self.root, env=environment,
            capture_output=True, text=True, check=False, timeout=10,
        )

    def snp_events(self):
        path = self.root / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_relocated_snp_plan_preserves_preparation_and_r_failure_without_host_sources(self):
        _, request = self.snp_request()
        plan = {"schema_version": 1, "samples": [
            {"id": "selected", "kind": "bam", "path": request["bam"]},
        ], "steps": [
            {"id": identifier, "workflow": "snp-call", "inputs": {
                "sample": "selected", "reference": request["reference"], "panel": request["panel"],
            }, "parameters": {"mode": "bam"}}
            for identifier in ("first", "later")
        ]}
        plan_file = self.root / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        environment = self.snp_tools(
            "Path(sys.argv[sys.argv.index('-o') + 1]).write_text('chr1\\t100\\tA\\t1\\t.\\tI\\tread1\\n')\n"
        )
        run = self.root / "plan-run"
        environment["NEWPAT_EXECUTION_MODE"] = "serial"
        result = self.relocated_command("execute-plan", "--plan", str(plan_file),
                                        "--run-dir", str(run), "--json", extra_env=environment)
        self.assertEqual(result.returncode, 37, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state["status"], "failed")
        self.assertEqual([step["status"] for step in state["steps"]], ["failed", "blocked"])
        first = state["steps"][0]
        self.assertEqual(first["preparation_exit_code"], 0)
        self.assertEqual(first["exit_code"], 37)
        self.assertEqual(first["sample_mapping"], {"sample": "selected", "mode": "bam", "path": request["bam"]})
        self.assertEqual([Path(command[0]).name for command in self.snp_events()],
                         ["samtools", "samtools", "samtools", "Rscript"])
        self.assertEqual(self.snp_events()[3][1], str(self.root / "scientific" / engine.SCRIPT_PATHS["snp-call"]))
        self.assertEqual({item["kind"] for item in first["preparation_artifacts"]}, {"regions-bed", "pileup"})
        for artifact in first["preparation_artifacts"]:
            self.assertEqual(artifact["sha256"], hashlib.sha256((run / artifact["path"]).read_bytes()).hexdigest())
        self.assertFalse((run / "steps/later").exists())

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_relocated_snp_bam_executes_samtools_then_r_with_original_options(self):
        request_file, request = self.snp_request()
        environment = self.snp_tools(
            "Path(sys.argv[sys.argv.index('-o') + 1]).write_text('chr1\\t100\\tA\\t1\\t.\\tI\\tread1\\n')\n"
        )
        result = self.run_snp_request(request_file, environment)
        self.assertEqual(result.returncode, 37, result.stderr)
        commands = self.snp_events()
        self.assertEqual([Path(command[0]).name for command in commands], ["samtools", "samtools", "samtools", "Rscript"])
        self.assertEqual(commands[0][1:5], ["view", "--no-PG", "-H", "-o"])
        self.assertEqual(commands[0][-1], request["bam"])
        self.assertEqual(commands[1][1:4], ["index", "-b", "-o"])
        self.assertEqual(commands[1][-1], request["bam"])
        self.assertEqual(commands[2][1:], [
            "mpileup", "-f", request["reference"], "-l", request["work_dir"] + "/snp_regions.bed",
            "--output-QNAME", "-d", "0", "--ff", "3844", "--no-output-ins", "--no-output-del", "--no-output-ends",
            "-o", request["work_dir"] + "/pileup.txt", request["bam"],
        ])
        self.assertEqual(commands[3][1:], [
            str(self.root / "scientific" / engine.SCRIPT_PATHS["snp-call"]),
            "--pileup", request["work_dir"] + "/pileup.txt", "--snplist", request["work_dir"] + "/SNPpanel.tsv",
            "--out", request["out_dir"] + "/SNPcall_output.txt",
        ])
        self.assertEqual(Path(request["work_dir"], "snp_regions.bed").read_text(), "chr1\t98\t101\n")

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_snp_existing_pileup_skips_samtools(self):
        request_file, request = self.snp_request(mode="pileup")
        result = self.run_snp_request(request_file, self.snp_tools("sys.exit(99)\n"))
        self.assertEqual(result.returncode, 37, result.stderr)
        commands = self.snp_events()
        self.assertEqual([Path(command[0]).name for command in commands], ["Rscript"])
        self.assertEqual(commands[0][commands[0].index("--pileup") + 1], request["pileup"])
        self.assertEqual({p.name for p in Path(request["work_dir"]).iterdir()}, {"SNPpanel.tsv", "input-validation.json", "parallel", "effective-scientific-settings.json", "caller-coordination.json"})

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_standalone_zero_exit_without_output_is_a_failure(self):
        request_file, request = self.snp_request(mode="pileup")
        result = self.run_snp_request(request_file, self.snp_tools("sys.exit(99)\n", "sys.exit(0)\n"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("execution.output", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(Path(request["work_dir"], "scientific-validation.json").exists())

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_standalone_validated_output_has_hash_and_retained_nonfinite_warning(self):
        request_file, request = self.snp_request(mode="pileup")
        result = self.run_snp_request(request_file, self.snp_tools("sys.exit(99)\n",
            "import csv\n" + inspect.getsource(write_snp_auxiliary) + "\n" +
            "Path(sys.argv[sys.argv.index('--out') + 1]).write_text("
            "'chr\\tpos\\tREF\\tALT\\tN_REF\\tN_ALT\\tN_Other\\ttotal_count\\tratio\\tGL0\\tGL1\\tGL2\\tGT\\treads_discarded_for_indels\\tratio_reads_discarded_for_indels\\tcombined_bases\\tcombined_counts\\n'"
            "'chr1\\t100\\tA\\tC\\t1\\t0\\t0\\t1\\tInf\\t-0.0001\\t-0.6931\\t-9.21\\t0/0\\t0\\t0\\tA\\t1\\n')\n"
            "write_snp_auxiliary(Path(sys.argv[sys.argv.index('--out') + 1]).parent)\n"))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(Path(request["work_dir"], "scientific-validation.json").read_text())
        self.assertEqual(report["status"], "validated")
        self.assertEqual(report["quality_warnings"][0]["code"], "output.nonfinite")
        self.assertEqual(report["quality_warnings"][0]["value"], "Inf")
        actual = Path(request["out_dir"], "SNPcall_output.txt")
        self.assertEqual(report["artifacts"]["snp-tables"][0]["sha256"], hashlib.sha256(actual.read_bytes()).hexdigest())
        self.assertIn("output.nonfinite", result.stderr)

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_snp_samtools_failure_preserves_exit_code_without_starting_r(self):
        request_file, request = self.snp_request()
        result = self.run_snp_request(request_file, self.snp_tools("sys.exit(17)\n"))
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertEqual([c[1] for c in self.snp_events()], ["view", "index", "mpileup"])
        self.assertTrue(Path(request["work_dir"], "snp_regions.bed").is_file())
        self.assertEqual(list(Path(request["out_dir"]).iterdir()), [])

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_snp_generated_pileup_must_be_valid_before_r(self):
        request_file, request = self.snp_request()
        environment = self.snp_tools(
            "Path(sys.argv[sys.argv.index('-o') + 1]).write_text('chr1\\t100\\tA\\t1\\t.\\tI\\n')\n"
        )
        result = self.run_snp_request(request_file, environment)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("7 colonne", result.stderr)
        self.assertEqual([c[1] for c in self.snp_events()], ["view", "index", "mpileup"])
        self.assertTrue(Path(request["work_dir"], "pileup.txt").is_file())
        self.assertEqual(list(Path(request["out_dir"]).iterdir()), [])

    @unittest.skipIf(os.name == "nt", "POSIX executables exercise the Linux image entry point.")
    def test_snp_missing_pileup_fails_but_empty_pileup_reaches_zero_coverage_model(self):
        request_file, request = self.snp_request()
        environment = self.snp_tools(
            "if os.environ['SNP_TEST_PILEUP_MODE'] == 'empty':\n"
            "    Path(sys.argv[sys.argv.index('-o') + 1]).write_text('')\n"
        )
        for mode in ("missing", "empty"):
            with self.subTest(mode=mode):
                case = {**request, "work_dir": str(self.root / mode / "work"),
                        "out_dir": str(self.root / mode / "output")}
                request_file.write_text(json.dumps(case), encoding="utf-8")
                environment["SNP_TEST_PILEUP_MODE"] = mode
                Path(environment["SNP_TEST_EVENTS"]).unlink(missing_ok=True)
                result = self.run_snp_request(request_file, environment)
                self.assertEqual(result.returncode, 37 if mode == "empty" else 2, result.stderr)
                self.assertEqual([Path(c[0]).name for c in self.snp_events()],
                                 ["samtools", "samtools", "samtools", "Rscript"] if mode == "empty" else ["samtools", "samtools", "samtools"])
                self.assertEqual(list(Path(case["out_dir"]).iterdir()), [])

    @unittest.skipIf(os.name == "nt", "POSIX signals exercise the Linux container supervisor.")
    def test_snp_cancellation_reaches_samtools_and_prevents_r_even_if_child_returns_zero(self):
        request_file, request = self.snp_request()
        environment = self.snp_tools(
            "import signal, time\n"
            "def stop(signum, frame):\n"
            "    Path(os.environ['SNP_TEST_EVENTS'] + '.signal').write_text(str(signum))\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, stop)\n"
            "Path(sys.argv[sys.argv.index('-o') + 1]).write_text('partial')\n"
            "Path(os.environ['SNP_TEST_EVENTS'] + '.ready').write_text('ready')\n"
            "while True: time.sleep(0.1)\n"
        )
        process = subprocess.Popen(
            [sys.executable, str(self.root / "engine/main.py"), "execute", "snp-call",
             "--request", str(request_file)], env=environment, cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            ready = Path(environment["SNP_TEST_EVENTS"] + ".ready")
            deadline = time.monotonic() + 5
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(ready.exists(), "samtools fixture did not become ready")
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 128 + signal.SIGTERM, stdout + stderr)
            report = json.loads(Path(request["work_dir"], "caller-coordination.json").read_bytes())
            self.assertEqual((report["status"], report["stage"], report["exit_code"]), ("cancelled", "pileup", 143))
            self.assertFalse(Path(request["work_dir"], "pileup.txt").exists())
            self.assertEqual(Path(environment["SNP_TEST_EVENTS"] + ".signal").read_text(), str(signal.SIGTERM))
            self.assertEqual([c[1] for c in self.snp_events()], ["view", "index", "mpileup"])
            self.assertEqual(list(Path(request["out_dir"]).iterdir()), [])
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
