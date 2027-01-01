"""Execute the bundled R scripts without importing the desktop application.

Native script invocation remains available. All workflows also
accept versioned requests prepared with the bundled shared adapters.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys


BUNDLE_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATHS = {
    "dnp-call": "vendor/DNPcall/DNPcall.R",
    "snp-call": "vendor/NEWPAT/SNPcall/SNPcall.R",
    "contamination": "vendor/NEWPAT/contamination/detect_contamination.R",
    "cpi": "vendor/NEWPAT/CPI_from_cffDNA/cfDNA_CPI_estimator.R",
    "cpin": "vendor/NEWPAT/CPI_postnatal/Postnatal_CPI.R",
    "fetal-sex": "vendor/NEWPAT/Fetal_sex/Fetal_sex.R",
}
PREPARATION_FILES = (
    "__init__.py", "checked_bai.c", "dnp_index.c", "errors.py", "chromosomes.py", "locus_review.py", "panels.py", "files.py", "contamination.py", "snp.py", "dnp.py", "cpi.py",
    "catalog.py", "plan.py", "executor.py", "desktop_scheduling.py", "outputs.py", "presentation.py", "presentation.R", "performance.py",
    "scratch.py", "reference_index.py", "overlap.py", "cpi_staging.py", "cpi_frequencies.py", "cpin_precision.py", "dnp_frequency_usage.py", "dnp_pileup.py", "dnp_blocks.R", "progress.py", "progress.R",
    "parallel.py", "parallel.R", "plots.R", "snp_summary.py", "snp_parallel.py", "caller_budget.py", "cpin.py", "fetal_sex.py", "settings.py", "settings.R", "read_identity.R", "settings_data.json",
)
CATALOG_FILES = tuple(f"catalog_data/{workflow}.json" for workflow in SCRIPT_PATHS)
WORKFLOW_INTERFACES = {
    "contamination": "contamination-v2", "snp-call": "snp-call-v3", "dnp-call": "dnp-call-v2",
    "cpi": "cpi-v5", "cpin": "cpin-v3", "fetal-sex": "fetal-sex-v4",
}


class BundleError(Exception):
    """The installed scientific bundle cannot be verified or executed."""


def preparation_root(bundle_root: Path) -> Path:
    """Select explicit in-image code, or the repository's shared source tree.

    A deployed bundle never searches PYTHONPATH for missing components. The
    source-tree mode is for development and requires the checkout marker.
    """
    if (bundle_root / "lib").exists():
        return bundle_root / "lib"
    if (bundle_root / "pyproject.toml").is_file():
        return bundle_root / "src"
    return bundle_root / "lib"


def describe_preparation(bundle_root: Path) -> dict:
    root = bundle_root.resolve()
    library = preparation_root(root)
    paths = [root / "engine" / "main.py", *(
        library / "newpat_scientific" / name for name in (*PREPARATION_FILES, *CATALOG_FILES)
    )]
    hashes = {}
    for path in paths:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise BundleError(f"Preparation module escapes its bundle: {path.name}")
        try:
            with resolved.open("rb") as source:
                hashes[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    source, "sha256"
                ).hexdigest()
        except OSError as exc:
            raise BundleError(f"Cannot read preparation module: {path.name}") from exc
    return {"interface": "workflow-preparation-v1", "file_sha256": hashes}


def verify_bundle(bundle_root: Path) -> dict:
    """Verify every expected script and describe the exact bundled source bytes."""
    scientific_root = (bundle_root / "scientific").resolve()
    manifest = scientific_root / "SHA256SUMS"
    try:
        manifest_bytes = manifest.read_bytes()
        lines = manifest_bytes.decode("utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise BundleError(f"Cannot read scientific manifest: {manifest}") from exc

    expected_hashes: dict[str, str] = {}
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]) is None:
            raise BundleError(f"Invalid scientific manifest entry at line {line_number}.")
        expected, relative_name = parts
        if relative_name in expected_hashes:
            raise BundleError(f"Duplicate scientific manifest entry: {relative_name}")
        expected_hashes[relative_name] = expected.lower()

    required = set(SCRIPT_PATHS.values())
    if set(expected_hashes) != required:
        missing = sorted(required - set(expected_hashes))
        unexpected = sorted(set(expected_hashes) - required)
        raise BundleError(
            "Scientific manifest does not match the supported workflows. "
            f"Missing: {missing}; unexpected: {unexpected}."
        )

    workflows = {}
    for workflow, relative_name in SCRIPT_PATHS.items():
        target = (scientific_root / relative_name).resolve()
        if not target.is_relative_to(scientific_root):
            raise BundleError(f"Scientific script escapes its bundle: {relative_name}")
        try:
            with target.open("rb") as source:
                actual = hashlib.file_digest(source, "sha256").hexdigest()
        except OSError as exc:
            raise BundleError(f"Cannot read scientific script: {relative_name}") from exc
        if actual != expected_hashes[relative_name]:
            raise BundleError(f"Scientific script does not match its manifest: {relative_name}")
        workflows[workflow] = {
            "script": f"scientific/{relative_name}",
            "sha256": actual,
        }

    return {
        "schema_version": 1,
        "interface": "native-r-v1",
        "manifest": {
            "path": "scientific/SHA256SUMS",
            "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        },
        "workflows": workflows,
        "workflow_interfaces": WORKFLOW_INTERFACES.copy(),
        "manual_locus_review": "table-step-v1",
        "bam_pair_screen": "checked-bai-v1",
        "dnp_index_reader": "dnp-block-index-v1",
        "desktop_scheduling": "step-budget-v1",
        "experimental_caller_overlap": "fixed-grant-caller-overlap-v1",
        "scientific_validation": {
            "interface": "scientific-validation-v1",
            "input_workflows": list(SCRIPT_PATHS),
            "output_workflows": list(SCRIPT_PATHS),
            "snp_alleles": "uppercase-working-copy",
            "snp_model": "SNPcall-2.0",
            "snp_output_columns": 17,
            "snp_panel_formats": ["chr-pos-ref-alt", "legacy-chr:pos-ref-alt", "headerless-Y-chr-pos-ref-alt",
                                  "headerless-chr-pos-ref-alt", "headerless-chr:pos-ref-alt"],
        },
        "plan_execution": {
            "interface": "workflow-plan-execution-v2",
            "schema_version": 1,
            "workflows": list(SCRIPT_PATHS),
            "scheduling": "dependency-order-with-bounded-independent-snp",
            "resume": False,
        },
        "scientific_settings": {"interface": "scientific-settings-v1", "workflows": list(SCRIPT_PATHS),
                                "effective_file": "work/effective-scientific-settings.json"},
        "workflow-plan-all": {"interface": "workflow-plan-execution-v2", "workflows": list(SCRIPT_PATHS)},
        "progress": {
            "interface": "newpat-progress-v1", "schema_version": 1,
            "independent_of_diagnostics": True, "transport": "per-process-jsonl",
        },
        "parallel_execution": {
            "interface": "newpat-parallel-v1", "schema_version": 1,
            "workflows": [name for name in SCRIPT_PATHS if name != "fetal-sex"], "default_mode": "auto",
            "modes": ["auto", "serial"], "max_workers": True, "dnp_phase_worker_limits": True,
            "budget_scope": "one scientific analysis; nested pools disabled",
            "memory_budget": "conservative estimate; not a hard memory guarantee",
            "diagnostics": "work/parallel/*.jsonl",
        },
        "performance_diagnostics": {
            "interface": "performance-diagnostics-v1", "schema_version": 1,
            "interval_seconds": 1.0, "sources": ["linux-cgroup", "linux-proc"],
            "scientific_sources_modified": False,
        },
        "preparation": describe_preparation(bundle_root),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="newpat-scientific",
        description="Verify and execute the R scripts bundled with the NewPat image.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    describe = commands.add_parser("describe", help="Describe the verified scientific bundle.")
    describe.add_argument("--json", action="store_true", help="Write machine-readable metadata.")
    commands.add_parser("verify", help="Verify the bundled scientific source manifest.")
    catalog = commands.add_parser("catalog", help="Read the source-verified scientific catalog.")
    catalog.add_argument("workflow", nargs="?", choices=SCRIPT_PATHS)
    catalog.add_argument("--json", action="store_true", help="Write machine-readable catalog (default).")
    plan = commands.add_parser(
        "validate-plan", help="Validate a workflow plan without executing analyses or reading inputs.",
    )
    plan.add_argument("--plan", type=Path, required=True, help="JSON workflow plan with container paths.")
    execute_plan = commands.add_parser(
        "execute-plan", help="Execute supported workflow steps and preserve per-step status/results.",
    )
    execute_plan.add_argument("--plan", type=Path, required=True, help="JSON plan with container paths.")
    execute_plan.add_argument("--run-dir", type=Path, required=True, help="New workflow run directory.")
    execute_plan.add_argument("--json", action="store_true", help="Write the complete machine-readable execution report.")
    run = commands.add_parser("run", help="Run a bundled workflow with its native R arguments.")
    run.add_argument("workflow", choices=SCRIPT_PATHS)
    run.add_argument(
        "script_arguments", nargs=argparse.REMAINDER,
        help="Native R arguments, normally preceded by --; no desktop input adaptation.",
    )
    execute = commands.add_parser("execute", help="Prepare and run a bundled workflow request.")
    execute.add_argument("workflow", choices=WORKFLOW_INTERFACES)
    execute.add_argument("--request", type=Path, required=True, help="JSON request with container paths.")
    return parser


def run_preparation(command: list[str], *, finish_scan=None) -> int:
    """Run samtools with inherited output and forward container stop signals.

    Python is PID 1 until it replaces itself with R. Explicit handlers ensure
    cancellation also reaches samtools; R is never started after cancellation,
    even when the child catches the signal and returns success.
    """
    child = None
    received_signal = None

    def forward(signum, _frame):
        nonlocal received_signal
        received_signal = signum
        if child is not None and child.poll() is None:
            try:
                child.send_signal(signum)
            except ProcessLookupError:
                pass

    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        for signum in previous:
            signal.signal(signum, forward)
        print("$ " + shlex.join(command), flush=True)
        child = subprocess.Popen(command)
        if received_signal is not None:
            forward(received_signal, None)
        returncode = child.wait()
        if finish_scan is not None:
            finish_scan(child, cancelled=received_signal is not None)
        if received_signal is not None:
            return 128 + received_signal
        return returncode if returncode >= 0 else 128 - returncode
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def normalize_request_settings(request: dict, workflow: str | None = None) -> dict:
    """Resolve effective settings before creating a work directory."""
    from newpat_scientific.errors import ValidationError
    from newpat_scientific.files import detect_marker_type
    from newpat_scientific.settings import normalize_settings

    try:
        if not isinstance(request, dict) or request.get("workflow") not in SCRIPT_PATHS:
            raise ValidationError("Invalid scientific request workflow.")
        request = dict(request)
        if workflow is not None and request["workflow"] != workflow:
            raise ValidationError("Request workflow differs from the selected module.")
        if not isinstance(request.get("work_dir"), str) or not Path(request["work_dir"]).is_absolute():
            raise ValidationError("The scientific working directory must be an absolute path.")
        workflow = request["workflow"]
        if workflow in {"cpi", "cpin", "contamination"} and request.get("marker_type") in (None, "auto"):
            source = request["popfreq"] if workflow in {"cpi", "cpin"} else request["samples"][0]["path"]
            request["marker_type"] = detect_marker_type(Path(source))
        overrides = normalize_settings(workflow, request.get("scientific_settings"))
        if workflow == "cpi" and request.get("err_const") is not None:
            overrides[f"err_const_{request['marker_type'].lower()}"] = request["err_const"]
        request["scientific_settings"] = normalize_settings(workflow, overrides)
        return request
    except (ValidationError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise BundleError(f"Invalid scientific request: {exc}") from exc


def run_validated_request(request: dict, script: Path, native_arguments: list[str]) -> int:
    """Supervise unchanged R and validate the same outputs as a plan step."""
    from newpat_scientific.executor import _Cancellation, _run_process, _atomic_json
    from newpat_scientific.outputs import validate_standalone_outputs
    from newpat_scientific.presentation import prepare_presentation, finish_presentation
    from newpat_scientific.progress import observed_phase as phase
    from newpat_scientific.scratch import dnp_environment
    from newpat_scientific.parallel import execution_environment
    from newpat_scientific.settings import normalize_settings, settings_context

    request = normalize_request_settings(request)
    cancellation = _Cancellation()
    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        for signum in previous:
            signal.signal(signum, cancellation.receive)
        with phase("presentation-preparation", workflow=request["workflow"]):
            command = prepare_presentation(request, script, native_arguments)
        with settings_context(request["workflow"], request["scientific_settings"], Path(request["work_dir"])), \
                dnp_environment(request["workflow"], Path(request["work_dir"])), \
                execution_environment(Path(request["work_dir"])), \
                phase("r-execution", workflow=request["workflow"]) as progress_state:
            code = _run_process(command, Path.cwd(), None, cancellation)
            if cancellation.signum is not None:
                progress_state["outcome"] = "cancelled"
            elif code:
                progress_state["outcome"] = "failed"
        if code or cancellation.signum is not None:
            return cancellation.exit_code if cancellation.signum is not None else code
        with phase("output-validation", workflow=request["workflow"]) as validation_state:
            if request["workflow"] == "fetal-sex":
                from newpat_scientific.fetal_sex import publish_outputs
                publish_outputs(request)
            elif request["workflow"] == "cpi":
                from newpat_scientific.cpi import publish_cpi_summary
                publish_cpi_summary(request)
            artifacts = validate_standalone_outputs(request)
            if cancellation.signum is not None:
                validation_state["outcome"] = "cancelled"
                return cancellation.exit_code
        with phase("presentation-finalization", workflow=request["workflow"]) as presentation_state:
            presentation = finish_presentation(request, Path(request["out_dir"]).parent)
            if cancellation.signum is not None:
                presentation_state["outcome"] = "cancelled"
                return cancellation.exit_code
        if presentation is not None:
            artifacts["presentation"] = presentation
        report = Path(request["work_dir"]) / "scientific-validation.json"
        _atomic_json(report, {"schema_version": 1, "workflow": request["workflow"],
                              "status": "validated", "artifacts": artifacts,
                              "quality_warnings": artifacts.get("quality_warnings", []),
                              "scientific_settings": request["scientific_settings"]})
        for warning in artifacts.get("quality_warnings", []):
            print(f"NewPat output warning [{warning['code']}]: {warning}", file=sys.stderr, flush=True)
        print(f"Scientific output contract verified: {report}", flush=True)
        return 0
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    observer = None
    initial_oom_count = None
    inherited_indexes = None
    try:
        description = verify_bundle(BUNDLE_ROOT)
        if arguments.command in {"execute", "execute-plan"}:
            # Only children within a plan may inherit its private directory.
            # Standalone requests validate the FASTA before opening their own scope.
            inherited_indexes = os.environ.pop("NEWPAT_INPUT_INDEX_DIR", None)
            library = preparation_root(BUNDLE_ROOT).resolve()
            sys.path.insert(0, str(library))
            from newpat_scientific.performance import PerformanceSession, oom_kill_counter, report_oom_kills
            from newpat_scientific import progress
            from newpat_scientific.progress import observed_phase as phase
            oom_token = os.environ.get("NEWPAT_OOM_TOKEN", "")
            if re.fullmatch(r"[a-f0-9]{32}", oom_token):
                initial_oom_count = oom_kill_counter()
            observer = PerformanceSession.from_environment()
            if observer is not None:
                observer.start()
        if arguments.command == "describe":
            if arguments.json:
                print(json.dumps(description, indent=2, sort_keys=True))
            else:
                print(f"NewPat scientific interface: {description['interface']}")
                print(f"Manifest SHA-256: {description['manifest']['sha256']}")
                for workflow, source in description["workflows"].items():
                    print(f"{workflow}: {source['script']} ({source['sha256']})")
            return 0
        if arguments.command == "verify":
            print(f"Scientific bundle verified ({len(SCRIPT_PATHS)} workflows).")
            return 0

        if arguments.command in {"catalog", "validate-plan"}:
            library = preparation_root(BUNDLE_ROOT).resolve()
            sys.path.insert(0, str(library))
            from newpat_scientific.errors import ValidationError

            try:
                if arguments.command == "catalog":
                    from newpat_scientific.catalog import load_catalog
                    result = load_catalog(arguments.workflow, source_root=BUNDLE_ROOT)
                else:
                    from newpat_scientific.plan import validate_plan
                    result = validate_plan(json.loads(arguments.plan.read_text(encoding="utf-8")))
                # JSON escapes preserve every Unicode value while keeping the
                # transport independent of Windows console/pipe code pages.
                print(json.dumps(result, indent=2, sort_keys=True))
                return 0
            except (ValidationError, ValueError, UnicodeError) as exc:
                raise BundleError(str(exc)) from exc

        if arguments.command == "execute-plan":
            library = preparation_root(BUNDLE_ROOT).resolve()
            sys.path.insert(0, str(library))
            from newpat_scientific.errors import ValidationError
            from newpat_scientific.executor import execute_plan

            try:
                document = json.loads(arguments.plan.read_text(encoding="utf-8"))
                result = execute_plan(
                    document, run_dir=arguments.run_dir,
                    script_paths={
                        workflow: BUNDLE_ROOT / description["workflows"][workflow]["script"]
                        for workflow in SCRIPT_PATHS
                    },
                )
                if arguments.json:
                    print(json.dumps(result, indent=2, sort_keys=True))
                else:
                    print(f"Workflow: {result['status']}")
                    print(f"Report: {arguments.run_dir / 'workflow-state.json'}")
                    if result.get("error"):
                        print(str(result["error"]), file=sys.stderr)
                return result["exit_code"]
            except (ValidationError, ValueError, UnicodeError) as exc:
                raise BundleError(str(exc)) from exc

        if arguments.command == "execute":
            library = preparation_root(BUNDLE_ROOT).resolve()
            sys.path.insert(0, str(library))
            # All required module paths were checked above. This exact bundled
            # library precedes PYTHONPATH; the desktop package is never imported.
            from newpat_scientific.errors import ValidationError

            try:
                request = json.loads(arguments.request.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise BundleError(str(exc)) from exc
            from newpat_scientific.settings import normalize_settings, settings_context
            request = normalize_request_settings(request, arguments.workflow)
            from newpat_scientific.scratch import shared_input_indexes
            with progress.context(arguments.workflow, sample_ids=progress.request_sample_ids(request)), ExitStack() as stack:
                try:
                    with phase("preparation", workflow=arguments.workflow) as preparation_state:
                        if arguments.workflow == "contamination":
                            from newpat_scientific.contamination import prepare_contamination
                            native_arguments = prepare_contamination(request)
                        elif arguments.workflow == "fetal-sex":
                            from newpat_scientific.fetal_sex import prepare_fetal_sex
                            native_arguments = prepare_fetal_sex(request)
                        elif arguments.workflow == "cpi":
                            from newpat_scientific.cpi import prepare_cpi
                            native_arguments = prepare_cpi(request)
                        elif arguments.workflow == "cpin":
                            from newpat_scientific.cpin import prepare_cpin
                            native_arguments = prepare_cpin(request)
                        elif arguments.workflow == "dnp-call":
                            from newpat_scientific.dnp import prepare_dnp
                            prepared = prepare_dnp(request)
                            native_arguments = prepared.native_arguments
                            stack.enter_context(shared_input_indexes(prepared.working_dir))
                            os.chdir(prepared.working_dir)
                        else:
                            from newpat_scientific.files import require_snp_pileup
                            from newpat_scientific.snp import observe_direct_scan, prepare_snp
                            prepared = prepare_snp(request)
                            if prepared.preparation_command is not None:
                                stack.enter_context(shared_input_indexes(Path(request["work_dir"])))
                                def run_snp_check(command):
                                    code = run_preparation(command)
                                    if code:
                                        raise subprocess.CalledProcessError(code, command)
                                    return code

                                from newpat_scientific.dnp_pileup import Cancellation, cancellation_handlers

                                stop = Cancellation()
                                try:
                                    # Cancellation must also interrupt waits for the private index lock.
                                    with cancellation_handlers(stop):
                                        returncode, acquisition = prepared.plan_acquisition(
                                            run_snp_check, Path(request["work_dir"]),
                                            cancelled=lambda: stop.signum is not None)
                                        if stop.signum is not None:
                                            raise KeyboardInterrupt
                                except KeyboardInterrupt:
                                    if stop.signum is None:
                                        raise
                                    preparation_state["outcome"] = "cancelled"
                                    return 128 + stop.signum
                                except subprocess.CalledProcessError as exc:
                                    stage = "SNP index budget" if exc.cmd[0] == "Rscript" else f"samtools {exc.cmd[1]}"
                                    print(f"{stage} exited with code {exc.returncode}: "
                                          f"{exc.cmd[-1]}", file=sys.stderr)
                                    preparation_state["outcome"] = "failed"
                                    return exc.returncode
                                if returncode:
                                    preparation_state["outcome"] = "failed"
                                    return returncode
                                with phase("pileup", workflow=arguments.workflow) as pileup_state:
                                    returncode = run_preparation(
                                        acquisition, finish_scan=observe_direct_scan(acquisition, Path(request["work_dir"])))
                                    if returncode:
                                        pileup_state["outcome"] = "failed"
                                        preparation_state["outcome"] = "failed"
                                        return returncode
                                require_snp_pileup(prepared.generated_pileup, generated=True)
                            native_arguments = prepared.native_arguments
                except (ValidationError, ValueError) as exc:
                    raise BundleError(str(exc)) from exc
                script = BUNDLE_ROOT / description["workflows"][arguments.workflow]["script"]
                try:
                    return run_validated_request(request, script, native_arguments)
                except (ValidationError, ValueError) as exc:
                    raise BundleError(str(exc)) from exc
        else:
            native_arguments = arguments.script_arguments
            if native_arguments[:1] == ["--"]:
                native_arguments = native_arguments[1:]
        script = BUNDLE_ROOT / description["workflows"][arguments.workflow]["script"]
        library = preparation_root(BUNDLE_ROOT).resolve()
        sys.path.insert(0, str(library))
        from newpat_scientific.parallel import execution_environment

        # Replace this process so R receives the container's signals and its exit
        # code is reported directly, without an extra shell or Python supervisor.
        with execution_environment():
            os.execvp("Rscript", ["Rscript", str(script), *native_arguments])
        raise BundleError("Rscript execution unexpectedly returned.")
    except (BundleError, OSError) as exc:
        print(f"NewPat scientific engine: {exc}", file=sys.stderr)
        return 2
    finally:
        if inherited_indexes is not None:
            os.environ["NEWPAT_INPUT_INDEX_DIR"] = inherited_indexes
        if initial_oom_count is not None:
            report_oom_kills(oom_token, initial_oom_count)
        if observer is not None:
            observer.stop()


if __name__ == "__main__":
    raise SystemExit(main())
