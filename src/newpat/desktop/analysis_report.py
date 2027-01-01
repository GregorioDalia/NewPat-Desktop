"""Printable, case-specific views of archived results. No scientific model runs here."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import math

from newpat.desktop.report_charts import detail_charts, sample_cpi_curve, site_label
from newpat.desktop.result_fields import (
    FIELDS, MISSING, READ_IDENTITY_ACTIONS, READ_IDENTITY_REASONS, column_description, read_count,
)
from newpat.desktop.result_files import case_digest, public_label
from newpat.errors import ValidationError
from newpat_scientific.chromosomes import prefix_alias
from newpat_scientific.locus_review import exclusion_reasons


_PREVIEW_ROWS = 8
_MAX_CURVE_POINTS = 120
_MAX_POSTNATAL_ROWS = 20_000
_MAX_POSTNATAL_BYTES = 16 * 1024 * 1024
_MAX_FREQUENCY_ROWS = 20_000
_MAX_FREQUENCY_BYTES = 16 * 1024 * 1024
_MAX_IDENTITY_ROWS = 20_000
_MAX_IDENTITY_BYTES = 16 * 1024 * 1024


@dataclass
class ReportTableBudget:
    """Bound each type of complete table across one PDF, including batches."""
    frequency_tables: bool = False
    rows: int = 0
    size: int = 0

    def read(self, store, run_id, descriptor, require_digest):
        max_rows = _MAX_FREQUENCY_ROWS if self.frequency_tables else _MAX_POSTNATAL_ROWS
        max_bytes = _MAX_FREQUENCY_BYTES if self.frequency_tables else _MAX_POSTNATAL_BYTES
        self.size += descriptor["size_bytes"]
        if self.size <= max_bytes:
            table = store.report_table(run_id, descriptor, limit=max_rows - self.rows,
                                       require_digest=require_digest)
            self.rows += table["total"]
            if self.rows <= max_rows and len(table["rows"]) == table["total"]:
                return table
        if self.frequency_tables:
            raise ValidationError(_text(store.language,
                "Il PDF dettagliato può includere fino a 20.000 righe e 16 MiB di scostamenti delle "
                "frequenze DNP. Seleziona meno risultati o consulta le tabelle complete nell’archivio.",
                "A detailed PDF can include up to 20,000 rows and 16 MiB of DNP frequency differences. "
                "Select fewer results or consult the full tables in the archive."))
        # A partial site list cannot stand in for all contributions to a trio's CPI.
        raise ValidationError(_text(store.language,
            "Il PDF dettagliato può includere fino a 20.000 righe e 16 MiB di tabelle dei siti postnatali "
            "tra tutti i trii selezionati. Seleziona meno trii oppure esporta il PDF sintetico e consulta "
            "le tabelle complete dei siti nell’archivio.",
            "A detailed PDF can include up to 20,000 postnatal site rows and 16 MiB of site tables "
            "across the selected trios. Select fewer trios or export the summary PDF and consult "
            "the complete site tables in the archive."))


def _text(language, it, en):
    return en if language == "en" else it


def _display(value, description, language, *, concise=False, guides=None):
    if value == "NA" and "NA" in description.get("values", {}):
        return description["values"]["NA"]
    if value is None or value in MISSING:
        return _text(language, "Non disponibile", "Unavailable")
    if value in description.get("values", {}):
        return description["values"][value]
    if value in ("TRUE", "FALSE"):
        return {"TRUE": _text(language, "Sì", "Yes"), "FALSE": "No"}[value]
    raw = str(value)
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return _public_label(raw)
    if not number.is_finite():
        return raw
    approximate = ""
    if concise and description.get("key") in {
        "CPI", "Log10_CPI", "CPI_medianFF", "Median_fetal_fraction_percent", "mean_contamination",
    }:
        rounded = Decimal(format(number, ".3g"))
        key = description["key"]
        limits = ([Decimal(guides["lower"]), Decimal(guides["upper"])] if guides and key in {"Log10_CPI", "CPI_medianFF"}
                  else [Decimal(1)] if key in {"CPI", "mean_contamination"} else [])
        # Do not make the displayed number cross or coincide with a reference boundary.
        if all((number < limit) == (rounded < limit) and (number > limit) == (rounded > limit) for limit in limits):
            if rounded != number:
                approximate = "≈ "
            number = rounded
            raw = str(number)
    if description.get("scale") == 100:
        # Shift by two decimal places without rounding the recorded significant digits.
        sign, digits, exponent = number.as_tuple()
        raw = str(Decimal((sign, digits, exponent + 2))) if number else "0"
    if language == "it":
        raw = raw.replace(".", ",")
    unit = description.get("unit")
    suffix = f" {unit}" if unit in {"%", "punti %", "percentage points"} else ""
    return approximate + raw + suffix


def _pair(label, value):
    return {"label": label, "value": str(value)}


def _public_label(value):
    public = public_label(value)
    # Use the portable Latin subset of the bundled fonts. Keep commonly used
    # Greek and Cyrillic letters, and spell out other glyphs as code points.
    def printable(c):
        return c.isprintable() and (ord(c) <= 0x17F or "Α" <= c <= "ω" or "А" <= c <= "я"
                                    or c in "–—‘’“”…−")

    return "".join(c if printable(c) else f"U+{ord(c):04X} " for c in public).rstrip()


def _panel_label(entry, language):
    """Distinguish redacted, unprintable and abbreviated panel identifiers."""
    original = entry["cutoff"]
    label = _public_label(original)
    # The short PDF truncates the entire selection to 42 characters. Put the
    # same source row as in the result selector first, before any truncation.
    if label != original or len(label) > 33:
        row = _text(language, "riga", "row")
        return f"[{row} {entry['row_number'] + 1}] {label}".rstrip()
    return label


def _archive_entry(entry, language):
    # The Results view names an entry independently of the report's case selector.
    label = entry.get("label") or entry.get("sample_label") or entry.get("family_id") or _text(language, "Riepilogo", "Overview")
    parts = [_public_label(label)]
    if entry.get("cutoff"):
        parts.append(_panel_label(entry, language))
    return " · ".join(parts)


def _result_basis(case, entry, language):
    def t(it, en):
        return _text(language, it, en)

    def quantity(count, one, many):
        return f"{count} {one if count == 1 else many}"

    def sites(count):
        return quantity(count, t("sito", "site"), t("siti", "sites"))

    module = case["module"]
    measures = {m["key"]: m["value"] for m in entry["summary"]["metrics"] if m["available"]}
    if module in {"dnp-call", "snp-call"}:
        method = (t("Per assegnare il genotipo, NewPat conta le coppie di basi osservate insieme su ciascuna lettura del campione.",
                    "To assign a genotype, NewPat counts the pairs of bases observed together on each read from this sample.")
                  if module == "dnp-call" else
                  t("Per assegnare il genotipo, NewPat conta le singole basi osservate nelle letture del campione a ciascuna posizione.",
                    "To assign a genotype, NewPat counts the individual bases observed in the sample’s reads at each position."))
        reads = entry.get("read_observations")
        if reads is None:
            return method + " " + t("Il totale delle osservazioni sui siti non è disponibile.",
                                    "The total number of observations across sites is unavailable.")
        observations = quantity(reads, t("osservazione", "observation"), t("osservazioni", "observations"))
        return t(f"La tabella del campione riporta {observations} in totale, sommando i conteggi dei singoli siti.",
                 f"The sample table records {observations} in total across the individual sites.") + " " + method

    if module == "fetal-sex":
        method = t("I conteggi provengono dallo stesso campione di DNA libero circolante materno. "
                   "I tre rapporti confrontano le letture medie per sito sugli autosomi, su X e su Y. "
                   "Sugli autosomi e su X si contano le letture non materne, su Y le letture REF e ALT.",
                   "The counts come from the same maternal cell-free DNA sample. The three ratios compare mean "
                   "reads per site on autosomes, X and Y. Autosomal and X counts use non-maternal reads and Y counts use REF and ALT reads.")
        if entry["summary"].get("conclusion"):
            method += t(" Per la valutazione si verificano i minimi di siti informativi sugli autosomi e su X "
                        "e di siti inclusi su Y dopo i filtri e le esclusioni manuali.",
                        " Assessment checks the minimum informative autosomal and X sites and included Y sites "
                        "after filtering and manual exclusions.")
            if "fraction_percent" in entry["summary"]["conclusion"]:
                method += t(" La frazione fetale autosomica è la mediana delle percentuali per sito "
                            "(200 × letture non materne / (N_REF + N_ALT)). La media delle letture "
                            "non materne sugli autosomi resta il denominatore dei rapporti A e B.",
                            " The autosomal fetal fraction is the median of per-site percentages "
                            "(200 × non-maternal reads / (N_REF + N_ALT)). Mean non-maternal reads "
                            "per autosomal site remain the denominator of ratios A and B.")
        elif measures.get("Fetal_sex") in {"F", "M", "Undetermined"}:
            method += t(" Per DNP autosomici, DNP X e SNP Y si applicano le soglie registrate.",
                        " Recorded thresholds apply to autosomal DNPs, X DNPs and Y SNPs.")
        return method
    if module == "contamination":
        count = read_count(measures.get("informative_sites"))
        if count is None:
            return t("La tabella del campione non riporta un conteggio utilizzabile dei siti informativi per la stima.",
                     "The sample table has no usable count of informative sites for the estimate.")
        if count == 0:
            return t("Nessun sito del campione soddisfa i criteri per misurare la quota di letture inattese.",
                     "No site in the sample met the criteria for measuring the proportion of unexpected reads.")
        informative = quantity(count, t("sito informativo", "informative site"), t("siti informativi", "informative sites"))
        if "mean_contamination" not in measures:
            return t(f"La tabella riporta {informative} per questo campione. La quota media di letture inattese non è disponibile.",
                     f"The sample table records {informative}. The mean proportion of unexpected reads is unavailable.")
        return t(f"La stima è la media delle percentuali di letture con l’allele inatteso misurate in {informative} del campione. "
                 "Per ciascun sito si considerano le letture dell’allele di riferimento e dell’allele alternativo.",
                 f"The estimate is the mean percentage of reads carrying the unexpected allele across {informative} in this sample. "
                 "At each site, the denominator counts reads carrying either the reference or the alternative allele.")

    if module == "cpi":
        maternal = read_count(measures.get("N_sites_mother"))
        used = read_count(measures.get("paternal_used_at_median"))
        candidates = read_count(measures.get("N_sites_father"))
        pair = (t("Per la coppia e il pannello selezionati", "For the selected pair and panel")
                if entry.get("cutoff") else t("Per la coppia selezionata", "For the selected pair"))
        maternal_sites = quantity(maternal, t("sito informativo", "informative site"), t("siti informativi", "informative sites"))
        maternal_basis = (t(f"il riepilogo riporta {maternal_sites} nel campione materno.",
                            f"the summary records {maternal_sites} in the maternal sample.")
                          if maternal is not None else
                          t("il numero di siti informativi materni non è disponibile.", "the maternal informative site count is unavailable."))
        if "Include_homozygous_child" in entry["row"]:
            if used is None:
                return t("La coppia non ha una stima utilizzabile alla soglia mediana di letture fetali.",
                         "The pair has no usable estimate at the median fetal read threshold.")
            if used == 0:
                return t(f"{pair}, {maternal_basis} Nessun sito dei gruppi HET e HOM ha contribuito al CPI alla soglia mediana.",
                         f"{pair}, {maternal_basis} No HET or HOM sites contributed to the CPI at the median threshold.")
            het = read_count(entry["row"].get("N_sites_HET_child"))
            hom = read_count(entry["row"].get("N_sites_HOM_child"))
            return t(f"Il confronto alla soglia mediana di letture fetali si basa su {sites(used)}. "
                     f"Di questi, {het} rientrano nel gruppo con feto presunto eterozigote (HET) e {hom} "
                     "nel gruppo con feto presunto omozigote (HOM). Ogni sito conteggiato ha un indice di paternità valido.",
                     f"At the median fetal read threshold, {sites(used)} contributed to the pair’s CPI. "
                     f"The counts for the presumed heterozygous (HET) and homozygous (HOM) fetal groups are {het} and {hom}, respectively. "
                     "Each counted site has a valid paternity index.")
        if used is not None:
            paternal_basis = t(f"Alla soglia mediana di letture fetali, il confronto ha utilizzato {sites(used)} del campione paterno.",
                               f"At the median fetal read threshold, the comparison used {sites(used)} from the paternal sample.")
        elif candidates is not None:
            possible = quantity(candidates, t("sito paterno candidato", "paternal candidate site"), t("siti paterni candidati", "paternal candidate sites"))
            paternal_basis = t(f"Il riepilogo riporta {possible}. La tabella non specifica quanti siti abbiano "
                               "contribuito all’indice alla soglia mediana di letture fetali.",
                               f"The summary records {possible}. The table does not specify how many sites "
                               "contributed to the index at the median fetal read threshold.")
        else:
            paternal_basis = t("Il numero di siti paterni utilizzati alla soglia mediana di letture fetali non è registrato.",
                               "The number of paternal sites used at the median fetal read threshold is unrecorded.")
        return f"{pair}, {maternal_basis} {paternal_basis}"

    count = read_count(measures.get("N_sites"))
    if count is None:
        return t("Il riepilogo del trio non riporta un conteggio utilizzabile dei siti che contribuiscono al confronto.",
                 "The trio summary has no usable count of the sites contributing to the comparison.")
    if count == 0:
        return t("Nessun sito del trio è stato incluso nel calcolo per la selezione indicata.",
                 "No sites from the trio were included in the calculation for this selection.")
    if "CPI" not in measures and "Log10_CPI" not in measures:
        return t(f"Il confronto del trio comprende {sites(count)}. L’indice complessivo non è disponibile.",
                 f"The trio comparison includes {sites(count)}. The combined index is unavailable.")
    return t(f"Per il trio, NewPat ha calcolato l’indice complessivo a partire da {sites(count)}. "
             "Il contributo di ciascun sito deriva dai genotipi osservati e dalle frequenze degli alleli nella popolazione di riferimento.",
             f"NewPat calculated the combined index for this trio from {sites(count)}. "
             "Each site’s contribution uses the observed genotypes and the allele frequencies in the reference population.")


def _case_reviews(record, step_id, module, entry):
    reviews = record.get("locus_reviews", {}).get(step_id, {})
    if module == "contamination":
        sample = entry.get("sample_id")
        return {sample: reviews[sample]} if sample in reviews else {}
    return reviews


def _cases(store, run_id, *, notes=None, snapshot=None):
    record, overview = snapshot if snapshot is not None else store.report_snapshot(run_id)
    failures = [item["message"] for item in record["warnings"] if item.get("code") == "archive.integrity"]
    if failures:
        if notes is not None:
            notes.extend(failures)
        return
    lang = store.language
    for group in overview["modules"]:
        if notes is not None:
            scope = " · ".join(str(x) for x in (group["label"], group["marker"]) if x)
            notes.extend(f"{scope} — {warning}" for warning in group["warnings"])
        files = {item["id"]: item for item in group["files"]}
        for entry in group["entries"]:
            summary = entry["summary"]
            if summary.get("step_status") != "succeeded":
                continue
            source = files[entry["file_id"]]
            if record["integrity_required"] and not source.get("recorded_sha256"):
                if notes is not None:
                    notes.append(_text(lang, "File assente dall’inventario verificato: ",
                                        "File absent from the verified inventory: ") + source["name"])
                continue
            row = entry.get("row", {})
            # A postnatal case is one scalar result per trio. Subset summaries
            # cannot identify the contributing rows of its per-site table.
            if group["module"] == "cpin" and ("Mismatch_probability" not in row or "Analysis" in row):
                continue
            marker = group["marker"] or row.get("Marker_type") or ""
            if row.get("Marker_type") and marker != row["Marker_type"]:
                continue
            family = entry.get("family_id")
            subject = (entry.get("caller_label") or entry.get("sample_label") or entry.get("family_label")
                       or entry.get("label") or source["name"])
            subject = _public_label(subject)
            if family and _public_label(family) != subject:
                subject = f"{_public_label(family)} ({subject})"
            selection = []
            # Named panels are identifiers. Missing-value sentinels apply only to measurements.
            if entry.get("cutoff"):
                selection.append(_text(lang, "Pannello", "Panel") + " " + _panel_label(entry, lang))
            step_id = source.get("step_id") or entry.get("step_id")
            case_id = case_digest(run_id, group, source, entry, subject,
                                  _case_reviews(record, step_id, group["module"], entry))
            selection = " · ".join(selection)
            label = " · ".join(str(s) for s in (group["label"], marker, entry.get("family_context_label"), subject, selection) if s)
            if entry.get("caller_label"):
                label += " · " + case_id[:12]
            case = dict(id=case_id, label=label, module=group["module"], marker=marker, subject=subject,
                        selection=selection, step_id=step_id, file_id=source["id"], row_number=entry.get("row_number"))
            if entry.get("family_context"):
                case["family_context"] = entry["family_context"]
            yield case, group, entry, source


def report_case_options(store, run_id):
    """List completed result rows. Distinct selections never share a report ID."""
    notes = []
    cases = [case for case, *_ in _cases(store, run_id, notes=notes)]
    repeated = Counter(case["label"] for case in cases)
    for case in cases:
        if repeated[case["label"]] > 1:
            row = case["row_number"]
            suffix = f" · {_text(store.language, 'riga', 'row')} {row + 1}" if row is not None else ""
            case["label"] += f" · {case['step_id']}{suffix} · {case['id'][:12]}"
    return {"cases": cases, "notes": notes}


def report_cases(store, run_id):
    return report_case_options(store, run_id)["cases"]


def _outcome(entry, module, language, *, concise):
    def t(it, en):
        return _text(language, it, en)

    summary = entry["summary"]
    measures = {m["key"]: m for m in summary["metrics"]}
    if module == "fetal-sex":
        if verdict := summary.get("conclusion"):
            return verdict["category"], verdict["title"], verdict["explanation"]
        call = measures["Fetal_sex"]
        if not call["available"]:
            return "nonassessable", t("Risultato non disponibile", "Result unavailable"), t(
                "Il riepilogo archiviato non contiene una classificazione riconosciuta.",
                "The archived summary contains no recognized classification.")
        if call["value"] == "Not classified":
            reason = t(
                "I criteri di classificazione devono essere validati per questa combinazione di marcatori. Sono disponibili i conteggi e i rapporti osservati.",
                "Classification criteria need validation for this marker combination. The observed counts and ratios are available.")
            regions = [measures.get(key, {}) for key in ("Marker_autosomes", "Marker_x", "Marker_y")]
            if all(region.get("available") for region in regions):
                a, x, y = [region["value"] for region in regions]
                if a == x == y == "SNP":
                    reason = t("Il motore originale ha registrato i conteggi e i rapporti senza classificare "
                               "questa combinazione. L’archivio non contiene le soglie della frazione fetale.",
                               "The original engine recorded counts and ratios without classifying this "
                               "combination. This archive has no fetal fraction thresholds.")
                reason += t(f" Marcatori utilizzati sugli autosomi ({a}), su X ({x}) e su Y ({y}).",
                            f" Markers used on autosomes ({a}), X ({x}) and Y ({y}).")
            return "nonassessable", t("Sesso fetale non classificato", "Fetal sex not classified"), reason
        if call["value"] == "Undetermined":
            return "inconclusive", t("Sesso fetale indeterminato", "Fetal sex undetermined"), t(
                "I dati del campione non permettono di assegnare il sesso fetale con le soglie utilizzate.",
                "The sample data do not establish fetal sex under the thresholds used.")
        headline = t("Stima del sesso fetale: femminile", "Estimated fetal sex: female") if call["value"] == "F" else t(
            "Stima del sesso fetale: maschile", "Estimated fetal sex: male")
        return "descriptive", headline, t(
            "La stima deriva dai marcatori del DNA libero circolante materno. Le soglie di classificazione sono preliminari.",
            "This estimate uses markers from maternal cell-free DNA. The classification thresholds are preliminary.")
    if module in {"cpi", "cpin"}:
        verdict = summary["conclusion"]
        explanation = verdict["explanation"]
        band = summary.get("guide_band")
        if band and not concise:
            # The decision also requires a negative or positive log index.
            # Zero always belongs to the inconclusive range, even if both
            # configured thresholds are on the same side of it.
            lower = _display(min(Decimal(0), Decimal(band["lower"])), {}, language)
            upper = _display(max(Decimal(0), Decimal(band["upper"])), {}, language)
            if band.get("exclude_at_lower") or band.get("include_at_upper"):
                left = "<" if band["exclude_at_lower"] else "≤"
                right = "<" if band["include_at_upper"] else "≤"
                interval = f"{lower} {left} log₁₀(CPI) {right} {upper}"
                explanation += t(f" L’intervallo inconclusivo è definito da {interval}.",
                                 f" The inconclusive interval is defined by {interval}.")
            else:
                explanation += t(f" Intervallo inconclusivo del log₁₀(CPI), estremi inclusi: [{lower}, {upper}].",
                                 f" Inconclusive log₁₀(CPI) range, including both bounds: [{lower}, {upper}].")
        return verdict["category"], verdict["title"], explanation
    primary = "mean_contamination" if module == "contamination" else "assigned"
    selected = measures[primary]
    valid = selected["available"]
    value = _display(selected["value"], selected, language, concise=concise, guides=summary.get("guide_band"))
    if not valid:
        if module == "contamination" and _number(measures["informative_sites"]["value"]) == 0:
            return "nonassessable", t("Risultato non disponibile", "Result unavailable"), t(
                "Il numero di siti utilizzabili è insufficiente per questo confronto.",
                "There are insufficient usable sites for this analysis.")
        return "nonassessable", t("Risultato non disponibile", "Result unavailable"), t(
            "I dati registrati per questa analisi non permettono di riportare una stima utilizzabile.",
            "The data recorded for this analysis do not provide a usable estimate.")
    if primary == "assigned":
        total = measures["site_count"]["value"]
        site_it = "sito" if value == "1" else "siti"
        site_en = "site" if str(total) == "1" else "sites"
        return "descriptive", t(f"Genotipo determinato in {value} {site_it} su {total}",
                                f"Genotype determined at {value} of {total} {site_en}"), t(
            "Il genotipo descrive la combinazione di alleli osservata nel campione in una posizione del DNA.",
            "The genotype describes the combination of alleles observed in the sample at a position in its DNA.")
    if primary == "mean_contamination":
        return "descriptive", t(f"Contaminazione media stimata: {value}", f"Estimated mean contamination: {value}"), t(
            "La stima si basa sulle letture inattese nei siti informativi del campione.",
            "The estimate uses unexpected reads at informative sites in this sample.")


def _number(value):
    try:
        number = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _chart(title, kind, x_label, y_label, data):
    return {"title": title, "kind": kind, "x_label": x_label, "y_label": y_label,
            "points": [{"label": str(label), "x": x, "y": y} for label, x, y in data]} if data else None


def _prenatal_components(lang, entry, result, read_table):
    """Read the two recorded contributions at the reported median threshold and its panel-specific site table."""
    row = entry["row"]
    def t(it, en):
        return _text(lang, it, en)
    points = [(category, i, _number(row.get(f"Log10_CPI_{category}_child")))
              for i, category in enumerate(("HET", "HOM"))]
    if _number(row.get("CPI_medianFF")) is not None and all(value is not None for _, _, value in points):
        chart = _chart(t("Contributi al CPI alla soglia mediana", "CPI contributions at the median threshold"),
                       "bar", "", "log₁₀(CPI)", points)
        chart["caption"] = t("HET indica i siti con feto presunto eterozigote. HOM indica quelli con feto presunto omozigote. "
                             "Quando attivo, il contributo HOM è costante a tutte le soglie.",
                             "HET denotes presumed heterozygous fetal sites. HOM denotes presumed homozygous fetal sites. "
                             "When enabled, the HOM contribution is constant across thresholds.")
        result.setdefault("charts", []).append(chart)
    if row.get("Include_homozygous_child") != "TRUE":
        return
    result["notes"].append(t("L’analisi comprende la modalità sperimentale per i siti con feto presunto omozigote.",
                             "The analysis used the experimental option for presumed homozygous fetal sites."))
    if not entry.get("site_file_id"):
        result["notes"].append(t("Tabella dei siti HOM non disponibile per la coppia e il pannello selezionati.",
                                 "HOM site table unavailable for the selected pair and panel."))
        return
    table = read_table(entry["site_file_id"])
    columns = {col["key"]: col for col in table["columns"]}
    keys = [key for key in ("chr", "pos", "pos1", "pos2", "Paternal_allele", "Paternity_Index") if key in columns]
    if "Paternity_Index" not in keys:
        raise ValueError("Missing site PI.")
    result["tables"] = [result["table"]] if result["table"] else []
    result["tables"].append({
        "title": table["file"]["label"], "columns": [columns[k]["label"] for k in keys],
        "rows": [[_display(row[k], columns[k], lang) for k in keys] for row in table["rows"]],
        "note": t(f"Righe mostrate: {len(table['rows'])} di {table['total']}.",
                  f"Rows shown: {len(table['rows'])} of {table['total']}.")})


def _prenatal_chart(curve, band, notes, t):
    rows = curve["rows"]
    if not rows:
        return None
    points = [(r.get("Iteration"), _number(r.get("Iteration")), _number(r.get("log_CPI"))) for r in rows]
    if (any(x is None or y is None for _, x, y in points)
            or any(b[1] - a[1] != 1 for a, b in zip(points, points[1:]))):
        notes.append(t("La curva contiene soglie o valori non utilizzabili. Consulta la tabella originale.",
                       "The curve contains unavailable thresholds or values. See the original table."))
        return None

    median = curve["file"].get("median_fetal_reads")
    shown = sample_cpi_curve(points, median, band, _MAX_CURVE_POINTS)
    if not shown:
        notes.append(t("Il grafico ometterebbe soglie in prossimità dei valori di riferimento. Consulta la curva completa in NewPat.",
                       "The chart would require skipping thresholds where the index crosses a reference value. "
                       "View the full curve in NewPat."))
        return None
    sampled = len(shown) < len(rows)
    chart = _chart(t("Indice per soglia di letture fetali", "Index by fetal read threshold"),
                   "scatter" if sampled else "line",
                   t("Letture fetali minime", "Minimum fetal reads"), "log₁₀(CPI)", shown)
    caption = []
    if sampled:
        caption.append(t(f"Sono mostrate {len(shown)} soglie su {len(rows)}, compresi minimo e massimo. "
                         "Consulta la curva completa in NewPat.",
                         f"Showing {len(shown)} of {len(rows)} thresholds, including the minimum and maximum. "
                         "View the full curve in NewPat."))
    if median is not None and any(x == median for _, x, _ in shown):
        chart["median_x"] = median
        caption.append(t(f"Il cerchio indica la soglia mediana di {median} letture.",
                         f"The ring marks the median threshold of {median} reads."))
    if caption:
        chart["caption"] = " ".join(caption)
    return chart


def _caller_preview(table, sample, excluded):
    """Apply verified decisions to the PDF table and chart, leaving archived cells intact."""
    def display_row(row):
        first = read_count(row.get("pos", row.get("pos1")))
        last = read_count(row["pos2"]) if "pos2" in row else first
        if (sample, row.get("chr"), first, last) in excluded:
            return {**row, "total_count": None}
        return row

    return {**table, "rows": [display_row(row) for row in table["rows"]]}


def _details(lang, case, entry, result, read_table, excluded):
    def t(it, en):
        return _text(lang, it, en)

    module = case["module"]
    overview_metrics = {m["key"]: m for m in entry["summary"]["metrics"]}
    if module == "fetal-sex":
        points = []
        for i, (key, label) in enumerate((("MFF_A", t("Autosomi", "Autosomes")), ("MFF_X", "X"), ("MFF_Y", "Y"))):
            value = _number(overview_metrics[key]["value"])
            if value is not None:
                points.append((label, i, value))
        result["chart"] = _chart(t("Letture medie per sito", "Mean reads per site"), "bar", "",
                                 t("Letture", "Reads"), points)
        if result["chart"]:
            result["chart"]["caption"] = t(
                "Sugli autosomi e su X si contano le letture non materne. Su Y si contano le letture REF e ALT.",
                "Autosomal and X counts include non-maternal reads. Y counts include REF and ALT reads.")
        result["tables"] = []
        autosomal_counts = (("N_REF", "N_ALT", "fetal_reads")
                            if "Median_fetal_fraction_percent" in overview_metrics else ("fetal_reads",))
        site_files = (("Autosomal_informative_sites.txt", "Marker_autosomes", autosomal_counts),
                      ("X_informative_sites.txt", "Marker_x", ("fetal_reads",)),
                      ("Y_sites.txt", "Marker_y", ("Y_reads", "Included")))
        for name, marker_key, counts in site_files:
            file_id = entry["site_tables"].get(name)
            if not file_id:
                result["notes"].append(t("Tabella dei siti non disponibile", "Site table unavailable") + f" ({name}).")
                continue
            try:
                table = read_table(file_id)
                columns = {col["key"]: col for col in table["columns"]}
                coordinates = tuple(key for key in ("pos", "pos1", "pos2") if key in columns)
                marker = {("pos",): "SNP", ("pos1", "pos2"): "DNP"}.get(coordinates)
                if marker is None or entry["row"].get(marker_key, marker) != marker:
                    raise ValueError("Inconsistent site coordinates.")
                keys = ("chr", *coordinates, *counts)
                if not all(key in columns for key in keys):
                    raise ValueError("Missing site columns.")
                result["tables"].append({
                    "title": table["file"]["label"],
                    "columns": [columns[k]["label"] for k in keys],
                    "rows": [[_display(row[k], columns[k], lang) for k in keys] for row in table["rows"]],
                    "note": t(f"Righe mostrate: {len(table['rows'])} di {table['total']}.",
                              f"Rows shown: {len(table['rows'])} of {table['total']}.")})
            except (OSError, ValueError):
                result["notes"].append(t("Impossibile verificare o leggere la tabella dei siti",
                                         "Unable to verify or read the site table") + f" ({name}).")
        return
    count_keys = (("hom_ref", "heterozygous", "hom_alt", "unassigned") if module in {"dnp-call", "snp-call"} else
                  ("Matching_sites", "Mismatching_sites", "No_obligatory_allele_sites") if module == "cpin" else ())
    if count_keys:
        counts = [overview_metrics[k] for k in count_keys if k in overview_metrics]
        if counts and all(_number(m["value"]) is not None for m in counts):
            title = t("Genotipi osservati", "Observed genotypes") if module.endswith("-call") else t("Confronto dei siti paterni", "Paternal site comparison")
            result["chart"] = _chart(title, "bar", "", t("Numero di siti", "Site count"),
                                     [(m["label"], i, _number(m["value"])) for i, m in enumerate(counts)])
    if module == "cpi" and len(entry.get("curve_file_ids", [])) == 1:
        table = read_table(entry["curve_file_ids"][0], curve=True)
        result["chart"] = _prenatal_chart(table, entry["summary"].get("guide_band"), result["notes"], t)
        keys = (("Iteration", "log_CPI", "N_sites_HET_child", "N_sites_HOM_child")
                if "Include_homozygous_child" in entry["row"] else
                ("Iteration", "log_CPI", "InfSites_mother", "InfSites_father"))
    else:
        if module == "cpi":
            return
        file_id = entry.get("site_file_id") if not module.endswith("-call") else entry["file_id"]
        if not file_id:
            if module == "cpin":
                result["notes"].append(t("La tabella dei contributi per locus del trio non è disponibile.",
                                         "The trio’s per-locus contribution table is unavailable."))
            return
        table = read_table(file_id)
        if module.endswith("-call") and excluded:
            table = _caller_preview(table, entry["sample_id"], excluded)
        keys = ("chr", "pos1", "pos2", "pos", "GT", "total_count") if module.endswith("-call") else (
            ("chr", "pos1", "pos2", "pos", "contamination") if module == "contamination" else
            ("chr", "pos1", "pos2", "pos", "Status", "Paternity_Index"))
    columns = {c["key"]: c for c in table["columns"]}
    keys = [key for key in keys if key in columns]
    rows = table["rows"] if module == "cpin" else table["rows"][:_PREVIEW_ROWS]
    if module == "cpin":
        required = {"chr", "Status", "Paternity_Index"}
        required.update(("pos1", "pos2") if case["marker"] == "DNP" else ("pos",))
        if not required.issubset(keys):
            raise ValueError("Missing postnatal site columns.")
    if not keys or not rows:
        return
    title = (t("Soglie della curva", "Curve thresholds") if "Iteration" in keys else
             t("Dettaglio dei siti", "Site details"))
    if module == "cpin":
        title = t("Contributo di ciascun locus al CPI postnatale", "Contribution of each locus to the postnatal CPI")
    result["table"] = {"title": title, "columns": [columns[k]["label"] for k in keys],
                       "rows": [[_display(row.get(k), columns[k], lang) for k in keys] for row in rows],
                       "note": t(f"Righe mostrate: {len(rows)} di {table['total']}.", f"Rows shown: {len(rows)} of {table['total']}.")}
    if module == "contamination" and "contamination" in keys:
        points = []
        for i, row in enumerate(rows):
            value = _number(row.get("contamination"))
            if value is not None and 0 <= value <= 1:
                points.append((site_label(row, i + 1, lang == "en"), i, value * 100))
        result["chart"] = _chart(t("Contaminazione nei siti mostrati", "Contamination at the sites shown"), "bar", "", "%", points)
    if module == "cpin":
        # The chart remains a labelled preview. The table above includes every row.
        table = {**table, "rows": rows[:_PREVIEW_ROWS]}
    result["charts"] = detail_charts(module, table, lang)


def build_report(store, run_id, case_id, *, detailed=False):
    lang = store.language
    def t(it, en):
        return _text(lang, it, en)

    notes = []
    snapshot = store.report_snapshot(run_id)
    record, _ = snapshot
    selected = next((row for row in _cases(store, run_id, notes=notes, snapshot=snapshot) if row[0]["id"] == case_id), None)
    if selected is None:
        message = t("Seleziona un risultato completato. Aggiorna l’elenco se l’esperimento è cambiato.",
                    "Select a completed result. Refresh the list if the experiment has changed.")
        raise ValueError(" ".join([message, *notes]))
    return _build_selected_report(store, run_id, selected, record, detailed=detailed)


def _manual_exclusions(record, case, entry, family):
    """Only receipt-verified selections for this result, once per family locus."""
    reviews = _case_reviews(record, case["step_id"], case["module"], entry)
    if not reviews:
        return []
    if case["module"] in {"cpi", "cpin"}:
        if not family:
            raise ValueError("Missing family for a reviewed CPI result.")
        members = [family.get(role) for role in ("mother", "father", "child")]
    elif case["module"] in {"contamination", "fetal-sex"}:
        members = reviews  # One sample, possibly across multiple regions.
    else:
        return []
    sites = {}
    for member in members:
        for key, reason in exclusion_reasons(reviews.get(member, {})).items():
            chrom, *positions = key
            marker = "SNP" if len(positions) == 1 else "DNP"
            coordinate = f"{chrom}:" + "–".join(map(str, positions))
            sites.setdefault((prefix_alias(chrom), *positions), [coordinate, marker, reason])
    return list(sites.values())


@dataclass
class IdentityReportTables:
    """Read each verified decision table once per PDF, even for shared parents."""
    by_file: dict = field(default_factory=dict)
    size: int = 0
    printed: int = 0

    def select(self, store, run_id, descriptor, members, detailed):
        lang = store.language
        limit = _text(lang,
            "Il rapporto può includere fino a 20.000 decisioni e 16 MiB di tabelle sull’identità delle letture. "
            "Seleziona meno risultati o consulta le tabelle complete nell’archivio.",
            "A report can include up to 20,000 read identity decisions and 16 MiB of decision tables. "
            "Select fewer results or consult the full tables in the archive.")
        invalid = _text(lang, "Tabella delle decisioni sull’identità delle letture non valida.",
                        "Invalid read identity decision table.")
        key = descriptor["id"]
        if key not in self.by_file:
            self.size += descriptor["size_bytes"]
            if self.size > _MAX_IDENTITY_BYTES:
                raise ValidationError(limit)
            table = store.report_table(run_id, descriptor, limit=_MAX_IDENTITY_ROWS, require_digest=True)
            if table["total"] != len(table["rows"]):
                raise ValidationError(limit)
            grouped = {}
            for row in table["rows"]:
                try:
                    native, chrom = row["sample"], row["chr"]
                    first, last, position = (int(row[k]) for k in ("pos1", "pos2", "position"))
                    reason, action = row["reason"], row["action"]
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValidationError(invalid) from exc
                if (not native or not chrom or first < 2 or last - first not in (0, 1)
                        or not first - 1 <= position <= last + 1
                        or reason not in READ_IDENTITY_REASONS or action not in READ_IDENTITY_ACTIONS
                        or reason == "missing_qname" and action != "exclude_marker"):
                    raise ValidationError(invalid)
                grouped.setdefault(native, []).append((chrom, first, last, position, reason, action))
            if not grouped:
                raise ValidationError(invalid)
            self.by_file[key] = grouped
        grouped = self.by_file[key]
        # Fetal sex has a single maternal result per step, with potentially
        # different input identifiers for the three regions.
        if members is None:
            members = {sample: sample for sample in sorted(grouped)}
        if detailed:
            self.printed += sum(len(grouped.get(name, ())) for name in members)
            if self.printed > _MAX_IDENTITY_ROWS:
                raise ValidationError(limit)
        return [(sample, *row) for name, sample in members.items() for row in grouped.get(name, ())]


def _identity_members(case, entry, source, family, workflow, lang):
    module = case["module"]
    if module == "fetal-sex":
        return None
    invalid = _text(lang, "La tabella delle decisioni non è associabile ai campioni del risultato.",
                    "The read identity table cannot be matched to the result samples.")
    if module in {"cpi", "cpin"}:
        roles = ("mother", "father", "child") if module == "cpin" else ("mother", "father")
        if not family or not all(family.get(role) for role in roles):
            raise ValidationError(invalid)
        return {family[r]: family[r] for r in roles}
    sample = entry.get("sample_id")
    native = sample
    if module == "dnp-call":
        native = source.get("native_name")
    elif module == "snp-call":
        native = "sample_0001"
    elif workflow == "contamination":  # Standalone output preserves the native stem.
        native = entry["row"].get("individuo")
    if not sample or not native:
        raise ValidationError(invalid)
    return {native: sample}


def _identity_table(events, lang):
    def t(it, en):
        return _text(lang, it, en)

    rows = []
    for sample, chrom, first, last, position, reason, action in events:
        marker = "SNP" if first == last else "DNP"
        locus = f"{_public_label(chrom)}:{first}" + (f"–{last}" if marker == "DNP" else "")
        rows.append([_public_label(sample), marker, locus, str(position),
                     t(*READ_IDENTITY_REASONS[reason]), t(*READ_IDENTITY_ACTIONS[action])])
    return {"title": t("Identità delle letture", "Read identity"),
            "columns": [t("Campione", "Sample"), t("Marcatore", "Marker"), t("Coordinate", "Coordinates"),
                        t("Posizione interessata", "Affected position"), t("Motivo", "Reason"), t("Azione", "Action")],
            "rows": rows,
            "note": t("Le posizioni interessate possono includere le basi adiacenti. "
                      "L’omissione di un gruppo incompleto non esclude da sola il marcatore.",
                      "Affected positions can include flanking bases. "
                      "Omitting an incomplete group alone does not exclude the marker.")}


def _frequency_table(table, usage, lang):
    """Keep the original signed decimal, including differences smaller than a float ULP."""
    def t(it, en):
        return _text(lang, it, en)

    prenatal = "count_at_median" in usage
    columns = [t("Cromosoma", "Chromosome"), t("Posizione 1", "Position 1"), t("Posizione 2", "Position 2"),
               "REF", "ALT", t("Scarto da 1", "Difference from 1")]
    if prenatal:
        columns.append(t("Soglie", "Thresholds"))
    rows = []
    median = 0
    try:
        for site in table["rows"]:
            row = [_public_label(site[k]) for k in ("chr", "pos1", "pos2")]
            row.extend(_display(site[k].replace(",", "."), {}, lang)
                       for k in ("Ref_f.pop", "Alt_f.pop", "Frequency_delta"))
            if prenatal:
                used = {"TRUE": True, "FALSE": False}[site["Used_at_median"]]
                median += used
                row.append(t("Alla mediana", "At median") if used else
                           t("Solo ad altre soglie", "Only at other thresholds"))
            rows.append(row)
        if len(rows) != usage["count"] or median != usage.get("count_at_median", 0):
            raise ValueError
    except (KeyError, ValueError) as exc:
        raise ValidationError(t("La tabella degli scostamenti DNP non corrisponde al riepilogo.",
                                "The DNP frequency differences do not match the summary.")) from exc
    return {"title": table["file"]["label"], "columns": columns, "rows": rows,
            "note": t("Lo scarto è REF + ALT − 1. Il calcolo usa le frequenze di popolazione originali.",
                      "The difference is REF + ALT − 1. The calculation uses the original population frequencies.")}


def _build_selected_report(store, run_id, selected, record, *, detailed, postnatal_sites=None,
                           frequency_tables=None, table_digests=None, identity_tables=None):
    lang = store.language
    def t(it, en):
        return _text(lang, it, en)

    case, group, entry, source = selected
    case_id = case["id"]
    step_id = case["step_id"]
    if not any(s["id"] == step_id and s["status"] == "succeeded" for s in record["steps"]):
        raise ValueError(t("La fase selezionata non è completata.", "The selected step has not completed."))
    guide_note = entry["summary"].get("guide_note")
    concise = not detailed and not guide_note and case["module"] != "cpin"
    metrics = {m["key"]: _pair(m["label"], _display(m["value"], m, lang, concise=concise,
                                                   guides=entry["summary"].get("guide_band")))
               for m in entry["summary"]["metrics"]}
    for metric in entry["metrics"]:
        if metric["key"] not in metrics:
            metrics[metric["key"]] = _pair(metric["label"], _display(metric["value"], metric, lang))
    facts = {"fetal-sex": ("Median_fetal_fraction_percent", "N_A_sites", "N_X_sites", "N_Y_sites_used"),
             "cpi": ("CPI_medianFF", "paternal_used_at_median", "Median_fetal_fraction_percent"),
             "cpin": ("CPI", "Log10_CPI", "N_sites"), "contamination": ("mean_contamination", "informative_sites"),
             "dnp-call": ("assigned", "site_count", "unassigned"), "snp-call": ("assigned", "site_count", "unassigned")}
    if (case["module"] == "cpin" and not entry["summary"]["metrics"][0]["available"]
            and entry["summary"]["metrics"][1]["available"]):
        facts["cpin"] = ("Log10_CPI", "N_sites")
    if not detailed and case["module"] in {"cpi", "cpin"}:
        facts["cpi"] = ("CPI_medianFF", "paternal_used_at_median") if guide_note else ("paternal_used_at_median",)
        if not guide_note:
            facts["cpin"] = ("Log10_CPI", "N_sites")
        key = "N_sites" if case["module"] == "cpin" else "paternal_used_at_median"
        if key in metrics:
            metrics[key] = _pair(t("Posizioni del DNA confrontate", "DNA positions compared"), metrics[key]["value"])
    category, headline, explanation = _outcome(entry, case["module"], lang, concise=not detailed)
    if record["status"] != "succeeded":
        explanation += t(" La fase selezionata è completata; l’esperimento nel suo insieme non risulta completato.",
                         " The selected step completed; the overall experiment is not recorded as completed.")
    result = {"language": lang, "case_id": case_id, "run_id": run_id, "run_name": _public_label(record["name"]), "date": record.get("finished_at") or "",
              "version": record.get("version") or "", "workflow": case["module"], "module": group["label"], "marker": case["marker"],
              "subject": case["subject"], "selection": case["selection"], "outcome_category": category, "headline": headline, "explanation": explanation,
              "facts": [metrics[k] for k in facts[case["module"]] if k in metrics], "metrics": [], "chart": None,
              "table": None, "notes": []}
    # Keep the native outcome even if a long explanation is omitted from the short PDF.
    native_note = (entry["summary"].get("conclusion") or {}).get("native_note")
    for note in (source.get("verification_note"), guide_note, native_note):
        if note and note not in result["notes"]:
            result["notes"].append(note)
    family = next((f for f in record["families"] if f["id"] == entry.get("family_id") and f["step_id"] == step_id
                   and f["native_id"] == entry.get("native_family")), None)
    result["subjects"] = []
    if family:
        labels = {sample["id"]: sample["label"] for sample in record["samples"]}
        for role, it, en in (("mother", "Campione materno", "Maternal sample"),
                             ("father", "Presunto padre", "Alleged father"), ("child", "Figlio", "Child")):
            sample_id = family.get(role)
            if sample_id:
                label = _public_label(labels.get(sample_id, sample_id))
                identifier = _public_label(sample_id)
                if identifier != label and not label.startswith(identifier + " · "):
                    label = f"{identifier} · {label}"
                result["subjects"].append(_pair(t(it, en), label))
    if result["subjects"]:
        result["subject"] = _public_label(entry["family_id"])
    elif entry.get("family_context"):
        result["subjects"] = [_pair(t("Contesto familiare", "Family context"), entry["family_context_label"])]
    elif entry.get("native_family") and _public_label(entry["native_family"]) != result["subject"]:
        result["subjects"] = [_pair(t("Identificativo nella tabella", "Identifier in the source table"),
                                    _public_label(entry["native_family"]))]
    exclusions = _manual_exclusions(record, case, entry, family)
    if exclusions:
        count = _pair(t("Loci esclusi manualmente", "Manually excluded loci"), len(exclusions))
        result["facts"].append(count)
        metrics["manual_exclusions"] = count
    events = []
    excluded = set()
    if audit := group.get("read_identity", {}).get(step_id):
        members = _identity_members(case, entry, source, family, record["workflow"], lang)
        events = (identity_tables or IdentityReportTables()).select(store, run_id, audit, members, detailed)
        if table_digests is not None:
            table_digests[audit["relative_path"]] = audit["recorded_sha256"]
    if events:
        # Count each sample-marker pair once, even if several positions are
        # ambiguous or a second name had only incomplete support.
        excluded = {e[:4] for e in events if e[-1] == "exclude_marker"}
        partial = {e[:4] for e in events} - excluded
        # Older archives can carry a decision file without the portable column.
        if excluded and case["module"].endswith("-call") and entry.get("read_observations") is not None:
            entry = {**entry, "read_observations": None}
            metrics["read_observations"] = _pair(metrics["read_observations"]["label"],
                                                  t("Non disponibile", "Unavailable"))
        count = _pair(t("Identità delle letture per campione", "Read identity by sample"),
                      t(f"Siti non valutabili {len(excluded)} · altri siti con gruppi omessi {len(partial)}",
                        f"Unavailable sites {len(excluded)} · other sites with groups omitted {len(partial)}"))
        result["facts"].append(count)
        metrics["read_identity"] = count
    usage = entry.get("dnp_frequency_usage")
    if usage:
        warning = entry["summary"]["frequency_warning"]
        result["facts"].append(warning)
        metrics["dnp_frequency_usage"] = warning
        if table_digests is not None:
            descriptor = next(f for f in group["files"] if f["id"] == usage["file_id"])
            table_digests[descriptor["relative_path"]] = usage["sha256"]
    if not detailed:
        return result
    result["result_basis"] = _result_basis(case, entry, lang)
    result["archive_entry"] = _archive_entry(entry, lang)
    for k, value in entry.get("row", {}).items():
        if k == "Classification_status" and "fraction_percent" in entry["summary"].get("conclusion", {}):
            continue  # This is the native engine status, available in the original table.
        if k in FIELDS and k not in metrics and k not in {"Trio", "Pair", "Analysis", "Cutoff", "Marker_type", "individuo"}:
            column = column_description(k, language=lang, headers=entry["row"])
            metrics[k] = _pair(column["label"], _display(value, column, lang))
    result["metrics"] = list(metrics.values())
    if group["warnings"] or any(w.get("step_id") in (None, "", step_id) for w in record["warnings"]):
        result["notes"].append(t("L’esperimento contiene avvisi. Consulta i dettagli della fase in NewPat.",
                                 "The experiment contains warnings. Review the step details in NewPat."))
    files = {item["id"]: item for item in group["files"]}

    def read_table(file_id, *, curve=False):
        descriptor = files[file_id]
        if case["module"] == "cpin":
            budget = postnatal_sites or ReportTableBudget()
            table = budget.read(store, run_id, descriptor, record["integrity_required"])
        else:
            table = store.report_table(run_id, descriptor, limit=_PREVIEW_ROWS, curve=curve,
                                       require_digest=record["integrity_required"])
        if table_digests is not None and descriptor.get("recorded_sha256"):
            table_digests[descriptor["relative_path"]] = descriptor["recorded_sha256"]
        return table

    try:
        _details(lang, case, entry, result, read_table, excluded)
        if case["module"] == "cpi" and "Include_homozygous_child" in entry["row"]:
            _prenatal_components(lang, entry, result, read_table)
    except (OSError, ValueError):
        result["notes"].append(t("Il dettaglio per sito o per soglia non è disponibile nell’archivio.",
                                 "Site or threshold details are unavailable in the archive."))
    result["charts"] = ([result["chart"]] if result["chart"] else []) + result.get("charts", [])
    if usage:
        budget = frequency_tables or ReportTableBudget(frequency_tables=True)
        table = budget.read(store, run_id, files[usage["file_id"]], require_digest=True)
        result.setdefault("tables", [result["table"]] if result["table"] else []).append(
            _frequency_table(table, usage, lang))
    if events:
        result.setdefault("tables", [result["table"]] if result["table"] else []).append(_identity_table(events, lang))
    if exclusions:
        has_reasons = any(reason for _, _, reason in exclusions)
        scope = t("Famiglia", "Family") if family else t("Campione", "Sample")
        columns = [t("Coordinate", "Coordinates"), t("Marcatore", "Marker"), scope]
        if has_reasons:
            columns.append(t("Motivazione", "Reason"))
        rows = [[coordinate, marker, result["subject"], *([reason] if has_reasons else [])]
                for coordinate, marker, reason in exclusions]
        result.setdefault("tables", [result["table"]] if result["table"] else []).append({
            "title": t("Esclusioni manuali", "Manual exclusions") + " · " + result["module"],
            "columns": columns, "rows": rows})
    return result
