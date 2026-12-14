"""Desktop interpretation of archived fetal measurements. Never rewrite engine output."""
from decimal import Decimal, InvalidOperation

from newpat.desktop.result_fields import read_count, translation
from newpat.desktop.result_files import read_result_json, scoped_path
from newpat_scientific.errors import ValidationError
from newpat_scientific.fetal_sex import CLASSIFICATION_THRESHOLDS, QUALIFIED_MARKERS
from newpat_scientific.settings import normalize_settings


# The engine records counts after manual review and scientific filters. Y sites
# retained by the zero-coverage policy count even if they have no aligned reads.
_SITES = (
    ("N_A_sites", "min_autosomal_sites", ("Autosomi", "Autosomes")),
    ("N_X_sites", "min_x_sites", ("X", "X")),
    ("N_Y_sites_used", "min_y_sites", ("Y inclusi", "Y included")),
)
_MINIMA = {key for _, key, _ in _SITES}
_RATIOS = set(CLASSIFICATION_THRESHOLDS)
RATIO_COMBINATIONS = (QUALIFIED_MARKERS, {"autosomes": "SNP", "x": "SNP", "y": "SNP"})


def fetal_settings(run, descriptor, parameters):
    """Return None for legacy experiments, {} if the recorded policy cannot be verified."""
    effective = parameters.get("scientific_settings_effective")
    expected = effective.get("fetal-sex") if isinstance(effective, dict) else None
    expects_minima = isinstance(expected, dict) and not _MINIMA.isdisjoint(expected)
    if not descriptor:
        return {} if expects_minima else None
    if not descriptor.get("recorded_sha256"):
        return {}
    try:
        path = scoped_path(run, descriptor["relative_path"], file=True)
        record = read_result_json(path, max_bytes=4 * 1024 * 1024, expected_sha256=descriptor["recorded_sha256"])
        if (type(record.get("schema_version")) is not int or record["schema_version"] != 1
                or record.get("workflow") != "fetal-sex" or not isinstance(record.get("parameters"), dict)):
            return {}
        params = record["parameters"]
        if not expects_minima and _MINIMA.isdisjoint(params):
            return None
        if not (_MINIMA | _RATIOS) <= params.keys():
            return {}
        return normalize_settings("fetal-sex", params)
    except (OSError, KeyError, TypeError, ValueError, ValidationError):
        return {}


def _ratio_pattern(row, params):
    # The native safe_ratio records positive / zero as Inf and 0 / 0 as NA.
    try:
        ratios = [Decimal(row[f"Ratio_{name}"]) for name in "ABC"]
        if any(value.is_nan() or value < 0 or value.is_infinite() and row[f"Ratio_{name}"] != "Inf"
               for name, value in zip("ABC", ratios, strict=True)):
            return None
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None
    a, b, c = ratios
    bounds = {key: Decimal(str(params[key])) for key in _RATIOS}
    if a >= bounds["a_threshold"] and b <= bounds["b_female_max"] and c <= bounds["c_female_max"]:
        return "female"
    if a < bounds["a_threshold"] and b >= bounds["b_male_min"] and c >= bounds["c_male_min"]:
        return "male"
    return None


def interpret_fetal(row, params, language):
    """Interpret ratios independently of the pending percentage-based fraction check."""
    def t(it, en):
        return translation((it, en), language)

    def insufficient(reason):
        return {"category": "nonassessable", "value": "Not assessable",
                "label": t("Non valutabile", "Not assessable"),
                "title": t("Sesso fetale non valutabile", "Fetal sex cannot be assessed"), "explanation": reason}

    if not params:
        return insufficient(t("Impossibile verificare il riepilogo o le soglie registrate.",
                              "The summary or recorded thresholds could not be verified."))
    # The original DNP/DNP/SNP output has no regional marker columns.
    markers = {role: row[f"Marker_{role}"] for role in QUALIFIED_MARKERS if f"Marker_{role}" in row}
    if markers and markers not in RATIO_COMBINATIONS:
        return insufficient(t("Combinazione di marcatori non prevista per la stima.",
                              "The marker combination is unsupported for estimation."))
    reasons = []
    for field, key, region in _SITES:
        observed, minimum = read_count(row.get(field)), params[key]
        if observed is None or observed < minimum:
            measured = t("non disponibile", "unavailable") if observed is None else str(observed)
            reasons.append(translation(region, language) +
                           t(f" {measured} (minimo {minimum})", f" {measured} (minimum {minimum})"))
    if reasons:
        return insufficient(t("Siti dopo i filtri e le esclusioni manuali. ", "Sites after filtering and manual exclusions. ")
                            + ", ".join(reasons) + ".")
    pattern = _ratio_pattern(row, params)
    if not pattern:
        return {"category": "inconclusive", "value": "Undetermined", "label": t("Indeterminato", "Undetermined"),
                "title": t("Sesso fetale indeterminato", "Fetal sex undetermined"),
                "explanation": t("I rapporti A, B e C sono incompleti o discordanti rispetto alle soglie registrate.",
                                 "Ratios A, B and C are incomplete or disagree under the recorded thresholds.")}
    # MFF_A is a mean read count per site, not a fetal fraction percentage.
    label = (t("Profilo femminile (solo rapporti)", "Female pattern (ratios only)") if pattern == "female"
             else t("Profilo maschile (solo rapporti)", "Male pattern (ratios only)"))
    return {"category": "descriptive", "value": f"{pattern}_ratios", "label": label, "title": label,
            "explanation": t("I rapporti A, B e C sono concordanti. Stima preliminare, senza classificazione "
                             "definitiva in attesa della verifica della frazione fetale percentuale.",
                             "Ratios A, B and C agree. This estimate is preliminary. Final classification "
                             "requires a fetal fraction percentage check.")}
