"""Execute typed scientific plans in the image, including independent SNPcall.

The plan validator and executor share the bundled workflow contracts.
The executor never imports the desktop application,
changes R sources, copies BAMs, executes shell fragments, or resumes an old run.
"""

from __future__ import annotations

from contextlib import nullcontext, ExitStack
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from newpat_scientific.contamination import prepare_contamination
from newpat_scientific.cpi import prepare_cpi, publish_cpi_summary
from newpat_scientific.cpin import prepare_cpin
from newpat_scientific.fetal_sex import prepare_fetal_sex, publish_outputs as publish_fetal_sex_outputs, stage_calling_tables
from newpat_scientific.settings import normalize_settings, settings_context
from newpat_scientific.dnp import prepare_dnp, valid_sample_alias
from newpat_scientific.errors import PlanExecutionError, ValidationError
from newpat_scientific.files import (
    alignment_index_suffixes,
    require_contamination_input,
    require_dnp_input, require_count_input, require_file, FrequencyAlleles, require_sidecar, require_snp_pileup,
)
from newpat_scientific.panels import read_dnp_list, read_position_panel, read_regional_panel, read_snp_list, read_snp_positions
from newpat_scientific.outputs import _artifact, _collect_outputs, _cpi_bindings, _cpin_bindings
from newpat_scientific.plan import validate_plan
from newpat_scientific.locus_review import cpi_loci, filter_counts, required_regions
from newpat_scientific.snp import observe_direct_scan, prepare_snp
from newpat_scientific import progress
from newpat_scientific.progress import observed_phase as phase
from newpat_scientific.scratch import dnp_environment, shared_input_indexes
from newpat_scientific.parallel import execution_environment
from newpat_scientific.presentation import (
    step_presentation, prepare_presentation, finish_presentation, finish_plan_presentation,
)


SUPPORTED_WORKFLOWS = frozenset({"dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex"})
INTERFACE = "workflow-plan-execution-v2"
_NATIVE_PATH = re.compile(r"[A-Za-z0-9_./:-]+\Z")


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encoded(document: object) -> bytes:
    return (json.dumps(document, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _atomic_json(path: Path, document: object) -> None:
    """Replace only our own state file, after flushing its complete new value."""
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(_encoded(document))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                try:
                    os.fsync(directory)
                except OSError as exc:
                    # DrvFS and other host-backed filesystems can support file
                    # fsync/atomic rename but not directory fsync. Their power-
                    # loss durability is filesystem-specific; process readers
                    # still see a complete old or new JSON document.
                    if exc.errno not in {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
                        raise
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _preflight(document: object, run_dir: Path, script_paths: dict[str, Path]) -> tuple[dict, Path, dict]:
    report = validate_plan(document)
    plan = report["plan"]
    unsupported = sorted({step["workflow"] for step in plan["steps"]} - SUPPORTED_WORKFLOWS)
    if unsupported:
        raise PlanExecutionError("execution.workflow", "Execution is not available for: " + ", ".join(unsupported))
    requested = Path(run_dir)
    if not requested.is_absolute() or requested.is_symlink() or requested.exists():
        raise PlanExecutionError("execution.destination", "Choose a new absolute run directory; existing runs cannot be reused.")
    root = requested.resolve()
    if not root.parent.is_dir():
        raise PlanExecutionError("execution.destination", "The parent of the run directory must already exist.")

    # Resolve/read every external input before claiming a new run. Scientific
    # content validation remains in the shared adapters and unchanged R scripts.
    sources = []
    samples = {}
    for item in plan["samples"]:
        path = require_file(Path(item["path"]), "Plan sample")
        for previous_id, other in samples.items():
            if path.samefile(other):
                raise PlanExecutionError("execution.sample_identity",
                                         f"The same input file represents samples {previous_id} and {item['id']}.")
        samples[item["id"]] = path
        sources.append(path)
    scripts = {}
    for workflow in {step["workflow"] for step in plan["steps"]}:
        if workflow not in script_paths:
            raise PlanExecutionError("execution.script", f"Missing bundled script for {workflow}.")
        scripts[workflow] = require_file(Path(script_paths[workflow]), "Bundled R script")

    validated_counts = set()
    producers = {s["id"]: s for s in plan["steps"]}

    def validate_counts(reference, marker, *, frequencies=None):
        # A table can be used in several steps with different population files.
        # Compare each orientation once, even when two steps share a parent.
        population = frequencies.path if frequencies and frequencies.loci else None
        if "step" in reference:
            if population is not None:
                panel = Path(producers[reference["step"]]["inputs"]["panel"])
                key = ("caller", panel, marker, population)
                if key not in validated_counts:
                    source = require_file(panel, "CPI calling panel")
                    records = (read_dnp_list(source) if marker == "DNP"
                               else read_snp_list(source, for_bed=False))
                    frequencies.check_panel(source, records)
                    validated_counts.add(key)
            return
        source = samples[reference["sample"]]
        cpi = frequencies is not None
        key = (source, marker, cpi, population)
        if key not in validated_counts:
            require_count_input(source, marker_type=marker, cpi=cpi, frequencies=frequencies)
            validated_counts.add(key)

    for step in plan["steps"]:
        inputs = step["inputs"]
        if step["workflow"] == "fetal-sex":
            markers = step["parameters"].get("region_markers")
            if markers:
                if isinstance(inputs["autosomes"], dict):
                    for role, reference in inputs.items():
                        panel = require_file(Path(producers[reference["step"]]["inputs"]["panel"]), "Fetal Sex panel")
                        read_regional_panel(panel, markers[role], role)
                else:
                    from newpat_scientific.fetal_sex import validate_inputs
                    validate_inputs(**{role: samples[sid] for role, sid in inputs.items()},
                                    region_markers=markers, project_regions=step["parameters"].get("project_regions", False))
            continue
        if step["workflow"] in {"cpi", "cpin"}:
            marker = step["parameters"]["marker_type"]
            popfreq = require_file(Path(inputs["popfreq"]), "Population frequencies")
            frequencies = FrequencyAlleles(popfreq, marker)
            sources.append(popfreq)
            panels = ([entry["path"] for entry in inputs["cutoffs"]] if step["workflow"] == "cpi"
                      else [inputs["markers"]] if inputs["markers"] else [])
            if step["workflow"] == "cpi" and panels and any(char in str(root) for char in ",="):
                raise PlanExecutionError("execution.alias", "CPI cutoff staging requires a run path without comma or equals characters.")
            for path in panels:
                panel = require_file(Path(path), "CPI marker panel")
                records = read_position_panel(panel, marker_type=marker, region=step["parameters"].get("panel_region"))
                frequencies.check_panel(panel, records)
                sources.append(panel)
            family_key, roles = (("pairs", ("mother", "father")) if step["workflow"] == "cpi"
                                 else ("trios", ("mother", "father", "child")))
            for family in inputs[family_key]:
                for role in roles:
                    validate_counts(family[role], marker, frequencies=frequencies)
            continue
        panel = require_file(Path(inputs["panel"]), "Plan panel")
        sources.append(panel)
        if step["workflow"] == "snp-call":
            mode = step["parameters"]["mode"]
            read_snp_positions(panel, for_bed=mode == "bam", region=step["parameters"].get("panel_region"))
            sample = samples[inputs["sample"]]
            if mode == "pileup":
                require_snp_pileup(sample)
            else:
                reference = require_file(Path(inputs["reference"]), "FASTA")
                sources.extend((reference, require_sidecar(reference, ".fai", "FASTA index").resolve()))
                if reference.suffix.lower() in {".gz", ".bgz", ".bgzf"}:
                    sources.append(require_sidecar(reference, ".gzi", "FASTA BGZF index").resolve())
                for suffix in alignment_index_suffixes(sample):
                    for sidecar in (Path(str(sample) + suffix), sample.with_suffix(suffix)):
                        if sidecar.is_file():
                            sources.append(sidecar.resolve())
        elif step["workflow"] == "dnp-call":
            read_dnp_list(panel, region=step["parameters"].get("panel_region"))
            reference = require_file(Path(inputs["reference"]), "FASTA")
            if not _NATIVE_PATH.fullmatch(reference.as_posix()):
                raise PlanExecutionError("execution.alias", "DNPcall requires a safe container alias for the reference.")
            sources.extend((reference, require_sidecar(reference, ".fai", "FASTA index").resolve()))
            if reference.suffix.lower() in {".gz", ".bgz", ".bgzf"}:
                sources.append(require_sidecar(reference, ".gzi", "FASTA BGZF index").resolve())
            for number, identifier in enumerate(inputs["samples"], 1):
                path = samples[identifier]
                if (not valid_sample_alias(path, number, len(inputs["samples"])) or path.suffix not in {".bam", ".cram"}
                        or not _NATIVE_PATH.fullmatch(path.as_posix())):
                    raise PlanExecutionError(
                        "execution.alias", f"{step['id']}: sample {identifier} requires a safe mounted alias "
                        "with the expected sample number and the .bam or .cram extension.",
                    )
                for suffix in alignment_index_suffixes(path):
                    for sidecar in (Path(str(path) + suffix), path.with_suffix(suffix)):
                        if sidecar.is_file():
                            sources.append(sidecar.resolve())
        else:
            read_position_panel(panel, marker_type=step["parameters"]["marker_type"])
            for reference in inputs["samples"]:
                validate_counts(reference, step["parameters"]["marker_type"])
    if any(path.is_relative_to(root) for path in [*sources, *scripts.values()]):
        raise PlanExecutionError("execution.overlap", "Inputs and bundled scripts must be outside the new run directory.")
    return report, root, scripts


class _Cancellation:
    def __init__(self):
        self.signum = None

    def receive(self, signum, _frame):
        self.signum = signum

    @property
    def exit_code(self):
        return 128 + (self.signum or signal.SIGINT)


def _stop_process(process: subprocess.Popen, *, own_group: bool, force: bool) -> None:
    try:
        if own_group and os.name == "posix":
            # The leader can exit before the last samtools or R worker.
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        elif process.poll() is None:
            # An isolated worker belongs to a group owned by the plan. Never
            # signal its own supervisor or detach children from that group.
            if force:
                process.kill()
            else:
                process.terminate()
    except ProcessLookupError:
        pass
    except PermissionError:
        # Darwin can retain an exited group's zombies with no live recipients.
        if not own_group or sys.platform != "darwin" or process.poll() is None:
            raise


def _run_process(command: list[str], cwd: Path, log_path: Path | None, cancellation: _Cancellation,
                 *, own_group: bool = True) -> int:
    """Supervise a native command, including a stop concurrent with a clean exit."""
    if cancellation.signum is not None:
        return cancellation.exit_code
    with (log_path.open("xb") if log_path is not None else nullcontext(None)) as output:
        finish_scan = observe_direct_scan(command, cwd)
        if cancellation.signum is not None:
            return cancellation.exit_code
        process = subprocess.Popen(
            command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=own_group and os.name == "posix",
        )
        try:
            while cancellation.signum is None:
                try:
                    code = process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
                if cancellation.signum is None:
                    return code if code >= 0 else 128 - code
            _stop_process(process, own_group=own_group, force=False)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            _stop_process(process, own_group=own_group, force=True)
            process.wait()
            return cancellation.exit_code
        except BaseException:
            _stop_process(process, own_group=own_group, force=True)
            process.wait()
            raise
        finally:
            if finish_scan is not None and process.returncode is not None:
                finish_scan(process, cancelled=cancellation.signum is not None)


def _resolve_table(reference: dict, samples: dict, outputs: dict) -> Path:
    return (outputs[(reference["step"], reference["sample"])] if "step" in reference
            else Path(samples[reference["sample"]]["path"]))


def _execute_step(plan, step, record, root, scripts, samples, outputs, cancellation, run_process, persist):
    """Execute one isolated step; only the coordinator owns the global state file."""
    sample_ids = progress.step_sample_ids(step)
    aliases = ({Path(samples[identity]["path"]).stem: identity for identity in sample_ids}
               if step["workflow"] == "dnp-call" else {})
    with progress.context(step["workflow"], step_id=step["id"],
                          sample_ids=sample_ids, sample_map=aliases), ExitStack() as settings_stack:
        if cancellation.signum is not None:
            raise KeyboardInterrupt
        record["status"], record["started_utc"] = "running", _utc()
        persist()
        directory = root / "steps" / step["id"]
        directory.mkdir(parents=True, exist_ok=True)
        work, output = directory / "work", directory / "output"
        request = {"schema_version": 1, "workflow": step["workflow"],
                   "work_dir": str(work), "out_dir": str(output),
                   "scientific_settings": normalize_settings(step["workflow"], step["parameters"].get("scientific_settings"))}
        if step["workflow"] in {"contamination", "cpi", "cpin"}:
            request["marker_type"] = step["parameters"]["marker_type"]

        def activate_settings():
            settings_stack.enter_context(settings_context(step["workflow"], request["scientific_settings"], work))

        def record_request(bindings=()):
            presentation = step_presentation(plan, step, request, bindings)
            if presentation is not None:
                request["presentation"] = presentation
            _atomic_json(directory / "request.json", request)

        reviewed_identity = set()
        with phase("preparation", workflow=step["workflow"], step=step["id"]):
            if reviews := step["parameters"].get("locus_reviews"):
                # The same registered sample can be used unfiltered by another step.
                samples = samples.copy()
                inputs_dir = directory / "inputs" / "locus-review"
                inputs_dir.mkdir(parents=True)
                evidence = {}
                family_loci = cpi_loci(step)
                for sid, review in reviews.items():
                    source = Path(samples[sid]["path"])
                    sample_dir = inputs_dir / sid
                    sample_dir.mkdir()
                    target = sample_dir / source.name  # Fetal Sex derives its sample label from the basename.
                    removed = {}
                    evidence[sid] = filter_counts(source, samples[sid]["kind"][:3].upper(), review,
                                                  destination=target, required_regions=required_regions(step, sid),
                                                  family_loci=family_loci, removed_identity=removed)
                    reviewed_identity.update((sid, key[0], key[1], key[-1], *event)
                                             for key, events in removed.items() for event in events)
                    samples[sid] = {**samples[sid], "path": str(target)}
                record["locus_reviews"] = evidence
                persist()
            if step["workflow"] == "dnp-call":
                request.update({"panel": step["inputs"]["panel"],
                                "samples": [{"path": samples[identifier]["path"],
                                             "sample_id": Path(samples[identifier]["path"]).stem}
                                            for identifier in step["inputs"]["samples"]],
                                "reference": step["inputs"]["reference"], "parallel": step["parameters"]["parallel"]})
                record_request()
                prepared = prepare_dnp(request)
                activate_settings()
                native, cwd = prepared.native_arguments, prepared.working_dir
            elif step["workflow"] == "snp-call":
                mode = step["parameters"]["mode"]
                path = samples[step["inputs"]["sample"]]["path"]
                record["sample_mapping"] = {"sample": step["inputs"]["sample"], "mode": mode, "path": path}
                request.update({"mode": mode, "panel": step["inputs"]["panel"],
                                "bam": path if mode == "bam" else None,
                                "pileup": path if mode == "pileup" else None,
                                "reference": step["inputs"]["reference"]})
                record_request()
                persist()
                prepared = prepare_snp(request)
                activate_settings()
                native, cwd = prepared.native_arguments, work
                if prepared.preparation_command is not None:
                    if cancellation.signum is not None:
                        raise KeyboardInterrupt

                    def run_snp_preparation(command, log_name):
                        log_path = directory / log_name
                        record["preparation_command"] = command
                        record["preparation_log"] = log_path.relative_to(root).as_posix()
                        record["preparation_exit_code"] = None
                        persist()
                        print(f"Workflow step {step['id']}: {log_name.removesuffix('.log')} "
                              f"(log: {record['preparation_log']})", file=sys.stderr, flush=True)
                        code = (run_process(command, cwd, log_path) if run_process is not None else
                                _run_process(command, cwd, log_path, cancellation))
                        if cancellation.signum is not None:
                            raise KeyboardInterrupt
                        if type(code) is not int or code < 0:
                            raise PlanExecutionError("execution.process", "The preparation process returned an invalid exit code.")
                        record["preparation_exit_code"] = code
                        if code:
                            record["exit_code"] = code
                            raise PlanExecutionError("execution.process",
                                                     f"{step['id']} preparation exited with code {code}; see {record['preparation_log']}.")
                        return code

                    def run_snp_check(command):
                        log = "index-budget.log" if command[0] == "Rscript" else {
                            "view": "bam-header.log", "dict": "reference-md5.log", "index": "alignment-index.log",
                        }[command[1]]
                        return run_snp_preparation(command, log)

                    _, acquisition = prepared.plan_acquisition(
                        run_snp_check, work,
                        cancelled=lambda: cancellation.signum is not None)
                    with phase("pileup", workflow=step["workflow"], step=step["id"]):
                        run_snp_preparation(acquisition, "preparation.log")
                    # A zero exit from samtools does not guarantee usable data.
                    # Empty generated pileups represent zero coverage in
                    # SNPcall 2.0; malformed or missing files still fail.
                    require_snp_pileup(prepared.generated_pileup, generated=True)
                    record["preparation_artifacts"] = [
                        {"kind": kind, **_artifact(work / name, root, work)}
                        for kind, name in (("regions-bed", "snp_regions.bed"), ("pileup", "pileup.txt"))
                    ]
                    persist()
            elif step["workflow"] == "fetal-sex":
                region = step["inputs"]
                warnings, normalizations = [], []
                markers = step["parameters"].get("region_markers")
                if markers is not None:
                    request["region_markers"] = markers
                first = next(iter(region.values()))
                generated = isinstance(first, dict)
                if generated or step["parameters"].get("project_regions"):
                    table_refs = region if generated else {role: {"sample": sid} for role, sid in region.items()}
                    tables, warnings, normalizations = stage_calling_tables(
                        {role: _resolve_table(ref, samples, outputs) for role, ref in table_refs.items()},
                        directory / "calling-tables", sample=first["sample"] if generated else None, region_markers=markers)
                    request.update({role: str(path) for role, path in tables.items()})
                else:
                    request.update({role: samples[identifier]["path"] for role, identifier in region.items()})
                record["input_tables"] = region.copy()
                record_request()
                native = prepare_fetal_sex(request, caller_warnings=warnings, caller_normalizations=normalizations)
                cwd = work
                activate_settings()
            elif step["workflow"] == "contamination":
                selected = []
                for number, reference in enumerate(step["inputs"]["samples"], 1):
                    path = _resolve_table(reference, samples, outputs)
                    selected.append({"path": str(path), "name": f"table_{number:04d}.txt"})
                request["panel"] = step["inputs"]["panel"]
                request["samples"] = selected
                record_request()
                native, cwd = prepare_contamination(request), work
                activate_settings()
            elif step["workflow"] == "cpi":
                selections, pairs = _cpi_bindings(step)
                # Retain the explicit identities even when R leaves only
                # partial plots or preparation fails before any output exists.
                record["pair_mapping"] = [
                    {key: pair[key] for key in ("pair", "mother", "father", "native_pair")}
                    for pair in pairs
                ]
                request.update({
                    "samples": [{"path": str(_resolve_table(item["source"], samples, outputs)), "name": item["name"]}
                                for item in selections],
                    "pairs": ",".join(pair["native_selection"] for pair in pairs),
                    "mother_prefix": "Mother", "father_prefix": "Father",
                    "popfreq": step["inputs"]["popfreq"], "cutoffs": step["inputs"]["cutoffs"],
                    "cutoff_mode": step["parameters"]["cutoff_mode"],
                    **({"err_const": step["parameters"]["err_const"]} if "err_const" in step["parameters"] else {}),
                })
                record_request(pairs)
                persist()
                native, cwd = prepare_cpi(request), work
                activate_settings()
            else:
                selections, trios = _cpin_bindings(step)
                record["trio_mapping"] = [{key: item[key] for key in ("trio", "mother", "father", "child", "native_trio")} for item in trios]
                request.update({
                    "samples": [{"path": str(_resolve_table(item["source"], samples, outputs)), "name": item["name"]} for item in selections],
                    "trios": ",".join(item["native_selection"] for item in trios),
                    "mother_prefix": "Mother", "father_prefix": "Father", "child_prefix": "Child",
                    "popfreq": step["inputs"]["popfreq"], "markers": step["inputs"]["markers"],
                })
                record_request(trios)
                persist()
                native, cwd = prepare_cpin(request), work
                activate_settings()
        if cancellation.signum is not None:
            raise KeyboardInterrupt
        record["scientific_settings"] = _artifact(work / "effective-scientific-settings.json", root, work)
        validation_report = work / "input-validation.json"
        record["input_validation"] = _artifact(validation_report, root, work)
        record["input_warnings"] = json.loads(validation_report.read_text(encoding="utf-8"))["warnings"]
        with phase("presentation-preparation", workflow=step["workflow"], step=step["id"]):
            command = prepare_presentation(request, scripts[step["workflow"]], native)
        record["command"] = command
        persist()
        print(f"Workflow step {step['id']}: {step['workflow']} (log: {record['log']})", file=sys.stderr, flush=True)
        with dnp_environment(step["workflow"], work), \
                execution_environment(work), \
                phase("r-execution", workflow=step["workflow"], step=step["id"]) as progress_state:
            code = (run_process(command, cwd, directory / "command.log") if run_process is not None
                    else _run_process(command, cwd, directory / "command.log", cancellation))
            if cancellation.signum is not None:
                progress_state["outcome"] = "cancelled"
            elif code:
                progress_state["outcome"] = "failed"
        if cancellation.signum is not None:
            raise KeyboardInterrupt
        if type(code) is not int or code < 0:
            raise PlanExecutionError("execution.process", "The scientific process returned an invalid exit code.")
        record["exit_code"] = code
        if code:
            raise PlanExecutionError("execution.process", f"{step['id']} exited with code {code}; see {record['log']}.")
        with phase("output-validation", workflow=step["workflow"], step=step["id"]):
            if step["workflow"] == "fetal-sex":
                publish_fetal_sex_outputs(request)
            elif step["workflow"] == "cpi":
                publish_cpi_summary(request)
            artifacts = _collect_outputs(step, request, root, output, reviewed_identity=reviewed_identity)
        with phase("presentation-finalization", workflow=step["workflow"], step=step["id"]):
            presentation = finish_presentation(request, root)
        if presentation is not None:
            artifacts["presentation"] = presentation
        for warning in artifacts.get("quality_warnings", []):
            print(f"NewPat output warning [{warning['code']}]: {warning}", file=sys.stderr, flush=True)
        if cancellation.signum is not None:
            raise KeyboardInterrupt
        record.update(status="succeeded", artifacts=artifacts, finished_utc=_utc())
        if step["workflow"] in {"dnp-call", "snp-call"}:
            for artifact in artifacts["dnp-tables" if step["workflow"] == "dnp-call" else "snp-tables"]:
                outputs[(step["id"], artifact["sample"])] = root / artifact["path"]
        persist()


def execute_plan(document: object, *, run_dir: Path, script_paths: dict[str, Path], run_process=None) -> dict:
    """Run a fresh plan with bounded concurrency and return persisted status.

    ``run_process`` is an optional embedding/testing hook taking command, cwd and
    log_path; production uses a cancellable subprocess group. Unsupported plans,
    invalid external inputs and unsuitable aliases fail before creating a run.
    Once claimed, the directory remains diagnostic evidence even after failure.
    """
    with phase("plan-preflight"):
        validated, root, scripts = _preflight(document, run_dir, script_paths)
    with shared_input_indexes(root.parent):
        return _run_validated_plan(validated, root, scripts, run_process)


def _run_validated_plan(validated, root, scripts, run_process):
    plan = validated["plan"]
    samples = {sample["id"]: sample for sample in plan["samples"]}
    state = {
        "schema_version": 1, "interface": INTERFACE, "status": "running", "exit_code": None,
        "started_utc": _utc(), "finished_utc": None, "error": None,
        "plan_sha256": hashlib.sha256(_encoded(plan)).hexdigest(),
        "execution_order": validated["execution_order"],
        "steps": [{
            "id": step["id"], "workflow": step["workflow"], "status": "pending", "exit_code": None,
            "started_utc": None, "finished_utc": None, "error": None, "artifacts": {},
            "work_dir": f"steps/{step['id']}/work", "output_dir": f"steps/{step['id']}/output",
            "log": f"steps/{step['id']}/command.log", "request": f"steps/{step['id']}/request.json",
            "script_sha256": _sha256(scripts[step["workflow"]]),
        } for step in plan["steps"]],
    }
    from newpat_scientific.desktop_scheduling import DesktopStepBudget
    control = os.environ.get("NEWPAT_DESKTOP_SCHEDULER")
    scheduler = DesktopStepBudget(control, _atomic_json) if control else None
    cancellation = _Cancellation()
    previous = {}
    outputs = {}
    active = None
    # mkdir is the exclusive ownership operation; a concurrent invocation cannot
    # reuse a directory created after preflight.
    try:
        root.mkdir()
    except FileExistsError as exc:
        raise PlanExecutionError("execution.destination", "The run directory was already claimed.") from exc
    _atomic_json(root / "plan.json", plan)
    _atomic_json(root / "workflow-state.json", state)
    def step_boundary(label):
        if scheduler is not None:
            grant = scheduler.boundary(cancellation)
            if grant is not None:
                state.setdefault("desktop_resource_grants", []).append({"next_phase": label, **grant})
                _atomic_json(root / "workflow-state.json", state)

    def register_tables(records):
        for finished in records:
            kind = {"snp-call": "snp-tables", "dnp-call": "dnp-tables"}.get(finished["workflow"])
            if kind is not None and finished["status"] == "succeeded":
                for artifact in finished["artifacts"][kind]:
                    outputs[(finished["id"], artifact["sample"])] = root / artifact["path"]

    def record_cancellation():
        state.update(status="cancelled", exit_code=cancellation.exit_code,
                     error={"code": "execution.cancelled", "message": "Workflow execution was cancelled."})

    def before_publish():
        if state["status"] == "succeeded" and cancellation.signum is not None:
            record_cancellation()

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, cancellation.receive)
        from newpat_scientific.snp_parallel import execute_ready_callers, execute_independent_snp_steps
        if run_process is None and execute_ready_callers(plan, state, root, scripts, cancellation, atomic_json=_atomic_json):
            register_tables(state["steps"])
        parallel_attempted = False
        for step, record in zip(plan["steps"], state["steps"], strict=True):
            if record["status"] == "succeeded":
                continue
            if step["workflow"] == "snp-call" and not parallel_attempted and run_process is None:
                step_boundary("snp-batch")
                parallel_attempted = True
                execute_independent_snp_steps(plan, state, root, scripts, cancellation, atomic_json=_atomic_json)
                register_tables(state["steps"])
            if record["status"] == "succeeded":
                continue
            step_boundary(step["id"])
            active = record
            _execute_step(plan, step, record, root, scripts, samples, outputs,
                          cancellation, run_process,
                          lambda: _atomic_json(root / "workflow-state.json", state))
            active = None
        if cancellation.signum is not None:
            raise KeyboardInterrupt
        from newpat_scientific.snp_summary import finalize_snp_summaries
        summary_options = {"before_group": lambda: step_boundary("snp-summary")} if scheduler is not None else {}
        with phase("snp-summary"):
            try:
                state["snp_summary"] = finalize_snp_summaries(
                    plan, state, root,
                    run_process if run_process is not None else
                    lambda command, cwd, log: _run_process(command, cwd, log, cancellation),
                    **summary_options,
                )
            finally:
                # A plotter stopped by SIGTERM reports a nonzero exit too.
                if cancellation.signum is not None:
                    raise KeyboardInterrupt
        state.update(status="succeeded", exit_code=0)
    except KeyboardInterrupt:
        record_cancellation()
        if active is not None:
            active.update(status="cancelled", exit_code=state["exit_code"], error=state["error"], finished_utc=_utc())
    except (ValidationError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "execution.input" if isinstance(exc, ValidationError) else "execution.io")
        state.update(status="failed", exit_code=(active or {}).get("exit_code") or state.get("exit_code") or 2,
                     error={"code": code, "message": str(exc)})
        if active is not None:
            active.update(status="failed", exit_code=state["exit_code"], error=state["error"], finished_utc=_utc())
    except Exception as exc:
        # An unexpected preparation/embedding error is still a failed run. Do
        # not leave an apparently running or successful record behind it.
        state.update(status="failed", exit_code=2,
                     error={"code": "execution.internal", "message": f"{type(exc).__name__}: {exc}"})
        if active is not None:
            active.update(status="failed", exit_code=2, error=state["error"], finished_utc=_utc())
    finally:
        try:
            if scheduler is not None:
                scheduler.restore()
            if state["status"] in {"failed", "cancelled"}:
                for record in state["steps"]:
                    if record["status"] == "pending":
                        record.update(status="blocked", finished_utc=_utc(),
                                      error={"code": "execution.stopped", "message": "The plan stops after a failed or cancelled step."})
            if "presentation" in plan:
                try:
                    with phase("plan-presentation"):
                        state["presentation"] = finish_plan_presentation(plan, state, root, before_publish=before_publish)
                except (OSError, ValueError, ValidationError) as exc:
                    state["presentation_error"] = str(exc)
                    if state["status"] == "succeeded":
                        state.update(status="failed", exit_code=2,
                                     error={"code": "presentation.output", "message": str(exc)})
            else:
                before_publish()
            # The HTML and JSON use the same final status. Keep signal handlers
            # installed while publishing both so a late stop cannot split them.
            state["finished_utc"] = _utc()
            if os.environ.get("NEWPAT_CALLER_BENCHMARK") == "1":
                _record_caller_peak(root)
            _atomic_json(root / "workflow-state.json", state)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    return state


def _record_caller_peak(root: Path) -> None:
    """Read the cgroup high-water mark once, without starting the phase sampler."""
    from newpat_scientific.performance import cgroup_sample

    try:
        peak = cgroup_sample().get("memory_peak_bytes")
        directory = root / "parallel"
        directory.mkdir(exist_ok=True)
        _atomic_json(directory / "caller-metrics.json", {
            "scope": "engine-cgroup-at-plan-completion",
            "memory_peak_bytes": peak if type(peak) is int and peak > 0 else None,
        })
    except (OSError, ValueError):
        # Optional performance evidence must not change the scientific outcome.
        pass
