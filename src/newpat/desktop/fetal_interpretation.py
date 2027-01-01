"""Desktop interpretation of archived fetal measurements. Never rewrite engine output."""
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import isfinite
from statistics import median

from newpat.desktop.result_fields import read_count, translation
from newpat.desktop.result_files import read_result_json, scoped_path
from newpat.desktop.result_tables import open_table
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
_FRACTION_KEYS = {"DNP": "min_dnp_fraction_percent", "SNP": "min_snp_fraction_percent"}
_FRACTION_LIMITS = set(_FRACTION_KEYS.values())
RATIO_COMBINATIONS = (QUALIFIED_MARKERS, {"autosomes": "SNP", "x": "SNP", "y": "SNP"})


def fetal_settings(run, descriptor, parameters):
    """Return None for legacy experiments, {} if the recorded policy cannot be verified."""
    effective = parameters.get("scientific_settings_effective")
    expected = effective.get("fetal-sex") if isinstance(effective, dict) else None
    expected = expected if isinstance(expected, dict) else {}
    new_fields = _MINIMA | _FRACTION_LIMITS
    if not descriptor:
        return None if new_fields.isdisjoint(expected) else {}
    if not descriptor.get("recorded_sha256"):
        return {}
    try:
        path = scoped_path(run, descriptor["relative_path"], file=True)
        record = read_result_json(path, max_bytes=4 * 1024 * 1024, expected_sha256=descriptor["recorded_sha256"])
        if (type(record.get("schema_version")) is not int or record["schema_version"] != 1
                or record.get("workflow") != "fetal-sex" or not isinstance(record.get("parameters"), dict)):
            return {}
        params = record["parameters"]
        recorded = params.keys() | expected.keys()
        if new_fields.isdisjoint(recorded):
            return None
        use_fraction = not _FRACTION_LIMITS.isdisjoint(recorded)
        required = _MINIMA | _RATIOS | (_FRACTION_LIMITS if use_fraction else set())
        if not required <= params.keys():
            return {}
        policy = normalize_settings("fetal-sex", params)
        # Reopening an older, ratios-only experiment must not apply new defaults.
        return {key: policy[key] for key in required}
    except (OSError, KeyError, TypeError, ValueError, ValidationError):
        return {}


def _decision_ratios(row, params):
    """Recover ratios of means without rounding either the means or the final ratios."""
    try:
        ratios = [Decimal(row[f"Ratio_{name}"]) for name in "ABC"]
        if any(value.is_nan() or value < 0 or value.is_infinite() and row[f"Ratio_{name}"] != "Inf"
               for name, value in zip("ABC", ratios, strict=True)):
            return None
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None
    reads = ("Fetal_reads_A", "Fetal_reads_X", "Reads_Y")
    if _FRACTION_LIMITS.isdisjoint(params):
        # Preserve the preliminary interpretation of ratios-only summaries.
        return ratios

    means = []
    for key, (sites, _, _) in zip(reads, _SITES, strict=True):
        total, count = read_count(row.get(key)), read_count(row.get(sites))
        if total is None or not count:
            return None
        means.append(Fraction(total, count))
    autosomes, x, y = means
    exact = []
    for raw, (num, den) in zip(ratios, ((x, autosomes), (y, autosomes), (y, x)), strict=True):
        if not den:
            # Native safe_ratio writes Inf for positive / zero and NA for 0 / 0.
            if not num or not raw.is_infinite():
                return None
            exact.append(raw)
            continue
        value = num / den
        # write.table rounds the recorded ratios. Check only for inconsistent
        # evidence here. No tolerance is applied to any decision threshold.
        stored = float(raw)
        if not isfinite(stored) or (raw and not stored) or abs(value - Fraction(raw)) > value / 10**14:
            return None
        exact.append(value)
    return exact


def _ratio_pattern(ratios, params):
    a, b, c = ratios
    bounds = {key: Decimal(str(params[key])) for key in _RATIOS}
    if a >= bounds["a_threshold"] and b <= bounds["b_female_max"] and c <= bounds["c_female_max"]:
        return "female"
    if a < bounds["a_threshold"] and b >= bounds["b_male_min"] and c >= bounds["c_male_min"]:
        return "male"
    return None


def _ratio_labels(row, ratios, params, language):
    """Keep the displayed ratios on the same side of each limit as the exact comparisons."""
    labels = {}
    limits = (("a_threshold",), ("b_female_max", "b_male_min"), ("c_female_max", "c_male_min"))
    for letter, ratio, names in zip("ABC", ratios, limits, strict=True):
        if not isinstance(ratio, Fraction):
            continue  # Preserve the native Inf notation.
        key = f"Ratio_{letter}"
        text = str(row[key])
        stored = Decimal(text)
        if ratio != stored:
            text = "≈ " + text
            for name in names:
                limit = Decimal(str(params[name]))
                if ratio == limit:
                    text = str(limit)
                    break
                if stored <= limit < ratio or ratio < limit <= stored:
                    # The rounded R cell would imply the opposite result or an apparent tie.
                    text = f"{ratio} {'>' if ratio > limit else '<'} {limit}"
                    break
        labels[key] = text.replace(".", ",") if language == "it" else text
    return labels


def _autosomal_fraction(run, descriptor, row, marker, language):
    """Return the exact median from the same verified bytes used for the site audit."""
    def unavailable(it, en):
        return None, translation(("Frazione fetale autosomica non calcolabile. " + it,
                                  "Autosomal fetal fraction unavailable. " + en), language)

    count = read_count(row.get("N_A_sites"))
    if count == 0:
        return unavailable("Nessun sito autosomico informativo.", "There are no informative autosomal sites.")
    if not descriptor or not descriptor.get("recorded_sha256"):
        return unavailable("Manca la tabella dei siti autosomici o la sua impronta SHA-256.",
                           "The autosomal site table or its SHA-256 digest is missing.")
    try:
        path = scoped_path(run, descriptor["relative_path"], file=True)
        with open_table(path, digest=descriptor["recorded_sha256"], mismatch="Changed site table") as (columns, records):
            coords = {"pos1", "pos2"} if marker == "DNP" else {"pos"}
            if coords != {"pos", "pos1", "pos2"}.intersection(columns):
                return unavailable("Coordinate incompatibili con i marcatori autosomici.",
                                   "Site coordinates do not match the autosomal marker type.")
            indexes = [columns.index(key) for key in ("N_REF", "N_ALT", "fetal_reads")]
            estimates, total_fetal = [], 0
            for number, fields in enumerate(records, 1):
                ref, alt, nonmaternal = (read_count(fields[i]) for i in indexes)
                if None in (ref, alt, nonmaternal) or nonmaternal != min(ref, alt):
                    return unavailable(f"Conteggi assenti o incoerenti al sito autosomico {number}.",
                                       f"Missing or inconsistent read counts at autosomal site {number}.")
                if ref + alt == 0:
                    return unavailable(f"N_REF + N_ALT è zero al sito autosomico {number}.",
                                       f"N_REF + N_ALT is zero at autosomal site {number}.")
                # The native fetal_percent cell is rounded and represents half
                # of the requested estimate. Exclude N_Other from the denominator.
                estimates.append(Fraction(200 * nonmaternal, ref + alt))
                total_fetal += nonmaternal
        if (len(estimates) != count or
                "Fetal_reads_A" in row and read_count(row["Fetal_reads_A"]) != total_fetal):
            return unavailable("I conteggi autosomici non corrispondono al riepilogo.",
                               "The autosomal counts do not match the summary.")
        return median(estimates), None
    except (OSError, KeyError, TypeError, ValueError):
        return unavailable("Impossibile verificare o leggere la tabella dei siti autosomici.",
                           "The autosomal site table could not be verified or read.")


def _percent(value, language, *, minimum=None):
    # Round only the presentation. Keep the comparison exact even for a
    # midpoint spanning two loci with different read depths.
    number = Decimal(value.numerator) / Decimal(value.denominator)
    formatted = str(number)
    if minimum is not None:
        short = format(number, ".12g")
        # A rounded value should not appear to equal a failed threshold.
        if (Fraction(short) < minimum) == (value < minimum):
            formatted = short
    if Fraction(formatted) != value:
        formatted = "≈ " + formatted
    return (formatted.replace(".", ",") if language == "it" else formatted) + " %"


def _consistent_y_counts(row):
    # Older summaries may omit the total. Whenever available, it must bound
    # the number of Y sites used for both the minimum and the ratio calculations.
    if "N_Y_sites" not in row:
        return True
    total = read_count(row["N_Y_sites"])
    used = read_count(row.get("N_Y_sites_used"))
    covered = read_count(row.get("N_Y_covered_sites", 0))
    if None in (total, used, covered) or not covered <= used <= total:
        return False
    if "Include_zero_coverage_Y" in row:
        expected = {"TRUE": total, "FALSE": covered if "N_Y_covered_sites" in row else None}
        return used == expected.get(row["Include_zero_coverage_Y"])
    return True


def interpret_fetal(row, params, language, *, run=None, sites=None):
    """Apply the gates recorded for this experiment, leaving the native ratios intact."""
    def t(it, en):
        return translation((it, en), language)

    fraction = {}

    def insufficient(reason):
        return {**fraction, "category": "nonassessable", "value": "Not assessable",
                "label": t("Non valutabile", "Not assessable"),
                "title": t("Sesso fetale non valutabile", "Fetal sex cannot be assessed"), "explanation": reason}

    if not params:
        return insufficient(t("Impossibile verificare il riepilogo o le soglie registrate.",
                              "The summary or recorded thresholds could not be verified."))
    if not _consistent_y_counts(row):
        return insufficient(t("I conteggi dei siti Y nel riepilogo sono incoerenti.",
                              "The Y site counts in the summary are inconsistent."))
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
    notes = []
    if reasons:
        notes.append(t("Siti dopo i filtri e le esclusioni manuali. ", "Sites after filtering and manual exclusions. ")
                     + ", ".join(reasons) + ".")
    if not _FRACTION_LIMITS.isdisjoint(params):
        marker = markers.get("autosomes", "DNP")
        minimum = Fraction(str(params[_FRACTION_KEYS[marker]]))
        estimate, error = _autosomal_fraction(run, sites, row, marker, language)
        fraction["minimum_fraction_percent"] = str(params[_FRACTION_KEYS[marker]])
        fraction["fraction_percent"] = None
        if error:
            return insufficient(" ".join([*notes, error]))
        fraction["fraction_percent"] = str(Decimal(estimate.numerator) / Decimal(estimate.denominator))
        observed, limit = _percent(estimate, language, minimum=minimum), _percent(minimum, language)
        fraction["fraction_display"] = observed
        relation = "<" if estimate < minimum else "≥"
        notes.append(t(f"Frazione fetale autosomica {observed} {relation} {limit} (minimo {marker}).",
                       f"Autosomal fetal fraction {observed} {relation} {limit} ({marker} minimum)."))
        if estimate < minimum:
            return insufficient(" ".join(notes))
    if reasons:
        return insufficient(" ".join(notes))
    ratios = _decision_ratios(row, params)
    pattern = _ratio_pattern(ratios, params) if ratios else None
    if fraction and ratios:
        fraction["ratio_labels"] = _ratio_labels(row, ratios, params, language)
    value = {"female": "F", "male": "M"}.get(pattern, "Undetermined")
    native = row.get("Fetal_sex")
    if fraction and ratios and native in {"F", "M", "Undetermined"} and value != native:
        raw_label = t("Indeterminato", "Undetermined") if native == "Undetermined" else native
        fraction["native_note"] = t(
            f"Il risultato originale di R è {raw_label}. NewPat confronta i rapporti senza arrotondarli.",
            f"The native R result is {raw_label}. NewPat compares the ratios without rounding them.")
        notes.insert(0, fraction["native_note"])
    if not pattern:
        notes.append(t("I rapporti A, B e C sono incompleti o discordanti rispetto alle soglie registrate.",
                       "Ratios A, B and C are incomplete or disagree under the recorded thresholds."))
        return {**fraction, "category": "inconclusive", "value": value,
                "label": t("Indeterminato", "Undetermined"),
                "title": t("Sesso fetale indeterminato", "Fetal sex undetermined"), "explanation": " ".join(notes)}
    if fraction:
        female = pattern == "female"
        label = t("Femminile", "Female") if female else t("Maschile", "Male")
        notes.append(t("I tre rapporti soddisfano le soglie registrate per questo profilo.",
                       "All three ratios meet the recorded thresholds for this pattern."))
        return {**fraction, "category": "descriptive", "value": value, "label": label,
                "title": t("Stima del sesso fetale", "Estimated fetal sex") + ": " + label.lower(),
                "explanation": " ".join(notes)}
    # Preserve the preliminary interpretation of historical ratios-only runs.
    label = (t("Profilo femminile (solo rapporti)", "Female pattern (ratios only)") if pattern == "female"
             else t("Profilo maschile (solo rapporti)", "Male pattern (ratios only)"))
    return {"category": "descriptive", "value": f"{pattern}_ratios", "label": label, "title": label,
            "explanation": t("I rapporti A, B e C sono concordanti. La stima resta preliminare perché "
                             "l’esperimento non ha registrato le soglie della frazione fetale percentuale.",
                             "Ratios A, B and C agree. This estimate remains preliminary because the "
                             "experiment did not record fetal fraction percentage thresholds.")}
