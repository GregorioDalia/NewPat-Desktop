"""Build the desktop overview from the files recorded for this experiment only."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from heapq import merge
from itertools import islice
import math
from pathlib import Path

from newpat.desktop.fetal_interpretation import fetal_settings, interpret_fetal
from newpat.desktop.result_fields import (
    FIELDS, MODULE_LABELS, column_description, display_metric, marker_types,
    prenatal_support_fields, read_count, summary_metric, translation,
)
from newpat.desktop.result_files import (
    case_digest, family_label, family_lookup, is_prenatal_curve, public_label, read_result_json, scoped_path,
)
from newpat.desktop.result_tables import open_table

_SUMMARIES = {
    "fetal-sex": ("Fetal_sex_summary.txt", "fetal_sex"),
    "contamination": ("contamination_summary.txt", "contamination"),
    "cpi": ("Summary_FetalFraction_CPI.csv", "prenatal_cpi"),
    "cpin": ("Summary_Postnatal_CPI.txt", "postnatal_cpi"),
}


@dataclass(frozen=True)
class _CpiGuides:
    lower: Decimal
    upper: Decimal
    exclude_at_lower: bool
    include_at_upper: bool


def _cpi_guides(run, descriptor, workflow, language):
    """Return verified step-specific guides or a reportable reason for their absence."""
    if descriptor is None:
        return None, translation((
            "scientific-settings.json manca. Le soglie per interpretare il CPI non sono disponibili.",
            "scientific-settings.json is missing. The thresholds for interpreting the CPI are unavailable."
        ), language)
    if descriptor.get("recorded_sha256") is None:
        return None, translation((
            "Manca l’impronta SHA-256 di scientific-settings.json. Le soglie per interpretare il CPI non sono verificabili.",
            "The archive has no SHA-256 digest for scientific-settings.json. The thresholds for interpreting the CPI cannot be verified."
        ), language)
    try:
        path = scoped_path(run, descriptor["relative_path"], file=True)
        settings = read_result_json(path, max_bytes=4 * 1024 * 1024, parse_float=Decimal,
                         expected_sha256=descriptor["recorded_sha256"])
        if (type(settings.get("schema_version")) is int and settings["schema_version"] == 1
                and settings.get("workflow") == workflow):
            params = settings["parameters"]
            values = [params[name] for name in ("log_cpi_lower", "log_cpi_upper")]
            # Older archives always kept both bounds inconclusive. A partially
            # recorded policy cannot safely be interpreted as a legacy record.
            keys = ("log_cpi_exclude_at_lower", "log_cpi_include_at_upper")
            flags = [params[name] for name in keys] if any(name in params for name in keys) else [False, False]
            if all(type(value) in (int, Decimal) for value in values) and all(type(flag) is bool for flag in flags):
                lower, upper = map(_finite_log, values)
                if lower is not None and upper is not None and lower < upper:
                    return _CpiGuides(lower, upper, *flags), None
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation):
        pass
    return None, translation((
        "Le soglie in scientific-settings.json non hanno superato la verifica. Il CPI non può essere classificato.",
        "The thresholds in scientific-settings.json failed verification. The CPI cannot be classified."
    ), language)


def _finite_log(value, *, verified_decimal=False):
    # R writes both limits and estimates as round-trip binary64 numbers.
    # Canonicalize both sides identically without merging adjacent doubles.
    try:
        number = float(value)
        if not math.isfinite(number):
            return None
        if verified_decimal:
            # The engine resolved a boundary using original decimal factors.
            # Converting back to a double could erase a sub-ulp difference.
            return Decimal(value)
        if number == 0 and Decimal(value) != 0:
            return None
        return Decimal(str(number).removesuffix(".0"))
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None


def _cpi_result(row, workflow, marker, guides, guide_note, language, *, summary_note=None, run=None, curve=None):
    """Provide one classification and explanation to both the desktop and PDF."""
    def t(it, en):
        return translation((it, en), language)

    def result(category, title, explanation, *, band=None, note=None):
        data = {"guide_band": band, "conclusion": {"category": category, "title": title, "explanation": explanation}}
        if note:
            data["guide_note"] = note
        return data

    unavailable = t("Conclusione sulla paternità non disponibile", "Paternity conclusion unavailable")
    if summary_note:
        return result("nonassessable", unavailable, summary_note, note=summary_note)
    prenatal = workflow == "cpi"
    support = prenatal_support_fields(row) if prenatal else ("N_sites",)
    log_key = ("Log10_CPI_medianFF" if "Log10_CPI_medianFF" in row else "CPI_medianFF") if prenatal else "Log10_CPI"
    refined = not prenatal and row.get("Log10_CPI_native", "NA") != "NA"
    estimate = _finite_log(row.get(log_key), verified_decimal=refined)
    counts = [read_count(row.get(key)) for key in support]
    if row.get("Marker_type", marker) != marker:
        return result("nonassessable", unavailable, t("Il tipo di marcatore nel riepilogo è discordante.",
                                                      "The marker type in the summary is inconsistent."))
    if not prenatal and estimate is None and _finite_log(row.get("CPI")) is not None:
        return result("nonassessable", unavailable, t("Manca il logaritmo necessario per interpretare l’indice archiviato.",
                                                      "The archived index lacks the log value required for interpretation."))
    if estimate is None or 0 in counts:
        if prenatal and counts[0] == 0:
            reason = t("Nessun sito materno informativo permette di determinare la soglia mediana di letture fetali.",
                       "No informative maternal site establishes the median fetal read threshold.")
        elif prenatal and counts[-1] == 0:
            reason = t("Nessun sito paterno utilizzabile contribuisce all’indice alla soglia mediana.",
                       "No usable paternal site contributes to the index at the median threshold.")
        elif not prenatal and counts[0] == 0:
            reason = t("Nessun sito del trio ha superato i filtri per il calcolo del CPI.",
                       "No sites from the trio passed the filters for the CPI calculation.")
        else:
            reason = t("Il riepilogo non contiene un log₁₀(CPI) finito per questo confronto.",
                       "The summary contains no finite log₁₀(CPI) for this comparison.")
        return result("nonassessable", t("CPI NON CALCOLABILE", "CPI NOT CALCULABLE"), reason)
    if guide_note:
        return result("nonassessable", unavailable, guide_note, note=guide_note)
    if guides is None or None in counts:
        return result("nonassessable", unavailable, t("L’archivio non fornisce le soglie o il numero di siti necessari alla classificazione.",
                                                      "The archive lacks the thresholds or site counts required for classification."))
    lower, upper = guides.lower, guides.upper
    if prenatal and log_key == "CPI_medianFF" and any(abs(estimate - limit) <= Decimal("0.0005") for limit in (lower, upper)):
        # A previous release published only three decimal places in the summary.
        exact = _archived_median_log(run, curve, language)
        # Legacy write.table() serialized curve doubles to 15 significant digits.
        # A printed value on a bound is not evidence that the underlying double was equal.
        if (exact is None or abs(exact - estimate) > Decimal("0.0005")
                or any(abs(exact - limit) <= Decimal(5).scaleb(exact.adjusted() - 15) for limit in (lower, upper))):
            reason = t("Il valore archiviato è arrotondato a tre decimali. I dati conservati non distinguono con sufficiente precisione il risultato dal limite. Per classificarlo occorre rieseguire l’analisi.",
                       "The archived value is rounded to three decimal places. The available precision cannot resolve the result at the threshold. Rerun the analysis to classify it.")
            return result("nonassessable", unavailable, reason, note=reason)
        estimate = exact
    position = ("below" if estimate < lower else "at_lower" if estimate == lower else
                "between" if estimate < upper else "at_upper" if estimate == upper else "above")
    band = {"position": position, "lower": str(lower), "upper": str(upper), "log_value": str(estimate)}
    # Custom bounds on the same side of zero must never reverse the direction of the likelihood ratio.
    exclude_at_lower = guides.exclude_at_lower and lower < 0
    include_at_upper = guides.include_at_upper and upper > 0
    if exclude_at_lower or include_at_upper:
        band.update(exclude_at_lower=exclude_at_lower, include_at_upper=include_at_upper)
    if estimate > 0 and (position == "above" or (position == "at_upper" and include_at_upper)):
        return result("favorable", t("ATTRIBUZIONE DI PATERNITÀ", "PATERNITY ATTRIBUTION"),
                      t("Il confronto genetico favorisce l’ipotesi che il presunto padre sia il padre biologico.",
                        "The genetic comparison favors the hypothesis that the alleged father is the biological father."), band=band)
    if estimate < 0 and (position == "below" or (position == "at_lower" and exclude_at_lower)):
        return result("unfavorable", t("ESCLUSIONE DI PATERNITÀ", "PATERNITY EXCLUSION"),
                      t("Il confronto genetico sfavorisce l’ipotesi che il presunto padre sia il padre biologico.",
                        "The genetic comparison weighs against the hypothesis that the alleged father is the biological father."), band=band)
    return result("inconclusive", t("INCONCLUSIVO", "INCONCLUSIVE"),
                  t("Il confronto genetico non permette di confermare o escludere la paternità con le soglie adottate.",
                    "The genetic comparison neither establishes nor excludes paternity under the selected thresholds."), band=band)


class _LegacyCurveError(ValueError):
    """Only the row using this archived curve is affected."""


def _archived_median_log(run, curve, language):
    """Read the recorded median iteration from the same curve bytes that are verified."""
    if not curve or "median_fetal_reads" not in curve or not curve.get("recorded_sha256"):
        return None
    message = translation(("La curva è cambiata dopo la verifica dell’esperimento.",
                           "The curve has changed since the experiment was verified."), language)
    try:
        path = scoped_path(run, curve["relative_path"], file=True)
        with open_table(path, digest=curve["recorded_sha256"], mismatch=message) as (columns, records):
            points = (dict(zip(columns, cells)) for cells in records)
            selected = next((point for point in points
                             if read_count(point.get("Iteration")) == curve["median_fetal_reads"]), {})
    except (OSError, ValueError) as exc:
        raise _LegacyCurveError(f"{curve['name']}: {exc}") from exc
    return _finite_log(selected.get("log_CPI"))


def _summary_rows(path, expected_digest, language, max_rows):
    message = translation(("Il riepilogo è cambiato dopo la verifica dell’esperimento.",
                            "The summary has changed since the experiment was verified."), language)
    with open_table(path, digest=expected_digest, mismatch=message) as (columns, records):
        return [dict(zip(columns, fields)) for fields in islice(records, max_rows + 1)]


def _contamination_families(context, step, families):
    """Use the declared family even if its CPI step failed or has not yet run."""
    parameters = context["parameters"]
    if context["metadata"].get("workflow") == "analysis":
        # _observed_steps already checked this plan against the recorded samples.
        inputs = next(s["inputs"] for s in parameters["plan"]["steps"] if s["id"] == step["id"])
        key = "pairs" if step["module"] == "cpi" else "trios"
        return [{"id": f["id"], **{role: ref["sample"] for role, ref in f.items() if role != "id"}}
                for f in inputs[key]]
    pairs = parameters.get("pair_mapping")
    if step["module"] == "cpi" and isinstance(pairs, list):
        return [{"id": pair.get("pair_id"), "father": pair.get("father_sample_id")}
                for pair in pairs if isinstance(pair, dict)]
    # Older preset archives can retain the family mapping only in the CPI outputs.
    return [family for family in families if family["step_id"] == step["id"]]


def _scope_contamination(group, context, families, native_samples, language):
    family_steps = [step for step in context["steps"] if step["module"] in {"cpi", "cpin"}
                    and step["marker"] == group["marker"]]
    if not family_steps:
        return

    # A native row label is local to the contamination step. Only the recorded
    # table-to-sample mapping can link it to a relative in another step.
    by_sample = {}
    incomplete = False
    for entry in group["entries"]:
        sample = native_samples.get((entry["step_id"], entry["row"].get("individuo")))
        if sample is None:
            incomplete = True
            continue
        by_sample.setdefault(sample, {}).setdefault(entry["step_id"], []).append(entry)

    selected = []
    role_labels = {"mother": ("Madre", "Mother"), "father": ("Padre", "Father"), "child": ("Figlio/a", "Child")}
    for step in sorted(family_steps, key=lambda step: step["module"]):
        module = step["module"]
        assignments = _contamination_families(context, step, families)
        if not assignments:
            incomplete = True
        roles = ("father",) if module == "cpi" else ("mother", "father", "child")
        for family in assignments:
            family_id = family.get("id")
            for role in roles:
                sample = family.get(role)
                if (not isinstance(family_id, str) or not family_id or not isinstance(sample, str)
                        or sample not in by_sample):
                    incomplete = True
                    continue
                scope = {"module": module, "step_id": step["id"], "id": family_id, "role": role}
                label = " · ".join((translation(MODULE_LABELS[module], language), family_id,
                                    translation(role_labels[role], language)))
                for matches in by_sample[sample].values():
                    if len(matches) != 1:
                        incomplete = True
                        continue
                    entry = matches[0]
                    selected.append({**entry, "family_context": scope, "family_context_label": label,
                                     "label": f"{label} · {entry['sample_label']}"})
    if incomplete:
        group["warnings"].append(translation((
            "Per alcuni campioni non è disponibile un risultato di contaminazione associabile con certezza "
            "al ruolo familiare. Controllare le tabelle originali.",
            "Some contamination results or family assignments are unavailable or ambiguous. "
            "Check the original tables."), language))
    group["entries"] = selected


def _missing_receipt_entry(group, source, context, language):
    if context["metadata"].get("result_receipt") != 1 or source.get("recorded_sha256"):
        return False
    group["warnings"].append(translation((
        "File assente dall’inventario verificato: ", "File absent from the verified inventory: ",
    ), language) + source["name"])
    return True


def _caller_regions(context):
    """Read the recorded panel and downstream bindings, never infer a region from a filename."""
    if context["metadata"].get("workflow") != "analysis":
        return {}
    parameters = context["parameters"]
    regions = {}
    # Pausing for review archives just the callers. Its checkpoint retains
    # the exact producer and sample selected for each maternal table.
    checkpoint = parameters.get("calling_review")
    roles = checkpoint.get("maternal_tables") if isinstance(checkpoint, dict) else None
    for step in parameters["plan"]["steps"]:
        if step["workflow"] in {"snp-call", "dnp-call"} and step.get("parameters", {}).get("panel_region"):
            regions[step["id"], None] = step["parameters"]["panel_region"]
        if step["workflow"] == "fetal-sex":
            roles = step["inputs"]
    if isinstance(roles, dict) and "autosomes" in roles:
        for region in ("autosomes", "x", "y"):
            ref = roles.get(region)
            if isinstance(ref, dict) and isinstance(ref.get("step"), str) and isinstance(ref.get("sample"), str):
                regions[ref["step"], ref["sample"]] = region
    return regions


def _add_genotypes(run_id, group, context, step_status, language, calling_stats):
    relevant = group["files"]
    regions = _caller_regions(context)
    region_names = {"autosomes": ("Autosomi", "Autosomes"), "x": ("Cromosoma X", "Chromosome X"),
                    "y": ("Cromosoma Y", "Chromosome Y")}
    # Keep shared plots interleaved with sample plots in archive order.
    shared, plots = [], {}
    for position, descriptor in enumerate(relevant):
        if descriptor["kind"] == "pdf":
            sample = descriptor.get("sample_id")
            bucket = plots.setdefault(sample, []) if sample else shared
            bucket.append((position, descriptor["id"]))
    for f in relevant:
        if not (f["name"].startswith("full_output_") or f["name"] == "SNPcall_output.txt"):
            continue
        if _missing_receipt_entry(group, f, context, language):
            continue
        try:
            stats = calling_stats(scoped_path(context["run"], f["relative_path"], file=True), f.get("recorded_sha256"))
            metrics = [display_metric(k, None if stats[k] is None else str(stats[k]), language)
                       for k in ("site_count", "assigned", "unassigned", "read_observations")]
            genotype_counts = stats["genotype_counts"]
            distribution = [display_metric(k, str(genotype_counts.get(gt, 0)) if genotype_counts is not None else None, language)
                            for k, gt in (("hom_ref", "0/0"), ("heterozygous", "0/1"), ("hom_alt", "1/1"))]
            sample_plots = plots.get(f.get("sample_id"), ())
            step_id = f.get("step_id")
            region = regions.get((step_id, f.get("sample_id")), regions.get((step_id, None)))
            name = f.get("sample_label") or f["name"]
            identifier = public_label(f.get("sample_id") or "")
            if identifier and identifier != name and not name.startswith(identifier + " · "):
                name = identifier + " · " + name
            if region in region_names:
                name = translation(region_names[region], language) + " · " + name
            entry = {
                "sample_id": f.get("sample_id"), "sample_label": f.get("sample_label"),
                "caller_label": name, "region": region, "file_id": f["id"], **stats, "metrics": metrics,
                "summary": {"kind": "genotypes", "step_status": step_status.get(f.get("step_id")),
                            "metrics": [*metrics[:3], *distribution]},
                "plot_file_ids": [file_id for _, file_id in merge(shared, sample_plots)],
            }
            entry["label"] = name + " · " + case_digest(run_id, group, f, entry)[:12]
            group["entries"].append(entry)
        except (OSError, ValueError) as exc:
            group["warnings"].append(str(exc))
    matrices = {"output_AllGenotypes.txt", "SNPcall_AllGenotypes.txt", "merged_genotypes.tsv"}
    matrix_files = [f for f in relevant if f["name"] in matrices]
    group["matrix_file_ids"] = [f["id"] for f in matrix_files]
    # One marker group may contain independent autosomal, X and Y calls.
    # Label the producer of each matrix, regardless of the active sample.
    labels = {}
    for matrix in matrix_files:
        step_id = matrix.get("step_id")
        region = regions.get((step_id, matrix.get("sample_id")), regions.get((step_id, None)))
        if region in region_names:
            labels[matrix["id"]] = translation(region_names[region], language)
    if labels:
        group["matrix_labels"] = labels


@dataclass
class _StepFiles:
    """All file associations for one output prefix. Native names can repeat in other steps."""
    status: str
    prefix: str
    direct: dict = field(default_factory=dict)
    families: dict = field(default_factory=dict)
    contamination: dict = field(default_factory=dict)

    def add(self, descriptor):
        name = descriptor["name"]
        if descriptor["relative_path"] == self.prefix + name:
            self.direct[name] = descriptor
            native = descriptor.get("native_name")
            if isinstance(native, str) and name == f"contamination_{native}.txt":
                self.contamination[native] = descriptor
        family_id = descriptor.get("family_id")
        if isinstance(family_id, str):
            self.families.setdefault(family_id, []).append(descriptor)


def _contamination_samples(indexed, steps):
    native_samples = {}
    for relative, info in indexed.items():
        native, sample = info.get("native_name"), info.get("sample_id")
        owner = info.get("step_id")
        if (owner in steps and isinstance(native, str) and isinstance(sample, str)
                and relative == f"{steps[owner].prefix}contamination_{native}.txt"):
            native_samples[(owner, native)] = sample
    return native_samples


def _fetal_entry(entry, parameters, files):
    row = entry["row"]
    assignment = parameters.get("fetal_sex")
    subject = assignment.get("sample_id") if isinstance(assignment, dict) else None
    subject = subject if isinstance(subject, str) and subject else row.get("Sample")
    entry.update(sample_id=subject, sample_label=subject, label=subject)
    entry["site_tables"] = {name: desc["id"] for name, desc in files.direct.items()
                            if name in {"Autosomal_informative_sites.txt", "X_informative_sites.txt", "Y_sites.txt"}}
    metric_keys = ["Fetal_sex", "Ratio_A", "Ratio_B", "Ratio_C",
                   "N_A_sites", "N_X_sites", "N_Y_sites_used", "MFF_A", "MFF_X", "MFF_Y"]
    metric_keys.extend(k for k in ("Marker_autosomes", "Marker_x", "Marker_y") if k in row)
    return metric_keys


def _assess_fetal(entry, policy, run, files, language):
    sites = files.direct.get("Autosomal_informative_sites.txt")
    verdict = interpret_fetal(entry["row"], policy, language, run=run, sites=sites)
    entry["summary"]["conclusion"] = verdict
    ratio_labels = verdict.get("ratio_labels", {})
    for metrics in (entry["summary"]["metrics"], entry["metrics"]):
        # Preserve the original engine cell in raw_value and in the source table.
        metrics[0].update(value=verdict["value"], available=True, values={verdict["value"]: verdict["label"]})
        for metric in metrics:
            if metric["key"] in ratio_labels:
                metric["values"] = {metric["value"]: ratio_labels[metric["key"]]}
        if "fraction_percent" in verdict:
            estimate = verdict["fraction_percent"]
            metric = display_metric("Median_fetal_fraction_percent", estimate, language)
            metric["label"] = translation(("Frazione fetale autosomica", "Autosomal fetal fraction"), language)
            if estimate is not None:
                metric["values"] = {estimate: verdict["fraction_display"]}
            metrics.insert(1, metric)
    if "fraction_percent" in verdict:
        # Native SNP summaries intentionally leave their historical decision
        # columns blank. The desktop uses the verified step settings instead.
        for key in ("A_threshold", "B_female_max", "B_male_min", "C_female_max", "C_male_min"):
            entry["metrics"].append(display_metric(key, str(policy[key.lower()]), language))


def _contamination_entry(entry, native_samples, samples, files):
    native = entry["row"].get("individuo")
    table = files.contamination.get(native)
    sample_id = native_samples.get((entry["step_id"], native), native)
    label = samples.get(sample_id, {}).get("label", sample_id)
    entry.update(sample_id=sample_id, sample_label=label, label=label, site_file_id=table["id"] if table else None)
    return ["mean_contamination", "sd_contamination", "informative_sites"]


def _paternal_support(row, curves):
    counts = [f["paternal_used_at_median"] for f in curves if "paternal_used_at_median" in f]
    if "Include_homozygous_child" in row:
        het = read_count(row.get("N_sites_HET_child"))
        hom = read_count(row.get("N_sites_HOM_child"))
        # Zero contributing sites explains an NA index. A HOM-only panel
        # without informative maternal sites has no median threshold at all.
        if read_count(row.get("N_sites_mother")) and het is not None and hom is not None:
            row["paternal_used_at_median"] = str(het + hom)
    elif len(counts) == 1:
        row["paternal_used_at_median"] = str(counts[0])


def _family_entry(entry, module, files, by_native, samples):
    row = entry["row"]
    native = row.get("Pair" if module == "cpi" else "Trio")
    family = by_native.get((entry["step_id"], native))
    family_id = family["id"] if family else native
    label = family_label(family, samples)
    analysis = row.get("Analysis")
    entry.update(family_id=family_id, family_label=label, label=label or family_id, analysis=analysis,
                 native_family=native, cutoff=row.get("Cutoff"))
    related = files.families.get(family_id, ()) if isinstance(family_id, str) else ()
    curves = [f for f in related if is_prenatal_curve(f)
              and (not analysis or f.get("analysis") == analysis)
              and f.get("cutoff") == row.get("Cutoff")]
    entry["curve_file_ids"] = [f["id"] for f in curves]
    entry["plot_file_ids"] = [f["id"] for f in related if f["kind"] == "pdf" and
                               (not analysis or f.get("analysis") == analysis)]
    sites = [f for f in related if f["name"].endswith(("_sites.tsv", "_sites.txt")) and
             (module != "cpi" or f["name"].endswith("_HOM_child_sites.txt") and
              f.get("cutoff") == row.get("Cutoff"))]
    entry["site_file_id"] = sites[0]["id"] if len(sites) == 1 else None
    if module == "cpi":
        _paternal_support(row, curves)
        metric_keys = ["Median_fetal_fraction_percent", "CPI_medianFF", "N_sites_mother", "N_sites_father"]
        if "paternal_used_at_median" in row:
            metric_keys.append("paternal_used_at_median")
    else:
        metric_keys = ["CPI", "Log10_CPI", "N_sites", "Matching_sites", "Mismatching_sites"]
        if "No_obligatory_allele_sites" in row:
            metric_keys.append("No_obligatory_allele_sites")
    return metric_keys, curves[0] if len(curves) == 1 else None


def _dnp_frequency_usage(entry, files, language):
    """Attach the verified subset, never the current preset or the entire input panel."""
    family = entry["family_id"]
    related = files.families.get(family, ()) if isinstance(family, str) else ()
    matches = [f for f in related if "dnp_frequency_usage" in f
               and f.get("native_family") == entry["native_family"]
               and f.get("cutoff") == entry["cutoff"] and f.get("analysis") == entry["analysis"]]
    if not matches:  # Older experiments and results without affected loci have no side table.
        return
    table = matches[0]
    usage = table["dnp_frequency_usage"]
    count = usage.get("count")
    median = usage.get("count_at_median")
    prenatal = table["module"] == "cpi"
    if (len(matches) != 1 or table["kind"] != "table" or not table.get("recorded_sha256")
            or type(count) is not int or count < 1
            or prenatal and (type(median) is not int or not 0 <= median <= count)):
        raise ValueError(translation(("Tracciamento delle frequenze DNP incoerente.",
                                      "Inconsistent record of DNP frequency use."), language))
    entry["dnp_frequency_usage"] = {**usage, "file_id": table["id"], "sha256": table["recorded_sha256"]}
    value = str(count)
    if prenatal:
        value = translation((f"{median} alla mediana · {count - median} solo ad altre soglie",
                             f"{median} at median · {count - median} only at other thresholds"), language)
    entry["summary"]["frequency_warning"] = {
        "label": translation(("Loci usati con REF + ALT ≠ 1", "Loci used with REF + ALT ≠ 1"), language),
        "value": value,
    }


def _check_postnatal_scale(entry, language):
    """Keep the original cell, but never present binary64 underflow as an exact zero."""
    summary = entry["summary"]
    cpi, logarithm = summary["metrics"][:2]
    if not logarithm["available"] or _finite_log(logarithm["value"]) is None:
        return
    try:
        value = Decimal(cpi["raw_value"])
    except (TypeError, InvalidOperation):
        return
    if not (value.is_zero() or value.is_infinite()):
        return
    for metric in (cpi, entry["metrics"][0]):
        metric.update(value=None, available=False)
    if "conclusion" in summary:
        summary["conclusion"]["explanation"] += translation((
            " Il CPI nella scala originale non è rappresentato con precisione. È riportato il log₁₀(CPI).",
            " The original scale does not represent the CPI accurately. The reported value is log₁₀(CPI).",
        ), language)


def _add_conclusion(entry, group, run, guides, guide_note, language, summary_note, curve):
    row = entry["row"]
    result = entry["summary"]
    if result["step_status"] != "succeeded":
        result["guide_band"] = None
        return
    result.update(_cpi_result(row, group["module"], group["marker"], guides, guide_note, language,
                              summary_note=summary_note, run=run, curve=curve))
    band = result["guide_band"]
    if group["module"] == "cpin" and band:
        # Keep the original table cell in raw_value, as for the prenatal log.
        result["metrics"][1]["value"] = band["log_value"]
    if group["module"] == "cpi":
        metric = result["metrics"][0]
        value = _finite_log(row.get("Log10_CPI_medianFF"))
        if value is None and band and _finite_log(row.get("CPI_medianFF")) != Decimal(band["log_value"]):
            value = Decimal(band["log_value"])
        if value is not None and metric["available"]:
            metric.update(value=str(value), description=translation(FIELDS["Log10_CPI_medianFF"], language))


def _verified_rows(group, summary, run, language, max_rows):
    path = scoped_path(run, summary["relative_path"], file=True)
    digest = summary.get("recorded_sha256")
    rows = _summary_rows(path, digest, language, max_rows)
    group.setdefault("summary_truncated", False)
    if len(rows) > max_rows:
        group["summary_truncated"] = True
        group["warnings"].append(translation((
            "L’elenco mostra fino a 10.000 righe per tabella. Le altre righe sono consultabili nella tabella originale.",
            "The list shows up to 10,000 rows per table. Additional rows are available in the original table."
        ), language))
    if digest is None:
        summary["verification_note"] = translation((
            "L’archivio non contiene l’impronta SHA-256 per verificare questo riepilogo.",
            "The archive contains no SHA-256 digest to verify this summary."
        ), language)
        group["warnings"].append(f"{summary['relative_path']}: {summary['verification_note']}")
    return islice(rows, max_rows)


@dataclass
class _SummaryContext:
    """Lookups live for one request so re-opening an archive checks its current contents."""
    run: Path
    parameters: dict
    samples: dict
    by_native: dict
    native_samples: dict
    language: str
    max_rows: int


def _add_table(group, summary, files, ctx):
    module = group["module"]
    language = ctx.language
    rows = _verified_rows(group, summary, ctx.run, language, ctx.max_rows)
    guides, guide_note = None, None
    fetal_policy = None
    if module == "fetal-sex" and files.status == "succeeded":
        fetal_policy = fetal_settings(ctx.run, files.direct.get("scientific-settings.json"), ctx.parameters)
        if fetal_policy is not None and summary.get("verification_note"):
            fetal_policy = {}
    if module in {"cpi", "cpin"} and files.status == "succeeded":
        guides, guide_note = _cpi_guides(ctx.run, files.direct.get("scientific-settings.json"), module, language)
        if guide_note:
            group["warnings"].append(f"{summary['step_id']} — {guide_note}")
    for number, row in enumerate(rows):
        entry = {"file_id": summary["id"], "row": row, "row_number": number, "step_id": summary["step_id"],
                 "curve_file_ids": [], "plot_file_ids": []}
        curve = None
        if module == "fetal-sex":
            metric_keys = _fetal_entry(entry, ctx.parameters, files)
        elif module == "contamination":
            metric_keys = _contamination_entry(entry, ctx.native_samples, ctx.samples, files)
        else:
            metric_keys, curve = _family_entry(entry, module, files, ctx.by_native, ctx.samples)
        if number == 0:
            group.setdefault("summary_columns", {}).update(
                (k, column_description(k, language=language, headers=row)) for k in row)
        entry["metrics"] = [display_metric(k, row.get(k), language, headers=row) for k in metric_keys]
        summary_keys = (("CPI_medianFF", *metric_keys[2:], "Median_fetal_fraction_percent")
                        if module == "cpi" else metric_keys)
        entry["summary"] = {
            "kind": _SUMMARIES[module][1],
            "step_status": files.status,
            "metrics": [summary_metric(k, row, language) for k in summary_keys],
        }
        if fetal_policy is not None:
            _assess_fetal(entry, fetal_policy, ctx.run, files, language)
        if module == "cpi" or (module == "cpin" and "Mismatch_probability" in row):
            try:
                _add_conclusion(entry, group, ctx.run, guides, guide_note, language, summary.get("verification_note"), curve)
            except _LegacyCurveError as exc:
                group["warnings"].append(f"{entry['label']} — {exc}")
                continue
        if module == "cpin":
            _check_postnatal_scale(entry, language)
        if (module in {"cpi", "cpin"} and files.status == "succeeded"
                and group["marker"] == "DNP" and row.get("Marker_type") == "DNP"):
            _dnp_frequency_usage(entry, files, language)
        group["entries"].append(entry)


def _add_tables(group, context, artifact_index, language, max_rows):
    indexed, families = artifact_index
    module = group["module"]
    name = _SUMMARIES[module][0]
    steps = {s["id"]: _StepFiles(s["status"], s["output_prefix"]) for s in group["steps"]}
    for descriptor in group["files"]:
        step = steps.get(descriptor.get("step_id"))
        if step is not None:
            step.add(descriptor)
    native_samples = _contamination_samples(indexed, steps) if module == "contamination" else {}
    ctx = _SummaryContext(
        run=context["run"], parameters=context["parameters"], samples={s["id"]: s for s in context["samples"]},
        by_native=family_lookup(families, "native_id") if module in {"cpi", "cpin"} else {},
        native_samples=native_samples, language=language, max_rows=max_rows,
    )
    for files in steps.values():
        summary = files.direct.get(name)
        if summary is None:
            if files.status == "succeeded":
                group["warnings"].append(f"{files.prefix}{name}: " + translation((
                    "Il riepilogo non è disponibile.", "The summary is unavailable."), language))
            continue
        if _missing_receipt_entry(group, summary, context, language):
            continue
        try:
            _add_table(group, summary, files, ctx)
        except (OSError, ValueError) as exc:
            group["warnings"].append(f"{summary['relative_path']}: {exc}")
    if module == "contamination":
        _scope_contamination(group, context, families, native_samples, language)


def build_overview(run_id, context, files, artifact_index, module, marker, *, language, max_rows, calling_stats):
    """Preserve step and file order while grouping canonical outputs by module and marker."""
    groups = {}
    step_status = {step["id"]: step["status"] for step in context["steps"]}
    for step in context["steps"]:
        name = step["module"]
        if name not in MODULE_LABELS or (module and module != name) or (marker and marker not in marker_types(step["marker"])):
            continue
        key = name, step["marker"]
        if key not in groups:
            groups[key] = {"module": name, "label": translation(MODULE_LABELS[name], language),
                           "marker": step["marker"], "status": step["status"], "steps": [],
                           "entries": [], "warnings": [], "files": []}
        group = groups[key]
        group["steps"].append(step)
        if step["status"] != "succeeded":
            group["status"] = step["status"]
    for descriptor in files:
        key = descriptor.get("module"), descriptor.get("marker")
        if descriptor["canonical"] and key in groups:
            groups[key]["files"].append(descriptor)
            if descriptor.get("is_read_identity"):
                # Adjacent steps may have the same module, marker and native sample aliases.
                groups[key].setdefault("read_identity", {})[descriptor["step_id"]] = descriptor
    blocked = any(w.get("code") == "archive.integrity" for w in context["warnings"])
    for group in groups.values():
        if blocked:
            # Keep raw files reachable even when the archive cannot support a conclusion.
            group["warnings"].append(translation((
                "Il riepilogo richiede la verifica dei risultati. I file originali restano consultabili.",
                "The summary requires verified results. The original files remain available.",
            ), language))
        elif group["module"] in {"dnp-call", "snp-call"}:
            _add_genotypes(run_id, group, context, step_status, language, calling_stats)
        else:
            _add_tables(group, context, artifact_index, language, max_rows)
    return {"run_id": run_id, "modules": list(groups.values()), "warnings": context["warnings"],
            "not_run": [m for m in MODULE_LABELS if m not in {s["module"] for s in context["steps"]}],
            "interpretation": {k: translation(text, language) for k, text in {
                "missing": ("NA indica un valore non disponibile; non equivale a zero.", "NA indicates an unavailable value; it is not zero."),
                "read_observations": ("Somma delle osservazioni dei siti, non conteggio di letture uniche.", "Sum of observations across sites, not a count of unique reads."),
                "technical_status": ("Il completamento dell’esecuzione non è una validazione clinica.", "Successful execution is not clinical validation.")}.items()}}
