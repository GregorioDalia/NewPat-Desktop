"""Validated scientific parameters and readable model constants for all registered modules.

Python and R read the same packaged registry. Input files are never modified.
Execution budgets are a separate contract (parallel.py / parallel.R).
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import tempfile

from newpat_scientific.errors import ValidationError


REGISTRY = Path(__file__).with_name("settings_data.json")
GENOTYPE_COMBINATIONS = ("hom_hom", "hom_het", "het_hom", "het_het")


class SettingError(ValidationError):
    """Expose the failed field or constraint without translating the CLI diagnostic."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = "scientific." + code


@lru_cache(maxsize=1)
def _registry() -> dict:
    with REGISTRY.open(encoding="utf-8") as stream:
        document = json.load(stream)
    if document.get("schema_version") != 1:
        raise ValidationError("Versione del registro dei parametri non supportata.")
    return document["workflows"]


def describe_settings(workflow: str | None = None) -> dict:
    """Return definitions, defaults, ranges, meanings and immutable constants."""
    if workflow is None:
        return deepcopy(_registry())
    if not isinstance(workflow, str) or workflow not in _registry():
        raise ValidationError(f"Modulo scientifico non riconosciuto: {workflow}")
    return deepcopy(_registry()[workflow])


def defaults(workflow: str) -> dict:
    return {name: entry["default"] for name, entry in
            describe_settings(workflow)["parameters"].items()}


def normalize_settings(workflow: str, overrides: dict | None = None) -> dict:
    """Merge explicit parameters with defaults, rejecting typos and invalid ranges."""
    definitions = describe_settings(workflow)["parameters"]
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict) or any(not isinstance(key, str) for key in overrides):
        raise ValidationError(f"{workflow}: i parametri scientifici devono essere un oggetto JSON.")
    unknown = set(overrides) - set(definitions)
    if unknown:
        raise ValidationError(f"{workflow}: parametri sconosciuti: {', '.join(sorted(unknown))}")
    values = {**defaults(workflow), **overrides}
    for name, value in values.items():
        definition = definitions[name]
        kind = definition["type"]
        if value is None and definition.get("nullable"):
            continue
        valid = ((kind == "boolean" and type(value) is bool)
                 or (kind == "string" and isinstance(value, str))
                 or (kind == "integer" and type(value) is int)
                 or (kind == "number" and type(value) in (int, float)))
        if not valid:
            raise SettingError(f"{workflow}.{name}", f"{workflow}.{name}: atteso un valore {kind}.")
        if kind in ("integer", "number"):
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise SettingError(f"{workflow}.{name}", f"{workflow}.{name}: il valore deve essere finito.")
            low, high = definition.get("minimum"), definition.get("maximum")
            if low is not None and (value < low or
                                   (definition.get("exclusive_minimum") and value == low)):
                raise SettingError(f"{workflow}.{name}", f"{workflow}.{name}: valore inferiore al limite ammesso.")
            if high is not None and value > high:
                raise SettingError(f"{workflow}.{name}", f"{workflow}.{name}: valore superiore al limite ammesso.")
        if "choices" in definition and value not in definition["choices"]:
            raise SettingError(f"{workflow}.{name}", f"{workflow}.{name}: scegliere fra {', '.join(definition['choices'])}.")
    if "heterozygous_min" in values:
        if not (values["homozygous_alt_max"] < values["heterozygous_min"] <=
                values["heterozygous_max"] < values["homozygous_ref_min"]):
            raise SettingError("genotypes", "Soglie genotipiche sovrapposte: richiedono ALT < HET minimo <= HET massimo < REF.")
    elif "homozygous_alt_max" in values and not (
            values["homozygous_alt_max"] < values["homozygous_ref_min"]):
        raise SettingError("homozygous", "La soglia omozigote ALT deve precedere quella REF.")
    if "log_cpi_lower" in values and values["log_cpi_lower"] >= values["log_cpi_upper"]:
        raise SettingError("cpi_bounds", "La guida logCPI inferiore deve essere minore della superiore.")
    if values.get("redo_baq") and not values.get("baq", True):
        raise SettingError("baq", "redo_baq richiede baq=true.")
    if workflow in {"cpi", "fetal-sex"} and values["min_fetal_reads"] is None and values["min_fetal_percent"] is None:
        values["min_fetal_reads"] = 2
    if workflow == "fetal-sex" and (values["b_female_max"] >= values["b_male_min"]
                                    or values["c_female_max"] >= values["c_male_min"]):
        raise SettingError("fetal_bounds", "Per i rapporti B e C il massimo femminile deve precedere il minimo maschile.")
    if workflow == "cpin" and not any(values[f"include_{pair}"] for pair in GENOTYPE_COMBINATIONS):
        raise SettingError("mother_child", "Selezionare almeno una combinazione genotipica madre–figlio.")
    return values


def validate_settings_document(document: object, workflow: str) -> dict:
    """Validate complete persisted provenance, not an optional override map."""
    if (not isinstance(document, dict)
            or set(document) != {"schema_version", "workflow", "parameters", "constants"}
            or type(document.get("schema_version")) is not int or document["schema_version"] != 1
            or document.get("workflow") != workflow or not isinstance(document.get("parameters"), dict)):
        raise ValidationError("Schema o modulo dei parametri scientifici non valido.")
    effective = normalize_settings(workflow, document["parameters"])
    if document["parameters"] != effective:
        raise ValidationError("Il documento dei parametri scientifici non contiene tutti i valori effettivi.")
    # JSON boolean equality must not let true impersonate a numeric constant
    # such as the homozygous transmission probability (Python True == 1).
    constants = describe_settings(workflow)["constants"]
    actual = document["constants"]
    if (actual != constants or any(
            type(actual[name]["value"]) is bool and type(entry["value"]) is not bool
            for name, entry in constants.items())):
        raise ValidationError("Le costanti scientifiche non corrispondono al modello installato.")
    return effective


def settings_from_environment(workflow: str) -> dict:
    """Read a verified run's effective settings (also used by the pileup helper)."""
    path = os.environ.get("NEWPAT_SCIENTIFIC_SETTINGS")
    if not path:
        return normalize_settings(workflow)
    try:
        with Path(path).open(encoding="utf-8") as stream:
            document = json.load(stream)
    except (OSError, ValueError) as exc:
        raise ValidationError("Impossibile leggere i parametri scientifici del run.") from exc
    return validate_settings_document(document, workflow)


@contextmanager
def settings_context(workflow: str, overrides: dict | None, workdir: Path):
    """Persist actual parameters/constants and scope their environment to this step."""
    effective = normalize_settings(workflow, overrides)
    workdir = Path(workdir)
    if workdir.is_symlink():
        raise ValidationError("La cartella dei parametri non può essere un collegamento simbolico.")
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / "effective-scientific-settings.json"
    document = {"schema_version": 1, "workflow": workflow, "parameters": effective,
                "constants": describe_settings(workflow)["constants"]}
    descriptor, temporary = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=workdir)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        try:
            # Claim a new destination atomically. Reused staging must never
            # replace scientific provenance from a previous invocation.
            os.link(temporary, target)
        except FileExistsError:
            if target.is_symlink():
                raise ValidationError("Il file dei parametri non può essere un collegamento simbolico.")
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValidationError("Impossibile verificare i parametri scientifici già presenti.") from exc
            validate_settings_document(existing, workflow)
            if existing != document:
                raise ValidationError("Parametri scientifici diversi già presenti nella cartella di lavoro.")
    finally:
        Path(temporary).unlink(missing_ok=True)
    values = {"NEWPAT_SCIENTIFIC_SETTINGS": str(target),
              "NEWPAT_SETTINGS_HELPER": str(Path(__file__).with_suffix(".R")),
              "NEWPAT_SETTINGS_REGISTRY": str(REGISTRY)}
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield effective
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def samtools_options(workflow: str, overrides: dict | None = None) -> list[str]:
    """Set the requested depth explicitly and emit other overrides as needed."""
    if workflow not in {"snp-call", "dnp-call"}:
        raise ValidationError("Le opzioni pileup richiedono SNPcall o DNPcall.")
    values = normalize_settings(workflow, overrides)
    depth = values["max_depth"]
    # samtools spells its maximum per-input depth as -d 0.
    result = ["-d", "0" if depth == 2147483647 else str(depth)]
    for key, flag, native_default in (("min_base_quality", "-Q", 13),
                                      ("min_mapping_quality", "-q", 0),
                                      ("mapping_quality_adjustment", "-C", 0),
                                      ("excluded_flags", "--ff", 1796)):
        if values[key] != native_default:
            result.extend([flag, str(values[key])])
    for key, flag, active in (("baq", "-B", False), ("redo_baq", "-E", True),
                              ("count_overlaps", "-x", True), ("include_orphans", "-A", True)):
        if values[key] is active:
            result.append(flag)
    return result


def validate_call_acquisition(workflow: str, settings: dict) -> None:
    """Reject acquisition settings that can emit the same template twice at a locus."""
    if settings.get("count_overlaps") or settings.get("min_base_quality") == 0:
        caller = {"snp-call": "SNPcall", "dnp-call": "DNPcall"}[workflow]
        raise ValidationError(
            f"{caller}: due letture sovrapposte possono avere lo stesso identificativo (QNAME) "
            "alla stessa posizione. Disattivare «Conta entrambe le letture sovrapposte» "
            "(count_overlaps) e impostare «Qualità minima delle basi» (min_base_quality) ad almeno 1."
        )
