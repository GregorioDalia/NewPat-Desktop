"""Check the capabilities and source identities declared by a NewPat image.

The desktop and the macOS installer use the same read-only checks. All images
describe the complete source inventory. Only the requested module interfaces
and, for a plan, its coordinator have to match the selected execution.
"""
from __future__ import annotations

import re
from typing import Any

from newpat.errors import RuntimeExecutionError


BUNDLED_WORKFLOW_INTERFACES = {
    "dnp-call": "dnp-call-v2",
    "contamination": "contamination-v2",
    "snp-call": "snp-call-v3",
    "cpi": "cpi-v5",
    "cpin": "cpin-v3",
    "fetal-sex": "fetal-sex-v4",
}
BUNDLED_WORKFLOW_LABELS = {
    "contamination": "Contamination", "dnp-call": "DNPcall", "snp-call": "SNPcall", "cpi": "CPI prenatale",
    "cpin": "CPI postnatale", "fetal-sex": "Sesso fetale",
    "workflow-plan-all": "Workflow di analisi",
    "workflow-plan": "Workflow automatico",
    "workflow-plan-cpi": "Workflow automatico con CPI",
    "workflow-plan-snp": "Workflow SNPcall su piu' campioni",
    "workflow-plan-with-snp": "Workflow automatico con SNPcall",
}
PLAN_EXECUTION_INTERFACE = "workflow-plan-execution-v2"
CALLER_OVERLAP_INTERFACE = "fixed-grant-caller-overlap-v1"
PLAN_WORKFLOWS = {
    "workflow-plan-all": tuple(BUNDLED_WORKFLOW_INTERFACES),
    "workflow-plan": ("dnp-call", "contamination"),
    "workflow-plan-cpi": ("dnp-call", "contamination", "cpi"),
    "workflow-plan-snp": ("snp-call",),
    "workflow-plan-with-snp": ("dnp-call", "contamination", "cpi", "snp-call"),
}


_MODULES = frozenset(BUNDLED_WORKFLOW_INTERFACES)
_LIBRARY = "lib/newpat_scientific/"
_PREPARATION_FILES = frozenset({
    "__init__.py", "errors.py", "panels.py", "files.py", "contamination.py", "fetal_sex.py",
    "snp.py", "dnp.py", "cpi.py", "cpin.py", "settings.py", "settings.R", "read_identity.R", "settings_data.json",
    "outputs.py", "presentation.py", "presentation.R", "parallel.py", "parallel.R", "plots.R",
    "snp_summary.py", "snp_parallel.py", "reference_index.py", "overlap.py", "cpi_staging.py", "cpi_frequencies.py", "cpin_precision.py", "dnp_frequency_usage.py",
})
_OPTIONAL_FILES = (
    # Older images can still declare this module. Validate their inventory
    # without enabling index transfer between experiments.
    ("experimental_index_reuse", "session-bai-v1", "index_reuse.py"),
    ("manual_locus_review", "table-step-v1", "locus_review.py"),
    ("dnp_index_reader", "dnp-block-index-v1", "dnp_index.c"),
    ("alignment_indexes", "verified-bai-v1", "bai.py"),
    ("bam_pair_screen", "checked-bai-v1", "checked_bai.c"),
    ("caller_coordination", "caller-coordination-v1", "coordination.py"),
    ("desktop_scheduling", "step-budget-v1", "desktop_scheduling.py"),
    ("experimental_caller_overlap", CALLER_OVERLAP_INTERFACE, "caller_budget.py"),
)
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _has_digest(value: Any) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _relative_path(value: Any, prefix: str) -> bool:
    return (isinstance(value, str) and value.startswith(prefix) and "\\" not in value
            and all(part not in ("", ".", "..") for part in value.split("/")))


def _version_one(section: Any, interface: str) -> bool:
    return (isinstance(section, dict) and section.get("interface") == interface
            and type(section.get("schema_version")) is int and section["schema_version"] == 1)


def _valid_sources(manifest: Any, workflows: Any) -> bool:
    return (
        isinstance(manifest, dict) and manifest.get("path") == "scientific/SHA256SUMS"
        and _has_digest(manifest.get("sha256"))
        and isinstance(workflows, dict) and workflows.keys() == _MODULES
        and all(isinstance(source, dict) and _relative_path(source.get("script"), "scientific/")
                and _has_digest(source.get("sha256")) for source in workflows.values())
    )


def _valid_preparation(description: dict, workflow: str | None) -> bool:
    preparation = description.get("preparation")
    if not isinstance(preparation, dict) or preparation.get("interface") != "workflow-preparation-v1":
        return False
    files = preparation.get("file_sha256")
    if not isinstance(files, dict) or "engine/main.py" not in files:
        return False

    required = set(_PREPARATION_FILES)
    if workflow in PLAN_WORKFLOWS:
        required.update(("plan.py", "executor.py"))
    # Older standalone contamination images did not need the chromosome classifier.
    validation = description.get("scientific_validation")
    formats = validation.get("snp_panel_formats") if isinstance(validation, dict) else None
    if workflow != "contamination" or (isinstance(formats, list) and "headerless-chr-pos-ref-alt" in formats):
        required.add("chromosomes.py")
    for capability, version, name in _OPTIONAL_FILES:
        if description.get(capability) == version:
            required.add(name)
    return all(_LIBRARY + name in files for name in required) and all(
        (path == "engine/main.py" or _relative_path(path, _LIBRARY)) and _has_digest(value)
        for path, value in files.items()
    )


def _all_modules(names: Any) -> bool:
    return (isinstance(names, list) and all(isinstance(name, str) for name in names)
            and _MODULES.issubset(names))


def _valid_scientific_checks(settings: Any, validation: Any) -> bool:
    return (
        isinstance(settings, dict) and settings.get("interface") == "scientific-settings-v1"
        and _all_modules(settings.get("workflows"))
        and isinstance(validation, dict) and validation.get("interface") == "scientific-validation-v1"
        and validation.get("snp_alleles") == "uppercase-working-copy"
        and _all_modules(validation.get("input_workflows"))
        and _all_modules(validation.get("output_workflows"))
    )


def _supports(names: Any, required: tuple[str, ...] | frozenset[str]) -> bool:
    return isinstance(names, list) and all(name in names for name in required)


def _valid_parallel(parallel: Any) -> bool:
    return (
        _version_one(parallel, "newpat-parallel-v1")
        and parallel.get("default_mode") == "auto" and parallel.get("modes") == ["auto", "serial"]
        and parallel.get("max_workers") is True
        and _supports(parallel.get("workflows"), _MODULES - {"fetal-sex"})
    )


def _valid_plan(execution: Any, workflow: str) -> bool:
    return (
        _version_one(execution, PLAN_EXECUTION_INTERFACE)
        and _supports(execution.get("workflows"), PLAN_WORKFLOWS[workflow])
        and execution.get("scheduling") == "dependency-order-with-bounded-independent-snp"
        and execution.get("resume") is False
    )


def validate_engine_description(description: Any, workflow: str | None = None) -> dict[str, Any]:
    """Return the original descriptor on success, without normalizing its evidence."""
    if workflow is None:
        expected = BUNDLED_WORKFLOW_INTERFACES
    elif workflow in PLAN_WORKFLOWS:
        expected = {name: BUNDLED_WORKFLOW_INTERFACES[name] for name in PLAN_WORKFLOWS[workflow]}
    else:
        expected = {workflow: BUNDLED_WORKFLOW_INTERFACES.get(workflow)}

    if (
        _version_one(description, "native-r-v1")
        and isinstance(description.get("workflow_interfaces"), dict)
        and all(version and description["workflow_interfaces"].get(name) == version
                for name, version in expected.items())
        and _valid_sources(description.get("manifest"), description.get("workflows"))
        and _valid_scientific_checks(description.get("scientific_settings"),
                                     description.get("scientific_validation"))
        and _valid_parallel(description.get("parallel_execution"))
        and _valid_preparation(description, workflow)
        and (workflow not in PLAN_WORKFLOWS or _valid_plan(description.get("plan_execution"), workflow))
    ):
        return description

    label = BUNDLED_WORKFLOW_LABELS.get(workflow, workflow) if workflow is not None else "dei moduli scientifici"
    contracts = ", ".join(str(value) for value in expected.values())
    if workflow in PLAN_WORKFLOWS:
        contracts = PLAN_EXECUTION_INTERFACE + ", " + contracts
    raise RuntimeExecutionError(
        f"L'immagine non offre il contratto {label} "
        f"incorporato richiesto ({contracts}), con metadati scientifici completi. "
        "Usare un runtime costruito per questa versione di NewPat."
        " Sono richiesti i controlli scientific-validation-v1 sugli input e sugli output."
        " Il runtime deve includere il supporto ai nomi originali nei risultati."
        " E' richiesto il parallelismo configurabile newpat-parallel-v1.",
        code="runtime_check_failed",
    )
