"""Read experiment records and scientific results for the desktop interface.

Scientific cells remain strings exactly as written by the engine.  Display metadata
adds units and labels; it never fills missing cells, recalculates genotypes, or
turns a successful process into a clinical conclusion. File capabilities are
restricted to regular, non-linked files within the selected experiment.
"""
from __future__ import annotations

import csv
import hashlib
import io
from itertools import islice
import json
import math
import os
import re
import stat
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath, PureWindowsPath

from newpat.errors import ValidationError
from newpat.experiments.tracking import (
    WORKFLOW_STEPS, read_run_metadata, read_run_status, read_workflow_state, recorded_client_version, workflow_steps,
)
from newpat.preferences import settings_file_lock
from newpat.experiments.result_receipts import check_receipt, receipt_database
from newpat.run_report import original_basename, read_dnp_access, sample_rows

MODULE_LABELS = {
    "dnp-call": ("Genotipi DNP", "DNP genotypes"),
    "snp-call": ("Genotipi SNP", "SNP genotypes"),
    "contamination": ("Contaminazione", "Contamination"),
    "cpi": ("CPI prenatale", "Prenatal CPI"),
    "cpin": ("CPI postnatale", "Postnatal CPI"),
    "fetal-sex": ("Stima del sesso fetale", "Fetal sex estimation"),
}
FIELDS = {
    "site_count": ("Siti in tabella", "Sites in table"), "assigned": ("Genotipi assegnati", "Assigned genotypes"),
    "unassigned": ("Genotipi non assegnati", "Unassigned genotypes"),
    "hom_ref": ("Omozigoti REF (0/0)", "Homozygous REF (0/0)"),
    "heterozygous": ("Eterozigoti (0/1)", "Heterozygous (0/1)"),
    "hom_alt": ("Omozigoti ALT (1/1)", "Homozygous ALT (1/1)"),
    "read_observations": ("Osservazioni nei siti", "Read observations across sites"),
    "chr": ("Cromosoma", "Chromosome"), "pos": ("Posizione", "Position"),
    "pos1": ("Prima posizione", "First position"), "pos2": ("Seconda posizione", "Second position"),
    "REF": ("Allele di riferimento", "Reference allele"), "ALT": ("Allele alternativo", "Alternative allele"),
    "N_REF": ("Letture REF", "REF reads"), "N_ALT": ("Letture ALT", "ALT reads"),
    "N_Other": ("Altre letture", "Other reads"), "total_count": ("Letture totali", "Total reads"),
    "GT": ("Genotipo", "Genotype"), "GL0": ("Log-verosimiglianza · 0/0", "Log-likelihood · 0/0"),
    "GL1": ("Log-verosimiglianza · 0/1", "Log-likelihood · 0/1"),
    "GL2": ("Log-verosimiglianza · 1/1", "Log-likelihood · 1/1"),
    "combined_bases": ("Basi osservate", "Observed bases"),
    "combined_counts": ("Conteggi delle basi osservate", "Observed base counts"),
    "ratio": ("Proporzione REF tra REF e ALT", "REF proportion among REF and ALT"),
    "ratio_REF_ALT": ("Proporzione REF tra REF e ALT", "REF proportion among REF and ALT"),
    "ratio_Other": ("Proporzione delle altre letture", "Other-read proportion"),
    "Other_ratio": ("Proporzione delle altre letture", "Other-read proportion"),
    "reads_discarded_for_indels": ("Osservazioni con indel nella base centrale", "Observations with central-base indels"),
    "ratio_reads_discarded_for_indels": ("Proporzione con indel nella base centrale", "Central-base indel proportion"),
    "individuo": ("Campione", "Sample"), "sample": ("Campione", "Sample"), "Sample": ("Campione", "Sample"),
    "informative_sites": ("Siti informativi", "Informative sites"),
    "mean_contamination": ("Contaminazione media", "Mean contamination"),
    "sd_contamination": ("Deviazione standard", "Standard deviation"),
    "contamination": ("Contaminazione del sito", "Site contamination"),
    "Fetal_sex": ("Sesso fetale stimato", "Estimated fetal sex"),
    "Marker_autosomes": ("Marcatori autosomici", "Autosomal markers"),
    "Marker_x": ("Marcatori del cromosoma X", "Chromosome X markers"),
    "Marker_y": ("Marcatori del cromosoma Y", "Chromosome Y markers"),
    "Classification_status": ("Stato della classificazione", "Classification status"),
    "N_A_original": ("Siti autosomici in ingresso", "Input autosomal sites"),
    "N_A_sites": ("Siti autosomici informativi", "Informative autosomal sites"),
    "N_X_original": ("Siti X in ingresso", "Input X sites"),
    "N_X_sites": ("Siti X informativi", "Informative X sites"),
    "N_Y_sites": ("Siti Y in ingresso", "Input Y sites"),
    "N_Y_covered_sites": ("Siti Y con copertura", "Covered Y sites"),
    "N_Y_sites_used": ("Siti Y inclusi", "Included Y sites"),
    "Fetal_reads_A": ("Letture non materne sugli autosomi", "Non-maternal reads on autosomes"),
    "Fetal_reads_X": ("Letture non materne sul cromosoma X", "Non-maternal reads on chromosome X"),
    "Reads_Y": ("Letture REF e ALT sul cromosoma Y", "REF and ALT reads on chromosome Y"),
    "MFF_A": ("Media delle letture non materne per sito autosomico", "Mean non-maternal reads per autosomal site"),
    "MFF_X": ("Media delle letture non materne per sito X", "Mean non-maternal reads per X site"),
    "MFF_Y": ("Media delle letture REF e ALT per sito Y", "Mean REF and ALT reads per Y site"),
    "Ratio_A": ("Rapporto A (X / autosomi)", "Ratio A (X / autosomes)"),
    "Ratio_B": ("Rapporto B (Y / autosomi)", "Ratio B (Y / autosomes)"),
    "Ratio_C": ("Rapporto C (Y / X)", "Ratio C (Y / X)"),
    "Max_other_fraction": ("Frazione massima di altre letture", "Maximum other-read fraction"),
    "Maternal_hom_threshold": ("Soglia di omozigosi materna", "Maternal homozygosity threshold"),
    "Include_zero_coverage_Y": ("Includi siti Y a copertura zero", "Include Y sites with zero coverage"),
    "A_threshold": ("Soglia per il rapporto A", "Ratio A threshold"),
    "B_female_max": ("Rapporto B massimo per la stima femminile", "Maximum ratio B for a female estimate"),
    "B_male_min": ("Rapporto B minimo per la stima maschile", "Minimum ratio B for a male estimate"),
    "C_female_max": ("Rapporto C massimo per la stima femminile", "Maximum ratio C for a female estimate"),
    "C_male_min": ("Rapporto C minimo per la stima maschile", "Minimum ratio C for a male estimate"),
    "ratio_Ref_mother": ("Proporzione REF materna", "Maternal REF proportion"),
    "fetal_reads": ("Letture non materne", "Non-maternal reads"),
    "fetal_percent": ("Percentuale di letture non materne", "Non-maternal read percentage"),
    "Y_reads": ("Letture REF e ALT sul sito Y", "REF and ALT reads at the Y site"),
    "Covered": ("Sito coperto", "Covered site"), "Included": ("Sito incluso", "Included site"),
    "N_unexpected": ("Letture inattese", "Unexpected reads"),
    "Pair": ("Coppia", "Pair"), "Trio": ("Trio", "Trio"), "Marker_type": ("Marcatori", "Markers"),
    "Analysis": ("Selezione dei siti", "Site selection"),
    "N_sites_mother": ("Siti informativi materni", "Maternal informative sites"),
    "N_sites_father": ("Siti paterni candidati", "Paternal candidate sites"),
    "paternal_used_at_median": ("Siti paterni usati per il CPI alla soglia mediana", "Paternal sites used for CPI at the median threshold"),
    "InfSites_mother": ("Siti informativi materni", "Maternal informative sites"),
    "InfSites_father": ("Siti paterni usati per il CPI a questa soglia", "Paternal sites used for CPI at this threshold"),
    "Median_fetal_fraction_raw": ("Frazione fetale mediana", "Median fetal fraction"),
    "Median_fetal_fraction_percent": ("Frazione fetale mediana", "Median fetal fraction"),
    "Max_logCPI": ("Massimo log₁₀(CPI)", "Maximum log₁₀(CPI)"),
    "Min_logCPI": ("Minimo log₁₀(CPI)", "Minimum log₁₀(CPI)"),
    "Median_logCPI": ("Mediana log₁₀(CPI)", "Median log₁₀(CPI)"),
    "Mean_logCPI": ("Media log₁₀(CPI)", "Mean log₁₀(CPI)"),
    "CPI_medianFF": ("log₁₀(CPI) alla soglia mediana di letture fetali", "log₁₀(CPI) at the median fetal read threshold"),
    "Log10_CPI_medianFF": ("log₁₀(CPI) alla soglia mediana, prima dell’arrotondamento", "log₁₀(CPI) at the median threshold, before rounding"),
    "Error_constant": ("Probabilità di errore utilizzata", "Error probability used"),
    "Min_fetal_reads": ("Letture fetali minime", "Minimum fetal reads"),
    "Min_fetal_percent": ("Percentuale minima di letture fetali", "Minimum fetal read percentage"),
    "Min_coverage": ("Copertura minima per individuo", "Minimum coverage per individual"),
    "Include_homozygous_child": ("Includi siti con feto presunto omozigote (sperimentale)", "Include presumed homozygous fetal sites (experimental)"),
    "Paternal_allele": ("Allele paterno inferito", "Inferred paternal allele"),
    "Father_genotype": ("Genotipo paterno", "Paternal genotype"),
    "Allele_frequency": ("Frequenza dell’allele paterno inferito", "Frequency of the inferred paternal allele"),
    "Mismatch_probability": ("Peso del mismatch paterno", "Paternal mismatch weight"),
    "No_obligatory_allele_sites": ("Siti senza allele paterno obbligato", "Sites without an obligatory paternal allele"),
    "Maternal_incompatible_sites": ("Siti incompatibili tra madre e figlio", "Mother–child incompatible sites"),
    "Genotype_combination": ("Genotipi di madre e figlio", "Mother and child genotypes"),
    "Combination_selected": ("Combinazione selezionata", "Selected genotype combination"),
    "Paternity_status": ("Contributo del sito al CPI", "Site contribution to the CPI"),
    "Min_child_reads": ("Letture minime del figlio", "Minimum child reads"),
    "Through_min_child_reads": ("Fino a · letture minime del figlio", "Through · minimum child reads"),
    "N_sites": ("Siti inclusi", "Included sites"),
    "N_heterozygous_child_sites": ("Siti con figlio eterozigote", "Heterozygous child sites"),
    "N_homozygous_child": ("Siti con figlio omozigote", "Homozygous child sites"),
    "Matching_sites": ("Siti compatibili con il padre", "Sites matching the father"),
    "Mismatching_sites": ("Siti incompatibili con il padre", "Sites mismatching the father"),
    "Log10_CPI": ("log₁₀(CPI)", "log₁₀(CPI)"), "log_CPI": ("log₁₀(CPI)", "log₁₀(CPI)"),
    "CPI": ("Indice di paternità combinato (CPI)", "Combined Paternity Index (CPI)"),
    "Iteration": ("Letture fetali minime", "Minimum fetal reads"),
    "Mismatch": ("Incompatibilità paterna", "Paternal mismatch"),
    "NotMismatch": ("Siti senza incompatibilità paterna", "Sites without paternal mismatch"),
    "Cutoff": ("Pannello di selezione", "Selection panel"),
    "Quality_pass": ("Filtro di qualità superato", "Quality filter passed"),
    "Present": ("Sito presente", "Site present"),
    "Missing_total_at_zero_coverage": ("Conteggio totale mancante a copertura zero", "Missing total at zero coverage"),
    "Ref_f.pop": ("Frequenza REF nella popolazione", "Population REF frequency"),
    "Alt_f.pop": ("Frequenza ALT nella popolazione", "Population ALT frequency"),
    "Mother_homozygous": ("Madre omozigote", "Homozygous mother"),
    "Mother_child_incompatible": ("Incompatibilità madre–figlio", "Mother–child incompatibility"),
    "Required_paternal_allele": ("Allele paterno obbligato", "Obligatory paternal allele"),
    "Child_support": ("Letture a supporto dell’allele paterno", "Reads supporting the paternal allele"),
    "Child_called_alleles_supported": ("Supporto sufficiente degli alleli del figlio", "Sufficient support for child alleles"),
    "Status": ("Ammissibilità del sito", "Site eligibility"),
    "Paternity_Index": ("Indice di paternità del sito", "Site Paternity Index"),
    "Paternal_transmission": ("Probabilità di trasmissione paterna", "Paternal transmission probability"),
    "seconds": ("Tempo di elaborazione", "Processing time"),
    "resident_MB_start": ("Memoria residente iniziale", "Initial resident memory"),
    "resident_MB_end": ("Memoria residente finale", "Final resident memory"),
}
SITE_REASONS = {
    "eligible": ("Ammissibile", "Eligible"),
    "excluded_non_autosomal": ("Marcatore fuori dai cromosomi 1–22", "Marker outside chromosomes 1–22"),
    "excluded_chromosome_X": ("Cromosoma X escluso dal CPI", "Chromosome X excluded from CPI"),
    "missing_call": ("Sito assente in almeno un campione", "Site missing from at least one sample"),
    "missing_population_frequency": ("Frequenza di popolazione assente", "Missing population frequency"),
    "frequency_below_numeric_range": ("Frequenza allelica sotto il limite numerico", "Allele frequency below the numeric range"),
    "combination_not_selected": ("Combinazione madre–figlio esclusa", "Mother–child combination excluded"),
    "child_unassigned": ("Genotipo del figlio non assegnato", "Child genotype unassigned"),
    "mother_unassigned": ("Genotipo materno non assegnato", "Mother genotype unassigned"),
    "mother_child_incompatible": ("Incompatibilità madre–figlio", "Mother–child incompatibility"),
    "mother_not_homozygous": ("Madre non omozigote", "Mother not homozygous"),
    "insufficient_child_support": ("Letture del figlio insufficienti", "Insufficient child reads"),
    "quality_filter": ("Filtro di qualità non superato", "Quality filter not passed"),
    "father_unassigned": ("Genotipo paterno non assegnato", "Father genotype unassigned"),
}
GENOTYPE_COMBINATIONS = {
    "hom_hom": ("Madre omozigote, figlio omozigote", "Homozygous mother, homozygous child"),
    "hom_het": ("Madre omozigote, figlio eterozigote", "Homozygous mother, heterozygous child"),
    "het_hom": ("Madre eterozigote, figlio omozigote", "Heterozygous mother, homozygous child"),
    "het_het": ("Madre eterozigote, figlio eterozigote", "Heterozygous mother, heterozygous child"),
}
for category in ("HET", "HOM"):
    FIELDS.update({
        f"N_sites_{category}_child": (f"Siti {category} con PI valido", f"{category} sites with a valid PI"),
        f"Matching_{category}_child": (f"Siti {category} concordanti", f"Matching {category} sites"),
        f"Mismatching_{category}_child": (f"Siti {category} discordanti", f"Mismatching {category} sites"),
        f"Log10_CPI_{category}_child": (f"Contributo {category} al log₁₀(CPI)", f"{category} contribution to log₁₀(CPI)"),
    })
for combination, (italian, english) in GENOTYPE_COMBINATIONS.items():
    FIELDS["N_" + combination] = ("Siti · " + italian, "Sites · " + english)
    FIELDS["Include_" + combination] = ("Includi · " + italian, "Include · " + english)

MISSING = frozenset(("", "NA", "NaN", "nan", "null"))
_MAX_PAGE = 1000
_CPI_CURVE_NAME = re.compile(r"(?:_curve|_panel_[1-9][0-9]*)\.tsv\Z")
_MAX_SUMMARY = 10000
_MAX_JSON = 32 * 1024 * 1024
_MAX_LINE = 8 * 1024 * 1024
_MAX_CURVE_ROWS = 20000
_MAX_CURVE_BYTES = 16 * 1024 * 1024


def _translation(pair, language="it"):
    return pair[1 if language == "en" else 0]


def column_description(key: str, *, language="it", samples: dict | None = None, headers=()) -> dict:
    """Describe a native column without changing its identifier or values."""
    label = FIELDS.get(key)
    if "N_sites_HET_child" in headers:
        if key == "NotMismatch":
            label = ("Siti concordanti con PI valido", "Matching sites with a valid PI")
        elif key == "Mismatch":
            label = ("Siti discordanti con PI valido", "Mismatching sites with a valid PI")
        elif key == "N_sites_father":
            label = ("Siti paterni candidati per il gruppo HET", "Paternal candidate sites in the HET group")
    role = re.fullmatch(r"(.+)_(mother|father|child)", key)
    if label is None and role:
        base = column_description(role[1], language=language)["label"]
        role_label = _translation({"mother": ("madre", "mother"), "father": ("padre", "father"),
                                   "child": ("figlio", "child")}[role[2]], language)
        label = (f"{base} · {role_label}",) * 2
    if label is None and key.startswith("GT_"):
        identity = key[3:]
        display = (samples or {}).get(identity, identity)
        label = (f"Genotipo · {display}", f"Genotype · {display}")
    if label is None:
        # Future/extra scientific columns remain accessible; their source name is
        # intentional here, unlike implementation-variable names in input forms.
        label = (key, key)
    result = {"key": key, "label": _translation(label, language), "unit": None, "scale": 1}
    if "Include_homozygous_child" in headers and key in {"Min_coverage", "Min_fetal_reads", "Min_fetal_percent"}:
        result["values"] = {"NA": _translation(("Disattivato", "Off"), language)}
    if key in {"mean_contamination", "contamination", "sd_contamination"}:
        result.update(unit="punti %" if key == "sd_contamination" and language != "en" else
                      "percentage points" if key == "sd_contamination" else "%", scale=100,
                      source_unit="proportion")
    elif key in {"Median_fetal_fraction_percent", "Min_fetal_percent", "fetal_percent"}:
        result["unit"] = "%"
    elif key == "Median_fetal_fraction_raw" or key.startswith("ratio") or key in {
        "Ref_f.pop", "Alt_f.pop", "Error_constant", "Mismatch_probability", "Paternal_transmission",
    }:
        result["unit"] = "proportion"
    elif key in {"GL0", "GL1", "GL2"}:
        result.update(unit="ln", description=_translation((
            "Somma di logaritmi naturali, non una probabilità normalizzata.",
            "Sum of natural logarithms, not a normalized probability."), language))
    elif key in {"CPI_medianFF", "Log10_CPI_medianFF", "Log10_CPI", "Log10_CPI_HET_child", "Log10_CPI_HOM_child", "log_CPI", "Max_logCPI", "Min_logCPI", "Median_logCPI", "Mean_logCPI"}:
        result["unit"] = "log10"
        if key == "CPI_medianFF":
            result["description"] = _translation((
                "Valore all’iterazione più vicina al numero mediano arrotondato di letture fetali nei siti materni informativi. Lo script lo riporta a tre decimali.",
                "Value at the iteration nearest the rounded median fetal read count across informative maternal sites. The script reports it to three decimal places."), language)
    elif key == "seconds":
        result["unit"] = "s"
    elif key in {"resident_MB_start", "resident_MB_end"}:
        result.update(unit="MiB", description=_translation((
            "Misura istantanea della memoria residente; non è il picco di memoria.",
            "Resident memory at this instant; this is not peak memory."), language))
    if key == "Fetal_sex":
        result["values"] = {k: _translation(v, language) for k, v in {
            "F": ("Femminile", "Female"), "M": ("Maschile", "Male"),
            "Undetermined": ("Indeterminato", "Undetermined"),
            "Not classified": ("Non classificato: combinazione di marcatori da validare",
                               "Not classified: marker combination awaiting validation"),
        }.items()}
    if key == "Classification_status":
        result["values"] = {"unqualified_marker_combination": _translation((
            "Criteri da validare per la combinazione di marcatori", "Criteria awaiting validation for this marker combination"
        ), language)}
    if key in {"Status", "Reason"}:
        result["values"] = {k: _translation(v, language) for k, v in SITE_REASONS.items()}
    if key == "Genotype_combination":
        result["values"] = {k: _translation(v, language) for k, v in GENOTYPE_COMBINATIONS.items()}
    if key == "Paternity_status":
        result["values"] = {k: _translation(v, language) for k, v in {
            "match": ("Compatibile", "Match"), "mismatch": ("Incompatibile", "Mismatch"),
            "no_obligatory_allele": ("Nessun allele paterno obbligato", "No obligatory paternal allele"),
        }.items()}
    if key == "Analysis":
        result["values"] = {
            "all_compatible_sites": _translation(("Tutti i siti compatibili con la madre", "All sites compatible with the mother"), language),
            "heterozygous_child_sites": _translation(("Siti con figlio eterozigote", "Heterozygous child sites"), language),
        }
    if "indels" in key:
        result["description"] = _translation((
            "Osservazioni nella base centrale, prima del filtro sull’intera finestra.",
            "Central-base observations before filtering the whole window."), language)
    return result


def _cpi_guides(run, descriptor, workflow, language):
    """Return verified step-specific guides or a reportable reason for their absence."""
    if descriptor is None:
        return None, _translation((
            "scientific-settings.json manca. Le soglie per interpretare il CPI non sono disponibili.",
            "scientific-settings.json is missing. The thresholds for interpreting the CPI are unavailable."
        ), language)
    if descriptor.get("recorded_sha256") is None:
        return None, _translation((
            "Manca l’impronta SHA-256 di scientific-settings.json. Le soglie per interpretare il CPI non sono verificabili.",
            "The archive has no SHA-256 digest for scientific-settings.json. The thresholds for interpreting the CPI cannot be verified."
        ), language)
    try:
        path = _scoped(run, descriptor["relative_path"], file=True)
        settings = _json(path, max_bytes=4 * 1024 * 1024, parse_float=Decimal,
                         expected_sha256=descriptor["recorded_sha256"])
        if (type(settings.get("schema_version")) is int and settings["schema_version"] == 1
                and settings.get("workflow") == workflow):
            values = [settings["parameters"][name] for name in ("log_cpi_lower", "log_cpi_upper")]
            if all(type(value) in (int, Decimal) for value in values):
                lower, upper = map(Decimal, values)
                if lower.is_finite() and upper.is_finite() and lower < upper:
                    return (lower, upper), None
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation):
        pass
    return None, _translation((
        "Le soglie in scientific-settings.json non hanno superato la verifica. Il CPI non può essere classificato.",
        "The thresholds in scientific-settings.json failed verification. The CPI cannot be classified."
    ), language)


def _prenatal_support_fields(row):
    # Earlier summaries recorded candidate paternal sites; the revised model records contributing sites.
    return ("N_sites_mother", "paternal_used_at_median" if "Include_homozygous_child" in row else "N_sites_father")


def _finite_log(value):
    # The estimators compute binary64 values. The shortest round-trip decimal
    # also compares equal to a user-entered bound such as 0.1.
    try:
        number = float(value)
        return Decimal(str(number)) if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _cpi_result(row, workflow, marker, guides, guide_note, language, *, summary_note=None, run=None, curve=None):
    """Provide one classification and explanation to both the desktop and PDF."""
    def t(it, en):
        return _translation((it, en), language)

    def result(category, title, explanation, *, band=None, note=None):
        data = {"guide_band": band, "conclusion": {"category": category, "title": title, "explanation": explanation}}
        if note:
            data["guide_note"] = note
        return data

    unavailable = t("Conclusione sulla paternità non disponibile", "Paternity conclusion unavailable")
    if summary_note:
        return result("nonassessable", unavailable, summary_note, note=summary_note)
    prenatal = workflow == "cpi"
    support = _prenatal_support_fields(row) if prenatal else ("N_sites",)
    log_key = ("Log10_CPI_medianFF" if "Log10_CPI_medianFF" in row else "CPI_medianFF") if prenatal else "Log10_CPI"
    estimate = _finite_log(row.get(log_key))
    counts = [_read_count(row.get(key)) for key in support]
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
    lower, upper = guides
    if prenatal and log_key == "CPI_medianFF" and any(abs(estimate - limit) <= Decimal("0.0005") for limit in guides):
        # A previous release published only three decimal places in the summary.
        exact = _archived_median_log(run, curve, language)
        # Legacy write.table() serialized curve doubles to 15 significant digits.
        # A printed value on a bound is not evidence that the underlying double was equal.
        if (exact is None or abs(exact - estimate) > Decimal("0.0005")
                or any(abs(exact - limit) <= Decimal(5).scaleb(exact.adjusted() - 15) for limit in guides)):
            reason = t("Il valore archiviato è arrotondato a tre decimali. I dati conservati non distinguono con sufficiente precisione il risultato dal limite. Per classificarlo occorre rieseguire l’analisi.",
                       "The archived value is rounded to three decimal places. The available precision cannot resolve the result at the threshold. Rerun the analysis to classify it.")
            return result("nonassessable", unavailable, reason, note=reason)
        estimate = exact
    position = ("below" if estimate < lower else "at_lower" if estimate == lower else
                "between" if estimate < upper else "at_upper" if estimate == upper else "above")
    band = {"position": position, "lower": str(lower), "upper": str(upper), "log_value": str(estimate)}
    # Custom bounds on the same side of zero must never reverse the direction of the likelihood ratio.
    if position == "above" and estimate > 0:
        return result("favorable", t("ATTRIBUZIONE DI PATERNITÀ", "PATERNITY ATTRIBUTION"),
                      t("Il confronto genetico favorisce l’ipotesi che il presunto padre sia il padre biologico.",
                        "The genetic comparison favors the hypothesis that the alleged father is the biological father."), band=band)
    if position == "below" and estimate < 0:
        return result("unfavorable", t("ESCLUSIONE DI PATERNITÀ", "PATERNITY EXCLUSION"),
                      t("Il confronto genetico sfavorisce l’ipotesi che il presunto padre sia il padre biologico.",
                        "The genetic comparison weighs against the hypothesis that the alleged father is the biological father."), band=band)
    return result("inconclusive", t("INCONCLUSIVO", "INCONCLUSIVE"),
                  t("Il confronto genetico non permette di confermare o escludere la paternità con le soglie adottate.",
                    "The genetic comparison neither establishes nor excludes paternity under the selected thresholds."), band=band)


def _read_count(value):
    if value is None or value in MISSING:
        return None
    try:
        number = Decimal(value)
    except (TypeError, ValueError, InvalidOperation):
        return None
    # Native counts are integers. Keep their sum exact, including R's scientific
    # notation, and reject implausibly large exponents before allocating an int.
    if not number.is_finite() or number < 0 or number.adjusted() > 308 or number != number.to_integral_value():
        return None
    return int(number)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def _scoped(root: Path, relative: str, *, file=False) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative:
        raise ValueError("Identificativo del risultato non valido.")
    parts = PurePosixPath(relative)
    if parts.is_absolute() or PureWindowsPath(relative).is_absolute() or ".." in parts.parts:
        raise ValueError("Il percorso del risultato deve appartenere all’esperimento.")
    current = root
    for component in parts.parts:
        current /= component
        if _is_link(current):
            raise ValueError("I collegamenti esterni non sono consultabili come risultati.")
    if not current.resolve().is_relative_to(root):
        raise ValueError("Risultato esterno alla cartella dell’esperimento.")
    if file and (not current.exists() or not stat.S_ISREG(current.stat().st_mode)):
        raise ValueError("Il file del risultato non è disponibile.")
    return current


def _json(path: Path, max_bytes=_MAX_JSON, *, parse_float=float, expected_sha256=None) -> dict:
    if path.stat().st_size > max_bytes:
        raise ValueError("Il documento dei risultati supera il limite di lettura.")
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("Il documento dei risultati supera il limite di lettura.")
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Il documento dei risultati è cambiato dopo la verifica dell’esperimento.")
    try:
        value = json.loads(raw.decode("utf-8-sig"), parse_float=parse_float)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("Il documento dei risultati non è leggibile.") from exc
    if not isinstance(value, dict):
        raise ValueError("Il documento dei risultati deve contenere un oggetto.")
    return value


def _lines(stream):
    while line := stream.readline(_MAX_LINE + 1):
        if len(line) > _MAX_LINE:
            raise ValueError("Una riga del risultato supera il limite di lettura.")
        yield line


class _TableChanged(ValueError):
    """The bytes read for a result no longer match the selected archive."""


def _checked_records(reader, width):
    number = 1
    for fields in reader:
        if not fields:  # csv.DictReader also skips empty logical records.
            continue
        number += 1
        if len(fields) != width:
            raise ValueError(f"La riga {number} della tabella non è completa.")
        yield fields


class _DigestReader(io.RawIOBase):
    """Hash the original bytes passed to the CSV decoder, including any BOM and line endings."""

    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def readable(self):
        return True

    def readinto(self, buffer):
        count = self.source.readinto(buffer)
        self.digest.update(memoryview(buffer)[:count])
        return count


@contextmanager
def _open_table(path, *, digest, mismatch):
    """Yield header and cells, verifying the same file even when only a prefix is decoded."""
    with path.open("rb") as source:
        hashing = _DigestReader(source) if digest is not None else None
        raw = io.BufferedReader(hashing) if hashing is not None else source
        with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
            try:
                reader = csv.reader(_lines(stream), delimiter="," if path.suffix.lower() == ".csv" else "\t", strict=True)
                columns = next(reader, [])
                if not columns or len(columns) != len(set(columns)) or any(not key for key in columns):
                    raise ValueError("La tabella ha colonne mancanti o duplicate.")
                yield columns, _checked_records(reader, len(columns))
            except (UnicodeError, csv.Error) as exc:
                raise ValueError("Il formato della tabella non è leggibile.") from exc
            finally:
                # The decoder can read ahead. Its bytes already belong to the digest.
                # Check the tail even when parsing stopped early or rejected a record.
                if hashing is not None and hashlib.file_digest(source, lambda: hashing.digest).hexdigest() != digest:
                    raise _TableChanged(mismatch)


def _archived_median_log(run, curve, language):
    """Read the recorded median iteration from the same curve bytes that are verified."""
    if not curve or "median_fetal_reads" not in curve or not curve.get("recorded_sha256"):
        return None
    path = _scoped(run, curve["relative_path"], file=True)
    message = f"{path.name}: " + _translation(("La curva è cambiata dopo la verifica dell’esperimento.",
                                              "The curve has changed since the experiment was verified."), language)
    with _open_table(path, digest=curve["recorded_sha256"], mismatch=message) as (columns, records):
        points = (dict(zip(columns, cells)) for cells in records)
        selected = next((point for point in points
                         if _read_count(point.get("Iteration")) == curve["median_fetal_reads"]), {})
    return _finite_log(selected.get("log_CPI"))


def _summary_rows(path, expected_digest, language):
    message = _translation(("Il riepilogo è cambiato dopo la verifica dell’esperimento.",
                            "The summary has changed since the experiment was verified."), language)
    with _open_table(path, digest=expected_digest, mismatch=message) as (columns, records):
        return [dict(zip(columns, fields)) for fields in islice(records, _MAX_SUMMARY + 1)]


def _signature(path):
    value = path.stat()
    return value.st_size, value.st_mtime_ns, value.st_ctime_ns, value.st_dev, value.st_ino


def _file_kind(path):
    return {".pdf": "pdf", ".csv": "table", ".tsv": "table", ".txt": "table",
            ".json": "json", ".log": "text", ".html": "html"}.get(path.suffix.lower(), "binary")


def _file_label_it(name):
    if name.startswith("full_output_") or name == "SNPcall_output.txt":
        return "Conteggi e genotipi"
    if name in {"output_AllGenotypes.txt", "SNPcall_AllGenotypes.txt", "merged_genotypes.tsv"}:
        return "Matrice dei genotipi"
    fixed = {"Fetal_sex_summary.txt": "Riepilogo del sesso fetale",
             "CPI_frequency_numeric_limits.tsv": "Frequenze sotto il limite numerico",
             "Autosomal_informative_sites.txt": "Siti autosomici informativi",
             "X_informative_sites.txt": "Siti X informativi", "Y_sites.txt": "Siti del cromosoma Y",
             "contamination_summary.txt": "Riepilogo della contaminazione", "Summary_FetalFraction_CPI.csv": "Frazione fetale e CPI",
             "Summary_Postnatal_CPI.txt": "Riepilogo CPI postnatale", "scientific-settings.json": "Impostazioni scientifiche",
             "resources.tsv": "Tempo e memoria", "Unassigned_genotypes.pdf": "Genotipi non assegnati",
             "All_CPIplots.pdf": "Tutti i grafici di paternità", "run.json": "Provenienza dell’esperimento",
             "execution.log": "Registro dell’esecuzione", "gui.json": "Configurazione dell’interfaccia",
             "sample-map.tsv": "Corrispondenza dei campioni", "run-report.html": "Rapporto dell’esperimento",
             "scientific-validation.json": "Controlli dei risultati scientifici"}
    if name in fixed:
        return fixed[name]
    for fragment, label in (("N_genotypes", "Distribuzione dei genotipi"), ("Alt_read_count", "Distribuzione delle letture ALT"),
                            ("Ref_read_count", "Distribuzione delle letture REF"), ("Other_read_count", "Distribuzione delle altre letture"),
                            ("UpSet", "Loci con genotipo assegnato in comune fra campioni")):
        if fragment in name:
            return label
    if name.startswith("contamination_"):
        return "Contaminazione per sito"
    if name == "CPI_excluded_non_autosomal.tsv":
        return "Siti non autosomici esclusi dal CPI"
    if name == "CPI_excluded_X.tsv":
        return "Siti del cromosoma X esclusi dal CPI"
    if name.endswith("_numeric_exclusions.tsv"):
        return "Contributi al CPI esclusi per limite numerico"
    if name.endswith("_HET_child_sites.txt"):
        return "Siti con feto presunto eterozigote"
    if name.endswith("_HOM_child_sites.txt"):
        return "Siti con feto presunto omozigote"
    if name.endswith("_CPI_iterations.csv"):
        return "Contributi al CPI per soglia"
    if name.endswith(("_sites.tsv", "_sites.txt")):
        return "Siti inclusi ed esclusi"
    if _CPI_CURVE_NAME.search(name):
        return "Valori della curva"
    if name.endswith("_CPIplot.pdf"):
        return "Grafico di paternità"
    return name


def _file_label(name, language="it"):
    label = _file_label_it(name)
    english = {
        "Riepilogo del sesso fetale": "Fetal sex summary", "Siti autosomici informativi": "Informative autosomal sites",
        "Siti X informativi": "Informative X sites", "Siti del cromosoma Y": "Chromosome Y sites",
        "Conteggi e genotipi": "Counts and genotypes", "Matrice dei genotipi": "Genotype matrix",
        "Riepilogo della contaminazione": "Contamination summary", "Frazione fetale e CPI": "Fetal fraction and CPI",
        "Riepilogo CPI postnatale": "Postnatal CPI summary", "Impostazioni scientifiche": "Scientific settings",
        "Tempo e memoria": "Time and memory", "Genotipi non assegnati": "Unassigned genotypes",
        "Siti non autosomici esclusi dal CPI": "Non-autosomal sites excluded from CPI",
        "Siti del cromosoma X esclusi dal CPI": "Chromosome X sites excluded from CPI",
        "Siti con feto presunto eterozigote": "Presumed heterozygous fetal sites",
        "Siti con feto presunto omozigote": "Presumed homozygous fetal sites",
        "Contributi al CPI per soglia": "CPI contributions by threshold",
        "Tutti i grafici di paternità": "All paternity plots", "Provenienza dell’esperimento": "Experiment provenance",
        "Registro dell’esecuzione": "Execution log", "Configurazione dell’interfaccia": "Interface configuration",
        "Corrispondenza dei campioni": "Sample mapping", "Rapporto dell’esperimento": "Experiment report",
        "Controlli dei risultati scientifici": "Scientific result checks",
        "Distribuzione dei genotipi": "Genotype distribution", "Distribuzione delle letture ALT": "ALT read distribution",
        "Distribuzione delle letture REF": "REF read distribution", "Distribuzione delle altre letture": "Other-read distribution",
        "Loci con genotipo assegnato in comune fra campioni": "Shared loci with assigned genotypes", "Contaminazione per sito": "Per-site contamination",
        "Siti inclusi ed esclusi": "Included and excluded sites", "Valori della curva": "Curve values",
        "Frequenze sotto il limite numerico": "Frequencies below the numeric range",
        "Contributi al CPI esclusi per limite numerico": "CPI contributions excluded due to a numeric limit",
        "Grafico di paternità": "Paternity plot",
    }
    return english.get(label, label) if language == "en" else label


@dataclass
class _ArchiveEntry:
    # Keep searchable metadata, never the workflow state, validation reports or BAM inputs.
    stamp: tuple
    started: str
    searchable: str
    is_workflow: bool
    recorded_active: bool
    filters: tuple | None = None
    workflow_stamp: tuple | None = None


def _file_stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def _run_name(gui, metadata, run_id):
    name = gui.get("name") or metadata.get("run_name") or run_id
    return name if isinstance(name, str) else run_id


def _gui_metadata(run):
    try:
        path = _scoped(run, "gui.json")
        if path.is_file():
            snapshot = _json(path, max_bytes=4 * 1024 * 1024)
            if snapshot.get("schema_version") == 1:
                return snapshot
    except (OSError, ValueError):
        pass
    return {}


def _fetal_marker_label(regions):
    if regions is None:
        return "DNP+SNP"  # Historical runs used autosomal/X DNPs and Y SNPs.
    if (not isinstance(regions, dict) or set(regions) != {"autosomes", "x", "y"}
            or any(marker not in ("DNP", "SNP") for marker in regions.values())):
        raise ValueError("Tipi di marcatori regionali del sesso fetale non validi")
    return "+".join(sorted(set(regions.values())))


def _observed_steps(run, metadata):
    workflow = metadata.get("workflow")
    declared = workflow_steps(metadata, include_markers=True)
    state = read_workflow_state(run, workflow, metadata)
    observed = {step["id"]: step for step in state["steps"]}
    steps = []
    for step in declared:
        marker = step.get("marker")
        if step["workflow"] in {"dnp-call", "snp-call"}:
            marker = "DNP" if step["workflow"] == "dnp-call" else "SNP"
        if step["workflow"] == "fetal-sex":
            marker = _fetal_marker_label(step.get("region_markers"))
        elif marker not in {"DNP", "SNP"}:
            marker = "DNP"  # Legacy preset workflows only consume DNP tables.
        steps.append({"id": step["id"], "module": step["workflow"], "marker": marker,
                      "status": observed[step["id"]].get("status"), "sample_id": step.get("sample"),
                      "output_prefix": f"output/workflow/steps/{step['id']}/output/"})
    return steps, state


def _marker_types(marker):
    return ("DNP", "SNP") if marker == "DNP+SNP" else (marker,)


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
                label = " · ".join((_translation(MODULE_LABELS[module], language), family_id,
                                    _translation(role_labels[role], language)))
                for matches in by_sample[sample].values():
                    if len(matches) != 1:
                        incomplete = True
                        continue
                    entry = matches[0]
                    selected.append({**entry, "family_context": scope, "family_context_label": label,
                                     "label": f"{label} · {entry['sample_label']}"})
    if incomplete:
        group["warnings"].append(_translation((
            "Per alcuni campioni non è disponibile un risultato di contaminazione associabile con certezza "
            "al ruolo familiare. Controllare le tabelle originali.",
            "Some contamination results or family assignments are unavailable or ambiguous. "
            "Check the original tables."), language))
    group["entries"] = selected


def _standalone_marker(metadata):
    parameters = metadata.get("parameters")
    if metadata.get("workflow") == "fetal-sex":
        fetal = parameters.get("fetal_sex") if isinstance(parameters, dict) else None
        return _fetal_marker_label(fetal.get("region_markers") if isinstance(fetal, dict) else None)
    default = "SNP" if metadata.get("workflow") == "snp-call" else "DNP"
    return parameters.get("marker_type", default) if isinstance(parameters, dict) else default


def _dnp_worker_reductions(run, step_id, requested, acquisition):
    """Compare explicit phase overrides with recorded assignments for this step."""
    if not isinstance(requested, dict):
        return []
    work = f"output/workflow/steps/{step_id}/work" if step_id else "work"
    reductions = []
    for phase, option in (("pileup", "dnp_pileup_workers"), ("r", "dnp_r_workers")):
        limit = requested.get(option)
        if type(limit) is not int or limit < 2:
            continue
        if phase == "pileup":
            if not acquisition or "workers" not in acquisition:
                continue
            assigned = acquisition["workers"]
            if assigned >= limit:
                continue
            planned = acquisition["planned_workers"]
            fallback = assigned < planned
            reason = acquisition.get("reason") if fallback else None
            try:
                budget = read_run_metadata(run, work + "/dnp-acquisition-budget.json", max_bytes=65536)
            except (OSError, ValueError):
                budget = {}
            if not fallback and budget.get("interface") == "newpat-parallel-v1" and budget.get("workers") == assigned:
                reason = "task-count" if budget.get("tasks") == assigned else budget.get("reason")
            entry = {"phase": phase, "requested": limit, "assigned": assigned, "planned": planned}
        else:
            try:
                blocks = read_run_metadata(run, work + "/dnp-blocks.json")
            except (OSError, ValueError):
                continue
            assigned, tasks = blocks.get("workers"), blocks.get("task_count")
            if (blocks.get("schema_version") != 1 or blocks.get("status") != "succeeded"
                    or blocks.get("scheduling_strategy") != "global-sample-blocks"
                    or type(assigned) is not int or not 1 <= assigned < limit
                    or type(tasks) is not int or assigned > tasks):
                continue
            reason = "task-count" if assigned == tasks else None
            entry = {"phase": phase, "requested": limit, "assigned": assigned}
        if not reason and requested.get("execution_mode") == "serial" and assigned == 1:
            reason = "requested-serial"
        if not reason and requested.get("max_workers") == assigned:
            reason = "global-cap"
        entry["reason"] = reason if isinstance(reason, str) and len(reason) <= 80 else None
        if step_id:
            entry["step_id"] = step_id
        reductions.append(entry)
    return reductions


class ResultsStore:
    """Scope every read to a configured local archive, never a frontend path."""

    def __init__(self, results_root: Path | str, *, language="it", registry_path: Path | str | None = None,
                 status_observer=None, data_dir: Path | None = None):
        self.root = Path(results_root).expanduser().resolve()
        self.language = "en" if language == "en" else "it"
        self.registry_path = Path(registry_path).expanduser().absolute() if registry_path else self.root / "gui-imports.json"
        self._stats_cache: dict[tuple, dict] = {}
        self._archive_cache: dict[str, _ArchiveEntry] = {}
        self._archive_lock = threading.Lock()
        self.status_observer = status_observer
        self.receipts = receipt_database(data_dir) if data_dir is not None else None
        self._lock = threading.RLock()

    def _run(self, run_id: str, imports=None) -> Path:
        if isinstance(run_id, str) and run_id.startswith("imported-"):
            records = self._imports() if imports is None else imports
            if run_id not in records:
                raise ValueError("Esperimento importato non registrato.")
            path = Path(records[run_id])
            if _is_link(path) or not path.is_absolute() or path.resolve() != path:
                raise ValueError("Cartella importata non valida.")
            path = path.resolve()
        else:
            path = _scoped(self.root, run_id)
        if not path.is_dir():
            raise ValueError("L’esperimento non è disponibile nell’archivio selezionato.")
        _scoped(path, "run.json", file=True)
        return path

    # Existing indented archives may exceed the writer limit but fit compactly.
    _REGISTRY_BYTES = 4 * 1024 * 1024

    def _registry(self) -> dict:
        if not self.registry_path.is_file():
            return {"schema_version": 1, "imports": {}, "hidden": []}
        if _is_link(self.registry_path):
            raise ValueError("Il registro degli esperimenti non può essere un collegamento.")
        value = _json(self.registry_path, max_bytes=2 * self._REGISTRY_BYTES)
        entries = value.get("imports")
        if value.get("schema_version") != 1 or not isinstance(entries, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r"imported-[a-f0-9]{32}", k) or not isinstance(v, str)
            for k, v in entries.items()
        ):
            raise ValueError("Registro degli esperimenti importati non valido.")
        hidden = value.get("hidden", [])
        if not isinstance(hidden, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in hidden):
            raise ValueError("Registro degli esperimenti nascosti non valido.")
        return {"schema_version": 1, "imports": entries, "hidden": hidden}

    def _imports(self) -> dict[str, str]:
        return self._registry()["imports"]

    def _write_registry(self, value):
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        if _is_link(self.registry_path):
            raise ValueError("Il registro degli esperimenti non può essere un collegamento.")
        fd, temporary = tempfile.mkstemp(prefix=".gui-imports-", suffix=".json", dir=self.registry_path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
                stream.write("\n")
            if Path(temporary).stat().st_size > self._REGISTRY_BYTES:
                raise ValueError("Il registro degli esperimenti supera la dimensione consentita. "
                                 "La versione precedente è stata conservata.")
            os.replace(temporary, self.registry_path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def remove_run(self, run_id):
        """Hide only the archive entry. The service checks activity first."""
        self.hide_path(self._run(run_id))
        return {"removed": True, "run_id": run_id, "outputs_preserved": True}

    def hide_path(self, path: Path):
        """Record a verified archive or session job path without changing its files."""
        with settings_file_lock(self.registry_path):
            value = self._registry()
            value["hidden"] = sorted(set(value["hidden"]) | {str(path)})
            self._write_registry(value)

    def forget_missing_import(self, run_id):
        """Allow dismissal of a registered location after its data was moved."""
        if not isinstance(run_id, str) or not run_id.startswith("imported-"):
            return False
        with settings_file_lock(self.registry_path):
            registry = self._registry()
            registered = registry["imports"].get(run_id)
            if registered is None or (Path(registered) / "run.json").is_file():
                return False
            del registry["imports"][run_id]
            self._write_registry(registry)
            return True

    def identifier_for_path(self, path: Path) -> str:
        if path.is_relative_to(self.root):
            return path.relative_to(self.root).as_posix()
        return "imported-" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:32]

    def session_run_id(self, path: Path) -> str:
        """Resolve the exact directory recorded by a desktop job, even after an archive change."""
        if not path.is_absolute() or _is_link(path) or path.resolve() != path:
            raise ValueError("Cartella dell’esperimento non valida.")
        identifier = self.identifier_for_path(path)
        if path.is_relative_to(self.root):
            self._run(identifier)
        else:
            _scoped(path, "run.json", file=True)
            read_run_metadata(path)
            with settings_file_lock(self.registry_path):
                registry = self._registry()
                if registry["imports"].get(identifier) != str(path):
                    registry["imports"][identifier] = str(path)
                    self._write_registry(registry)
        return identifier

    def register_run(self, path: Path | str) -> dict:
        """Register a user-selected run/archive in place; copy no input/output data.

        The host must call this only for an explicitly selected native directory.
        Registration grants read access solely to run-owned files discovered here.
        """
        selected = Path(path).expanduser()
        if _is_link(selected) or not selected.is_dir():
            raise ValueError("Seleziona una cartella di esperimenti esistente, non un collegamento.")
        selected = selected.resolve()
        imported = {}
        for directory, directories, files in os.walk(selected, followlinks=False):
            current = Path(directory)
            directories[:] = [name for name in sorted(directories) if not _is_link(current / name)
                              and name not in {"output", "work", "inputs", ".git"}]
            if "run.json" not in files:
                continue
            directories[:] = []
            _scoped(current, "run.json", file=True)
            read_run_metadata(current)
            imported[self.identifier_for_path(current)] = str(current)
        if not imported:
            raise ValueError("La cartella non contiene esperimenti NewPat con run.json.")
        # Other application windows may import or dismiss cards sharing this
        # registry. Hold the sidecar lock only for the read/merge/write.
        with settings_file_lock(self.registry_path):
            registry = self._registry()
            registry["imports"].update({key: value for key, value in imported.items()
                                        if not Path(value).is_relative_to(self.root)})
            registry["hidden"] = sorted(set(registry["hidden"]) - set(imported.values()))
            self._write_registry(registry)
        return {"imported": list(imported), "count": len(imported)}

    @staticmethod
    def _page(offset, limit):
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("Posizione della pagina non valida.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_PAGE:
            raise ValueError("La pagina deve contenere da 1 a 1000 righe.")
        return offset, limit

    def _metadata(self, run_id):
        run = self._run(run_id)
        return run, read_run_metadata(run)

    def _archive_locations(self, registry):
        hidden = set(registry["hidden"])
        imports = {Path(path): identifier for identifier, path in registry["imports"].items()}
        for directory, directories, files in os.walk(self.root, followlinks=False):
            path = Path(directory)
            if "run.json" in files:
                directories[:] = []
                imports.pop(path, None)  # An imported directory may now belong to this archive.
                if str(path) not in hidden and not _is_link(path / "run.json"):
                    yield path.relative_to(self.root).as_posix(), path, False
            else:
                directories[:] = [name for name in directories
                                  if name not in {"output", "inputs", "work", ".git"} and not _is_link(path / name)]
        for path, identifier in imports.items():
            if str(path) not in hidden:
                yield identifier, path, True

    def _archive_entry(self, run_id, run):
        stamp = (run, _file_stamp(run / "run.json"), _file_stamp(run / "gui.json"))
        cached = self._archive_cache.get(run_id)
        if cached and cached.stamp == stamp:
            return cached
        metadata = read_run_metadata(run)
        samples = sample_rows(metadata)
        name = _run_name(_gui_metadata(run), metadata, run_id)
        started = metadata.get("started_at")
        started = started if isinstance(started, str) else ""
        searchable = " ".join([name, run_id, started, *(s["original_name"] for s in samples),
                               *(s["sample_id"] for s in samples)]).casefold()
        workflow = metadata.get("workflow") in WORKFLOW_STEPS
        active = metadata.get("status") in ("running", "preparing")
        entry = _ArchiveEntry(stamp, started, searchable, workflow, active)
        if not workflow and not active:
            entry.filters = (read_run_status(run, metadata), _marker_types(_standalone_marker(metadata)), None)
        return entry

    def _archive_filters(self, run, entry):
        # Only filtered views inspect off-page workflow state. A running record
        # must consult the observer again even if no files have changed.
        state_stamp = None
        if entry.is_workflow:
            try:
                state_stamp = _file_stamp(_scoped(run, "output/workflow/workflow-state.json"))
            except (OSError, ValueError):
                state_stamp = None
        if entry.filters is not None and entry.workflow_stamp == state_stamp and not entry.recorded_active:
            return entry.filters
        metadata = read_run_metadata(run)
        if entry.is_workflow:
            try:
                steps, _ = _observed_steps(run, metadata)
                markers = tuple({m for s in steps for m in _marker_types(s["marker"])})
            except (OSError, ValueError, KeyError, TypeError):
                markers = ()
        else:
            markers = _marker_types(_standalone_marker(metadata))
        observed = self.status_observer(run, metadata) if self.status_observer else None
        status = observed["status"] if observed else read_run_status(run, metadata)
        filters = (status, markers, observed if entry.recorded_active else None)
        if not entry.recorded_active:
            entry.filters, entry.workflow_stamp = filters, state_stamp
        return filters

    def _unreadable_card(self, identifier, path, imported, exc):
        name = (_translation(("Esperimento importato non disponibile", "Imported experiment unavailable"),
                             self.language) if imported else path.name)
        row = {"id": identifier, "name": name, "status": "unreadable", "workflow": None,
               "started_at": None, "finished_at": None, "version": None, "samples": [],
               "modules": [], "markers": [], "warning": str(exc)}
        if imported:
            row["can_remove"] = not (path / "run.json").is_file()
        return row

    def list_runs(self, query="", status=None, offset=0, limit=100, marker=None, run_id=None) -> dict:
        self._page(offset, limit)
        if not isinstance(query, str) or len(query) > 1000:
            raise ValueError("Ricerca dell’archivio non valida.")
        if marker not in (None, "DNP", "SNP"):
            raise ValueError("Marcatore non valido.")
        if run_id is not None and (not isinstance(run_id, str) or not run_id):
            raise ValueError("Identificativo del risultato non valido.")
        query = query.casefold()
        registry = self._registry()
        found, updated = [], {}
        archive_total, checking = 0, False
        with self._archive_lock:
            for identifier, path, imported in self._archive_locations(registry):
                archive_total += 1
                if run_id is not None and identifier != run_id:
                    if identifier in self._archive_cache:
                        updated[identifier] = self._archive_cache[identifier]
                    continue
                error_row, observation = None, None
                try:
                    run = self._run(identifier, registry["imports"])
                    entry = self._archive_entry(identifier, run)
                    updated[identifier] = entry
                    if query not in entry.searchable:
                        continue
                    if marker or status:
                        actual, markers, observation = self._archive_filters(run, entry)
                        if marker and marker not in markers:
                            continue
                        checking |= bool(status and observation and observation.get("status_reason") == "checking")
                        if status and status != actual:
                            continue
                    started = entry.started
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    error_row = self._unreadable_card(identifier, path, imported, exc)
                    if (marker or status and status != "unreadable"
                            or query not in f"{error_row['name']} {identifier}".casefold()):
                        continue
                    started = ""
                found.append((started, identifier, path, imported, error_row, observation))
            self._archive_cache = updated

        found.sort(key=lambda row: (row[0], row[1]), reverse=True)
        runs = []
        for _, identifier, path, imported, row, observation in found[offset:offset + limit]:
            if row is None:
                try:
                    context = self._context(identifier, imports=registry["imports"], observation=observation)
                    row = self._run_record(identifier, context)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    row = self._unreadable_card(identifier, path, imported, exc)
            runs.append(row)
        return {"runs": runs, "total": len(found), "archive_total": archive_total,
                "checking_status": checking, "offset": offset, "limit": limit,
                "has_more": offset + limit < len(found)}

    def _context(self, run_id, *, imports=None, observation=None) -> dict:
        run = self._run(run_id, imports)
        metadata = read_run_metadata(run)
        parameters = metadata.get("parameters")
        parameters = parameters if isinstance(parameters, dict) else {}
        samples = [{"id": s["sample_id"], "label": s["original_name"], "filename": original_basename(s["original_path"]),
                    "path": s["original_path"], "role": s["role"]} for s in sample_rows(metadata)]
        mapping = parameters.get("sample_mapping")
        biological_ids = {item["sample_id"]: item["biological_id"] for item in mapping
                          if isinstance(item, dict) and isinstance(item.get("sample_id"), str)
                          and isinstance(item.get("biological_id"), str) and item["biological_id"]} if isinstance(mapping, list) else {}
        for sample in samples:
            sample["biological_id"] = biological_ids.get(sample["id"], sample["id"])
        gui = _gui_metadata(run)
        warnings, steps, documents = [], [], []
        workflow = metadata.get("workflow")
        if workflow in WORKFLOW_STEPS:
            try:
                steps, state = _observed_steps(run, metadata)
                documents.append((state, "output/workflow/", None))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                warnings.append({"code": "archive.workflow", "message": str(exc)})
        else:
            marker = _standalone_marker(metadata)
            steps = [{"id": "standalone", "module": workflow, "marker": marker,
                      "status": read_run_status(run, metadata), "sample_id": samples[0]["id"] if len(samples) == 1 else None,
                      "output_prefix": "output/"}]
            try:
                validation = _scoped(run, "work/scientific-validation.json")
                if validation.is_file():
                    documents.append((_json(validation), "", steps[0]))
            except (OSError, ValueError) as exc:
                warnings.append({"code": "archive.validation", "message": str(exc)})
        seen_warnings = set()
        def collect_warnings(value, origin="", depth=0):
            if depth > 25:
                return
            if isinstance(value, list):
                for item in value:
                    collect_warnings(item, origin, depth + 1)
            elif isinstance(value, dict):
                origin = value.get("id", origin) if isinstance(value.get("id", origin), str) else origin
                for key, child in value.items():
                    if key in {"quality_warnings", "input_warnings"} and isinstance(child, list):
                        for warning in child:
                            if not isinstance(warning, dict):
                                continue
                            signature = json.dumps(warning, sort_keys=True, ensure_ascii=False)
                            if signature not in seen_warnings and len(seen_warnings) < 1000:
                                seen_warnings.add(signature)
                                warnings.append({**warning, "step_id": origin or None})
                    else:
                        collect_warnings(child, origin, depth + 1)
        for document, _, _ in documents:
            collect_warnings(document)
        if observation is None and self.status_observer:
            observation = self.status_observer(run, metadata)
        if observation and observation["status"] == "interrupted" and observation.get("status_reason") == "abandoned":
            # Display the interrupted lifecycle without changing completed step
            # evidence or any original workflow/run document.
            for step in steps:
                if step["status"] in {"running", "pending", "preparing"}:
                    step["status"] = "interrupted"
        return {"run": run, "metadata": metadata, "parameters": parameters, "samples": samples, "gui": gui,
                "steps": steps, "documents": documents, "warnings": warnings, "observation": observation}

    @staticmethod
    def _igv_sources(context):
        def records(rows):
            return (row for row in rows if isinstance(row, dict)) if isinstance(rows, list) else ()

        draft = context["gui"].get("draft")
        if isinstance(draft, dict):
            reference, samples = draft.get("reference"), draft.get("samples")
        else:
            parameters = context["parameters"]
            plan = parameters.get("plan")
            if not isinstance(plan, dict):
                return None, []
            mounts = {row["container_path"]: row["host_path"]
                      for row in records(context["metadata"].get("input_mounts"))
                      if isinstance(row.get("container_path"), str) and isinstance(row.get("host_path"), str)}
            references = set()
            for step in records(plan.get("steps")):
                inputs = step.get("inputs")
                if step.get("workflow") in ("dnp-call", "snp-call") and isinstance(inputs, dict):
                    path = inputs.get("reference")
                    if isinstance(path, str) and path in mounts:
                        references.add(mounts[path])
            reference = next(iter(references)) if len(references) == 1 else None
            bams = {row["id"] for row in records(plan.get("samples"))
                    if row.get("kind") == "bam" and isinstance(row.get("id"), str)}
            samples = [{"id": row.get("biological_id") or row["sample_id"],
                        "path": row.get("original_path"), "kind": "bam"}
                       for row in records(parameters.get("sample_mapping"))
                       if isinstance(row.get("sample_id"), str) and row["sample_id"] in bams]
        tracks = [{"name": row.get("id") or Path(row["path"]).name, "path": row["path"]}
                  for row in records(samples) if row.get("kind") == "bam"
                  and isinstance(row.get("path"), str) and row["path"]]
        return reference if isinstance(reference, str) else None, tracks

    def igv_sources(self, run_id):
        context = self._context(run_id)
        fasta, tracks = self._igv_sources(context)
        reference = {"fasta": fasta, "index": ""}
        draft = context["gui"].get("draft")
        recorded = draft.get("reference_genome") if isinstance(draft, dict) else None
        if (isinstance(recorded, dict) and fasta and recorded.get("fasta") == fasta
                and recorded.get("build") in ("grch37", "grch38", "custom")
                and recorded.get("index") == fasta + ".fai"):
            reference["index"] = recorded["index"]
            if recorded["build"] != "custom":
                reference["build"] = recorded["build"]
            for key in ("fasta_sha256", "index_sha256", "gzi_sha256"):
                if key in recorded:
                    reference[key] = recorded[key]
        if fasta:
            # Older runs may have captured full digests in the input manifest.
            evidence = context.get("metadata", {}).get("inputs", [])
            files = {row["path"]: row["sha256"] for row in evidence if isinstance(row, dict)
                     and isinstance(row.get("path"), str) and row.get("sha256")} if isinstance(evidence, list) else {}
            required = {"fasta_sha256": fasta, "index_sha256": fasta + ".fai"}
            if fasta.lower().endswith((".gz", ".bgz", ".bgzf")):
                required["gzi_sha256"] = fasta + ".gzi"
            for key, path in required.items():
                if key not in reference and path in files:
                    reference[key] = files[path]
            if not required.keys() <= reference.keys():
                reference["historical_identity_incomplete"] = True
        return reference, tracks

    def _run_record(self, run_id, context=None):
        ctx = context or self._context(run_id)
        md, gui = ctx["metadata"], ctx["gui"]
        name = _run_name(gui, md, run_id)
        state = dict(ctx.get("observation") or {"status": read_run_status(ctx["run"], md)})
        notes = {
            "checking": ("Verifica dello stato dell’esperimento in corso.", "Checking the experiment’s current state."),
            "abandoned": ("L’esecuzione non risulta più attiva e non è stata finalizzata. I risultati possono essere parziali; puoi rieseguire l’esperimento.", "The run is no longer active and was not finalized. Results may be partial; you can run the experiment again."),
            "unavailable": ("Impossibile confermare se l’esecuzione precedente è ancora attiva. Il runtime potrebbe non essere disponibile oppure un’altra analisi è in corso.", "The previous run’s activity could not be confirmed. The runtime may be unavailable or another analysis may be active."),
            "external": ("Questo esperimento importato non ha uno stato finale registrato. La sua attività non è verificabile su questo computer.", "This imported experiment has no recorded final status. Its activity cannot be verified on this computer."),
            "external_active": ("Il runtime segnala un’esecuzione ancora attiva, avviata fuori da questa sessione.", "The runtime reports an active run started outside this session."),
        }
        state["status_note"] = _translation(notes[state["status_reason"]], self.language) if state.get("status_reason") in notes else None
        source = md.get("source")
        version = recorded_client_version(source)
        reference, tracks = self._igv_sources(ctx)
        has_igv_inputs = bool(reference and tracks)
        return {"id": run_id, "name": name, "workflow": md.get("workflow"), **state,
                "has_igv_inputs": has_igv_inputs, "started_at": md.get("started_at"),
                "finished_at": md.get("finished_at"), "version": version,
                "sample_count": len({s["biological_id"] for s in ctx["samples"]}),
                "samples": ctx["samples"], "modules": sorted({s["module"] for s in ctx["steps"] if s["module"]}),
                "markers": sorted({m for s in ctx["steps"] if s["marker"] for m in _marker_types(s["marker"])}),
                "warnings": ctx["warnings"]}

    def _artifact_index(self, context):
        index, families = {}, []
        step_by_id = {s["id"]: s for s in context["steps"]}
        samples = {s["id"]: s for s in context["samples"]}
        parameters = context["parameters"]
        def actual_sample(sample, role=None):
            if not isinstance(sample, str):
                return None
            if sample in samples:
                return sample
            if role:
                candidate = parameters.get(role + "_prefix", role.title()) + sample
                if candidate in samples:
                    return candidate
            return sample
        def visit(value, prefix, inherited, depth=0):
            if depth > 30:
                return
            if isinstance(value, list):
                for item in value:
                    visit(item, prefix, inherited, depth + 1)
                return
            if not isinstance(value, dict):
                return
            info = dict(inherited)
            if isinstance(value.get("id"), str) and value["id"] in step_by_id and "workflow" in value:
                info.update(step_by_id[value["id"]])
                info["step_id"] = info.pop("id")
            if isinstance(value.get("sample"), str):
                info["sample_id"] = actual_sample(value["sample"])
            for key in ("native_name", "analysis", "cutoff"):
                if key in value:
                    info[key] = value[key]
            family_key = "pair" if "native_pair" in value else "trio" if "native_trio" in value else None
            if family_key:
                info.update(family_id=value.get(family_key), native_family=value.get("native_" + family_key))
                family = {"id": info["family_id"], "native_id": info["native_family"],
                          "module": info.get("module"), "marker": info.get("marker"), "step_id": info.get("step_id")}
                for role in ("mother", "father", "child"):
                    ref = value.get(role)
                    if isinstance(ref, dict):
                        family[role] = actual_sample(ref.get("sample"), role)
                if family not in families:
                    families.append(family)
            path = value.get("path")
            if isinstance(path, str):
                relative = prefix + path
                try:
                    _scoped(context["run"], relative)
                except ValueError:
                    pass
                else:
                    # Do not use presentation copies to overwrite canonical identity.
                    if "/presentation/" not in relative:
                        record = {k: v for k, v in info.items() if k in {"module", "marker", "step_id", "sample_id", "family_id", "native_family", "native_name", "analysis", "cutoff"}}
                        support = value.get("prenatal_support")
                        if isinstance(support, dict):
                            threshold = support.get("median_fetal_reads")
                            if type(threshold) is int and threshold >= 0:
                                record["median_fetal_reads"] = threshold
                            used = support.get("paternal_used_at_median")
                            if type(used) is int and used >= 0:
                                record["paternal_used_at_median"] = used
                        if "sha256" in value:
                            # A malformed fingerprint is distinct from an old record without one.
                            record["recorded_sha256"] = value["sha256"] if isinstance(value["sha256"], str) else ""
                        index[relative] = {**index.get(relative, {}), **record}
            for key, item in value.items():
                if key not in {"source", "request", "command", "script_sha256"}:
                    visit(item, prefix, info, depth + 1)
        for document, prefix, standalone in context["documents"]:
            inherited = {} if standalone is None else {"module": standalone["module"], "marker": standalone["marker"], "step_id": standalone["id"]}
            visit(document, prefix, inherited)
        return index, families

    def _integrity_warnings(self, context, status):
        run = context["run"]
        sealed, failure = check_receipt(self.receipts, run, context["metadata"])
        if not sealed:
            return []
        if failure == "receipt" and status in {"preparing", "running"}:
            message = _translation((
                "Analisi in corso. Il referto sarà disponibile dopo la verifica finale dei risultati.",
                "Analysis in progress. Reports become available after the final result verification.",
            ), self.language)
            return [{"code": "archive.integrity", "pending": True, "message": message}]

        def error(name, step_id=None):
            message = _translation((
                f"Integrità non verificata ({name}). Referto bloccato. Riaprire l’originale verificato o rieseguire l’analisi.",
                f"Integrity verification failed ({name}). Report blocked. Reopen the verified original or rerun the analysis.",
            ), self.language)
            return {"code": "archive.integrity", "step_id": step_id, "message": message}

        if failure or not context["documents"]:
            return [error(failure or "inventory")]
        warnings = []
        observed = set()

        def verify(value, prefix, step_id):
            if isinstance(value, list):
                for item in value:
                    verify(item, prefix, step_id)
            elif isinstance(value, dict):
                if "workflow" in value and isinstance(value.get("id"), str):
                    step_id = value["id"]
                path = value.get("path")
                if isinstance(path, str) and "sha256" in value:
                    relative = prefix + path
                    if relative.startswith("output/") and not PurePosixPath(path).is_absolute():
                        digest = value["sha256"]
                        key = (relative, str(digest))
                        if key not in observed:
                            observed.add(key)
                            try:
                                source = _scoped(run, relative, file=True)
                                with source.open("rb") as stream:
                                    matches = hashlib.file_digest(stream, "sha256").hexdigest() == digest
                            except (OSError, ValueError):
                                matches = False
                            if not matches:
                                warnings.append(error(relative, step_id))
                for item in value.values():
                    if isinstance(item, (list, dict)):
                        verify(item, prefix, step_id)

        for document, prefix, standalone in context["documents"]:
            if standalone:
                verify(document.get("artifacts", {}), prefix, standalone["id"])
            else:
                for step in document.get("steps", []):
                    verify(step.get("artifacts", {}), prefix, step["id"])
                verify(document.get("snp_summary", []), prefix, None)
                verify(document.get("presentation", {}), prefix, None)
        if not observed:
            warnings.append(error("inventory"))
        return warnings

    def metadata(self, run_id) -> dict:
        """Validated original metadata for rebuilding a plan; never frontend paths."""
        return self._metadata(run_id)[1]

    def get_run(self, run_id) -> dict:
        context = self._context(run_id)
        record = self._run_record(run_id, context)
        record["integrity_required"] = context["metadata"].get("result_receipt") == 1
        record["warnings"].extend(self._integrity_warnings(context, record["status"]))
        # Read applied selections from the engine inventory covered by the local receipt.
        if record["integrity_required"] and not any(w.get("code") == "archive.integrity" for w in record["warnings"]):
            reviews = {step["id"]: step["locus_reviews"] for document, _, _ in context["documents"]
                       for step in document.get("steps", []) if step.get("status") == "succeeded" and step.get("locus_reviews")}
            if reviews:
                record["locus_reviews"] = reviews
        _, families = self._artifact_index(context)
        settings = []
        dnp_acquisitions = []
        dnp_worker_reductions = []
        execution = context["gui"].get("execution", context["metadata"].get("execution_options"))
        admission = context["metadata"].get("concurrent_execution")
        if isinstance(admission, dict) and admission:
            execution = context["metadata"].get("execution_options", execution)
        requested = admission.get("requested_options", execution) if isinstance(admission, dict) else execution
        for step in context["steps"]:
            if step["module"] == "dnp-call":
                step_id = None if step["output_prefix"] == "output/" else step["id"]
                decision = read_dnp_access(context["run"], step_id)
                if decision is not None:
                    dnp_acquisitions.append(decision)
                dnp_worker_reductions.extend(_dnp_worker_reductions(context["run"], step_id, requested, decision))
            try:
                path = _scoped(context["run"], step["output_prefix"] + "scientific-settings.json")
                if path.is_file():
                    settings.append({"step_id": step["id"], "module": step["module"], "marker": step["marker"], "document": _json(path)})
            except (OSError, ValueError) as exc:
                record["warnings"].append({"code": "archive.settings", "message": str(exc)})
        record.update(steps=context["steps"], families=families, settings=settings,
                      dnp_acquisitions=dnp_acquisitions, dnp_worker_reductions=dnp_worker_reductions,
                      draft=context["gui"].get("draft"), execution=execution,
                      configuration_source="gui" if context["gui"].get("draft") else "run",
                      recorded_parameters=context["parameters"], error=context["metadata"].get("error"))
        return record

    def _file_descriptors(self, run_id, context=None, *, artifact_index=None):
        context = context or self._context(run_id)
        run = context["run"]
        index, families = artifact_index if artifact_index is not None else self._artifact_index(context)
        samples = {s["id"]: s for s in context["samples"]}
        paths = []
        output = _scoped(run, "output")
        if output.is_dir():
            for directory, directories, files in os.walk(output, followlinks=False):
                current = Path(directory)
                directories[:] = sorted(name for name in directories if not _is_link(current / name)
                                        and name not in {"work", "inputs", "parallel", "__pycache__"})
                for name in sorted(files):
                    path = current / name
                    if _is_link(path) or not path.is_file():
                        continue
                    paths.append(path)
        # Standalone runs keep artifact identities and quality warnings here;
        # retain that evidence when exported results are opened elsewhere.
        # Other work files remain private and are not included in the export.
        for name in ("run.json", "gui.json", "execution.log", "run-report.html", "sample-map.tsv",
                     "work/scientific-validation.json"):
            try:
                path = _scoped(run, name)
                if path.is_file():
                    paths.append(path)
            except ValueError:
                continue
        descriptors = []
        for path in paths:
            relative = path.relative_to(run).as_posix()
            info = dict(index.get(relative, {}))
            step = next((step for step in context["steps"] if relative.startswith(step["output_prefix"])), None)
            if step:
                for key in ("module", "marker", "sample_id"):
                    if key not in info and step.get(key) is not None:
                        info[key] = step[key]
                info.setdefault("step_id", step["id"])
            # If no validated artifact mapping exists, retain the native alias.
            # Never infer a biological role from a filename or sample ordering.
            if step and "plots" in path.parts and not info.get("sample_id"):
                native_alias = path.parent.name
                mapped = next((v for v in index.values() if v.get("step_id") == step["id"]
                               and v.get("native_name") == native_alias and v.get("sample_id")), None)
                if mapped:
                    info["sample_id"] = mapped["sample_id"]
            if relative.startswith("output/workflow/snp_summary/"):
                info.update(module="snp-call", marker="SNP", group_id=PurePosixPath(relative).parts[3])
            sample = info.get("sample_id")
            family = next((f for f in families if f["id"] == info.get("family_id") and f.get("step_id") == info.get("step_id")), None)
            display = samples.get(sample, {}).get("label", sample)
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            descriptors.append({"id": hashlib.sha256(relative.encode("utf-8")).hexdigest()[:32],
                                "relative_path": relative, "name": path.name, "kind": _file_kind(path),
                                "label": _file_label(path.name, self.language), "size_bytes": size,
                                "canonical": "presentation" not in path.relative_to(run).parts,
                                "sample_label": display, "family_label": self._family_label(family, samples),
                                **info})
        descriptors.sort(key=lambda f: (not f["canonical"], f.get("module", ""), f.get("marker", ""), f["relative_path"]))
        return descriptors

    @staticmethod
    def _family_label(family, samples):
        if not family:
            return None
        ids = [family.get(role) for role in ("mother", "father", "child") if family.get(role)]
        return " / ".join(samples.get(s, {}).get("label", s) for s in ids) or family["id"]

    def files(self, run_id) -> list[dict]:
        return self._file_descriptors(run_id)

    def caller_count_tables(self, run_id, successful_steps, sample_ids):
        """Resolve reusable native counts from one inventory and check recorded hashes."""
        if not successful_steps:
            return
        context = self._context(run_id)
        artifacts = self._artifact_index(context)

        def eligible(info, name):
            marker = info.get("marker")
            return (marker in {"DNP", "SNP"} and info.get("module") == marker.lower() + "-call"
                    and info.get("step_id") in successful_steps and info.get("sample_id") in sample_ids
                    and (name.startswith("full_output_") or name == "SNPcall_output.txt"))

        # A successful step can refer to a table that has since been deleted.
        # Enforce only the file identities actually recorded in older runs.
        for relative, info in artifacts[0].items():
            if eligible(info, PurePosixPath(relative).name):
                self.require_count_table(_scoped(context["run"], relative))
        for entry in self._file_descriptors(run_id, context, artifact_index=artifacts):
            if entry["canonical"] and eligible(entry, entry["name"]):
                path = _scoped(context["run"], entry["relative_path"], file=True)
                self.verify_count_table(path, entry.get("recorded_sha256"))
                yield entry, path

    def require_count_table(self, path):
        if not path.is_file():
            raise ValueError(_translation((
                f"La tabella dei conteggi {path.name} non è disponibile. Controlla i file dell’esperimento.",
                f"The recorded count table {path.name} is unavailable. Check the experiment files."
            ), self.language))

    def verify_count_table(self, path, digest, size=None):
        """Check the evidence actually recorded for an output or imported count table."""
        changed = type(size) is int and path.stat().st_size != size
        if not changed and digest is not None:
            with path.open("rb") as stream:
                changed = hashlib.file_digest(stream, "sha256").hexdigest() != digest
        if changed:
            raise _TableChanged(_translation((
                f"La tabella dei conteggi {path.name} è cambiata dopo la verifica dell’esperimento.",
                f"The count table {path.name} has changed since the experiment was verified."
            ), self.language))

    def export_paths(self, run_id) -> list[tuple[Path, str]]:
        """Validate the in-scope files for one export using a single inventory."""
        context = self._context(run_id)
        return [(_scoped(context["run"], item["relative_path"], file=True), item["relative_path"])
                for item in self._file_descriptors(run_id, context)]

    def _file(self, run_id, file_id):
        if not isinstance(file_id, str) or not re.fullmatch(r"[a-f0-9]{32}", file_id):
            raise ValueError("Identificativo del file non valido.")
        run = self._run(run_id)
        descriptor = next((item for item in self._file_descriptors(run_id) if item["id"] == file_id), None)
        if descriptor is None:
            raise ValueError("Il file non appartiene ai risultati dell’esperimento.")
        return _scoped(run, descriptor["relative_path"], file=True), descriptor

    def file_path(self, run_id, file_id) -> Path:
        return self._file(run_id, file_id)[0]

    def file_info(self, run_id, file_id) -> dict:
        return self._file(run_id, file_id)[1]

    def report_table(self, run_id, descriptor, *, limit, require_digest, curve=False):
        """Read the file and digest selected for this report, including on an early preview."""
        digest = descriptor.get("recorded_sha256")
        if require_digest and not digest:
            raise ValidationError(_translation((
                f"Manca l’impronta verificata per {descriptor['name']}. Riapri i risultati.",
                f"The verified digest for {descriptor['name']} is missing. Reopen the results."), self.language))
        unavailable = _translation((f"Il file verificato {descriptor['name']} non è disponibile. Riapri i risultati.",
                                    f"The verified file {descriptor['name']} is unavailable. Reopen the results."), self.language)
        try:
            path = _scoped(self._run(run_id), descriptor["relative_path"], file=True)
        except (OSError, ValueError) as exc:
            if require_digest:
                raise ValidationError(unavailable) from exc
            raise
        try:
            if curve:
                return self._curve(path, descriptor, digest=digest)
            return self._table_page(run_id, path, descriptor, 0, limit, "", {}, digest=digest)
        except (_TableChanged, OSError) as exc:
            if require_digest:
                raise ValidationError(str(exc) if isinstance(exc, _TableChanged) else unavailable) from exc
            raise

    def table(self, run_id, file_id, offset=0, limit=100, query="", filters=None) -> dict:
        self._page(offset, limit)
        path, descriptor = self._file(run_id, file_id)
        return self._table_page(run_id, path, descriptor, offset, limit, query, filters)

    def _table_page(self, run_id, path, descriptor, offset, limit, query, filters, *, digest=None):
        if descriptor["kind"] != "table":
            raise ValueError("Il risultato selezionato non è una tabella.")
        if not isinstance(query, str) or len(query) > 1000 or not isinstance(filters or {}, dict):
            raise ValueError("Filtri della tabella non validi.")
        filters = filters or {}
        snapshot = _signature(path)
        total = matched = 0
        result = []
        row_numbers = []
        needle = query.casefold()
        message = _translation((f"La tabella {path.name} è cambiata dopo la verifica dell’esperimento.",
                                f"The table {path.name} has changed since the experiment was verified."), self.language)
        with _open_table(path, digest=digest, mismatch=message) as (columns, records):
            if any(k not in columns or not isinstance(v, (str, list)) or isinstance(v, list) and
                   (len(v) > 100 or any(not isinstance(x, str) for x in v)) for k, v in filters.items()):
                raise ValueError("Filtro su una colonna non disponibile.")
            allowed = [(columns.index(key), {value} if isinstance(value, str) else set(value))
                       for key, value in filters.items()]
            for fields in records:
                total += 1
                if needle and not any(needle in value.casefold() for value in fields):
                    continue
                if allowed and any(fields[i] not in values for i, values in allowed):
                    continue
                if offset <= matched < offset + limit:
                    result.append(dict(zip(columns, fields)))
                    row_numbers.append(total - 1)
                matched += 1
        if snapshot != _signature(path):
            raise _TableChanged(_translation(("Il risultato è cambiato durante la lettura. Aggiorna la pagina.",
                                              "The result changed while reading. Refresh the page."), self.language))
        context = self._context(run_id)
        sample_labels = {s["id"]: s["label"] for s in context["samples"]}
        artifact_index, _ = self._artifact_index(context)
        for item in artifact_index.values():
            if item.get("step_id") == descriptor.get("step_id") and item.get("native_name") and item.get("sample_id"):
                sample_labels[item["native_name"]] = sample_labels.get(item["sample_id"], item["sample_id"])
        if descriptor.get("sample_id"):
            # SNP standalone summaries always name their one internal column sample_0001.
            sample_labels["sample_0001"] = descriptor.get("sample_label") or descriptor["sample_id"]
        return {"file": descriptor, "columns": [column_description(k, language=self.language, samples=sample_labels, headers=columns) for k in columns],
                "rows": result, "row_numbers": row_numbers, "total": total, "matched": matched,
                "offset": offset, "limit": limit, "has_more": offset + limit < matched}

    def curve(self, run_id, file_id) -> dict:
        """Read a complete recorded curve; never reconstruct or truncate values.

        This separate bounded read avoids rescanning large native tables once per
        page. Larger curves remain available through the table and original PDF.
        """
        path, descriptor = self._file(run_id, file_id)
        return self._curve(path, descriptor)

    def _curve(self, path, descriptor, *, digest=None):
        module = descriptor.get("module")
        if (descriptor["kind"] != "table" or not descriptor["canonical"] or
                module not in {"cpi", "cpin"} or
                not _CPI_CURVE_NAME.search(descriptor["name"])):
            raise ValueError(_translation(("Il risultato selezionato non è una curva CPI prenatale o postnatale.",
                                           "The selected result is not a prenatal or postnatal CPI curve."), self.language))
        too_large = _translation((
            "La curva supera il limite del grafico interattivo. Consulta la tabella completa o il PDF originale.",
            "The curve exceeds the interactive chart limit. Open the full table or original PDF."), self.language)
        snapshot = _signature(path)
        if snapshot[0] > _MAX_CURVE_BYTES:
            if digest is not None:
                self.verify_count_table(path, digest)
            raise ValueError(too_large)
        x_key, y_key, through_key = (("Iteration", "log_CPI", None) if module == "cpi" else
                                     ("Min_child_reads", "Log10_CPI", "Through_min_child_reads"))
        message = _translation((f"La curva {path.name} è cambiata dopo la verifica dell’esperimento.",
                                f"The curve {path.name} has changed since the experiment was verified."), self.language)
        rows = []
        with _open_table(path, digest=digest, mismatch=message) as (columns, records):
            if not {x_key, y_key, *([through_key] if through_key else [])}.issubset(columns):
                raise ValueError(_translation(("La tabella non contiene le colonne richieste dalla curva.",
                                               "The table does not contain the required curve columns."), self.language))
            size = sum(len(column.encode("utf-8")) for column in columns)
            for fields in records:
                size += sum(len(value.encode("utf-8")) for value in fields)
                if len(rows) >= _MAX_CURVE_ROWS or size > _MAX_CURVE_BYTES:
                    raise ValueError(too_large)
                rows.append(dict(zip(columns, fields)))
        if snapshot != _signature(path):
            raise _TableChanged(_translation(("La curva è cambiata durante la lettura. Aggiorna la pagina.",
                                              "The curve changed while reading. Refresh the page."), self.language))
        return {"file": descriptor,
                "columns": [column_description(key, language=self.language, headers=columns) for key in columns],
                "rows": rows, "row_numbers": list(range(len(rows))), "total": len(rows), "matched": len(rows),
                "offset": 0, "limit": _MAX_CURVE_ROWS, "has_more": False,
                "curve": {"x_key": x_key, "y_key": y_key, "through_key": through_key,
                          "interval_endpoints": "inclusive" if through_key else None}}

    def _metric(self, key, value, *, headers=()):
        result = column_description(key, language=self.language, headers=headers)
        result["value"] = None if value is None or value in MISSING else value
        result["raw_value"] = value
        result["available"] = result["value"] is not None
        return result

    def _summary_metric(self, key, row):
        # The original cell remains available in the detail table even when
        # an imported or incomplete archive contains an inconsistent estimate.
        value = row.get(key)
        metric = self._metric(key, value, headers=row)
        if not metric["available"]:
            return metric
        if key in {"Marker_autosomes", "Marker_x", "Marker_y"}:
            if value not in {"SNP", "DNP"}:
                metric.update(value=None, available=False)
            return metric
        if key == "Fetal_sex":
            if value not in metric["values"]:
                metric.update(value=None, available=False)
            return metric
        try:
            numeric = Decimal(value)
            valid = numeric.is_finite()
            if key in {"Ratio_A", "Ratio_B", "Ratio_C"}:
                valid = (numeric.is_finite() or value == "Inf") and numeric >= 0
            elif key in {"N_A_sites", "N_X_sites", "N_Y_sites_used", "informative_sites", "N_sites_mother", "N_sites_father", "N_sites",
                       "N_sites_HET_child", "N_sites_HOM_child", "paternal_used_at_median",
                        "Matching_sites", "Mismatching_sites", "No_obligatory_allele_sites"}:
                valid = _read_count(value) is not None
            elif key in {"mean_contamination", "sd_contamination"}:
                count = _read_count(row.get("informative_sites"))
                minimum_sites = 2 if key == "sd_contamination" else 1
                valid = valid and 0 <= numeric <= 1 and count is not None and count >= minimum_sites
            elif key in {"CPI", "Log10_CPI", "CPI_medianFF", "Median_fetal_fraction_percent"}:
                support = {"CPI": ("N_sites",), "Log10_CPI": ("N_sites",),
                           "CPI_medianFF": _prenatal_support_fields(row),
                           "Median_fetal_fraction_percent": ("N_sites_mother",)}[key]
                # Some older summaries omit the count columns. A present entry
                # must record positive support before we highlight its estimate.
                valid = valid and all(_read_count(row[field]) for field in support if field in row)
                if key in {"CPI", "Median_fetal_fraction_percent"}:
                    valid = valid and numeric >= 0
        except (ValueError, TypeError, InvalidOperation):
            valid = False
        if not valid:
            metric.update(value=None, available=False)
        return metric

    def _calling_stats(self, path, digest=None):
        signature = _signature(path)
        key = (str(path), signature, digest)
        with self._lock:
            cached = self._stats_cache.get(key)
        if cached is not None:
            if digest is not None:
                self.verify_count_table(path, digest)
            return dict(cached)
        count = reads = missing_counts = 0
        counts = Counter()
        message = f"{path.name}: " + _translation(("La tabella dei genotipi è cambiata dopo la verifica dell’esperimento.",
                                                   "The genotype table has changed since the experiment was verified."), self.language)
        with _open_table(path, digest=digest, mismatch=message) as (columns, records):
            recognized = "GT" in columns
            genotype_column = columns.index("GT") if recognized else None
            depth_column = columns.index("total_count") if "total_count" in columns else None
            for fields in records:
                count += 1
                genotype = fields[genotype_column] if genotype_column is not None else None
                if genotype in {"0/0", "0/1", "1/1"}:
                    counts[genotype] += 1
                elif genotype in MISSING:
                    counts["unassigned"] += 1
                else:
                    recognized = False
                n = _read_count(fields[depth_column]) if depth_column is not None else None
                if n is not None:
                    reads += n
                else:
                    missing_counts += 1
        if signature != _signature(path):
            raise ValueError("La tabella dei genotipi è cambiata durante la lettura.")
        result = {"site_count": count, "assigned": count - counts["unassigned"] if recognized else None,
                  "unassigned": counts["unassigned"] if recognized else None,
                  "read_observations": None if missing_counts else reads,
                  "sites_with_missing_read_counts": missing_counts,
                  "genotype_counts": dict(counts) if recognized else None}
        with self._lock:
            if len(self._stats_cache) >= 256:
                self._stats_cache.pop(next(iter(self._stats_cache)))
            self._stats_cache[key] = result
        return dict(result)

    def overview(self, run_id, module=None, marker=None) -> dict:
        if module is not None and module not in MODULE_LABELS:
            raise ValueError("Analisi dei risultati non riconosciuta.")
        if marker is not None and marker not in {"DNP", "SNP"}:
            raise ValueError("Marcatore dei risultati non riconosciuto.")
        context = self._context(run_id)
        artifact_index = self._artifact_index(context)
        files = self._file_descriptors(run_id, context, artifact_index=artifact_index)
        indexed, families = artifact_index
        samples = {s["id"]: s for s in context["samples"]}
        groups = {}
        step_status = {step["id"]: step["status"] for step in context["steps"]}
        for step in context["steps"]:
            key = step["module"], step["marker"]
            if key[0] not in MODULE_LABELS or module and module != key[0] or marker and marker not in _marker_types(key[1]):
                continue
            group = groups.setdefault(key, {"module": key[0], "label": _translation(MODULE_LABELS[key[0]], self.language),
                                           "marker": key[1], "status": step["status"], "steps": [], "entries": [], "warnings": [], "files": []})
            group["steps"].append(step)
            if step["status"] != "succeeded":
                group["status"] = step["status"]
        for key, group in groups.items():
            relevant = [f for f in files if (f.get("module"), f.get("marker")) == key and f["canonical"]]
            group["files"] = relevant
            if key[0] in {"dnp-call", "snp-call"}:
                for f in relevant:
                    if not (f["name"].startswith("full_output_") or f["name"] == "SNPcall_output.txt"):
                        continue
                    try:
                        stats = self._calling_stats(_scoped(context["run"], f["relative_path"], file=True),
                                                    f.get("recorded_sha256"))
                        metrics = [self._metric(k, None if stats[k] is None else str(stats[k]))
                                   for k in ("site_count", "assigned", "unassigned", "read_observations")]
                        genotype_counts = stats["genotype_counts"]
                        distribution = [self._metric(k, str(genotype_counts.get(gt, 0)) if genotype_counts is not None else None)
                                        for k, gt in (("hom_ref", "0/0"), ("heterozygous", "0/1"), ("hom_alt", "1/1"))]
                        group["entries"].append({"sample_id": f.get("sample_id"), "sample_label": f.get("sample_label"),
                            "label": f.get("sample_label") or f["name"], "file_id": f["id"], **stats, "metrics": metrics,
                            "summary": {"kind": "genotypes", "step_status": step_status.get(f.get("step_id")),
                                        "metrics": [*metrics[:3], *distribution]},
                            "plot_file_ids": [p["id"] for p in relevant if p["kind"] == "pdf" and
                                              (p.get("sample_id") == f.get("sample_id") or not p.get("sample_id"))]})
                    except (OSError, ValueError) as exc:
                        group["warnings"].append(str(exc))
                group["matrix_file_ids"] = [f["id"] for f in relevant if f["name"] in {"output_AllGenotypes.txt", "SNPcall_AllGenotypes.txt", "merged_genotypes.tsv"}]
                continue
            name = {"fetal-sex": "Fetal_sex_summary.txt", "contamination": "contamination_summary.txt", "cpi": "Summary_FetalFraction_CPI.csv", "cpin": "Summary_Postnatal_CPI.txt"}[key[0]]
            prefixes = {step["id"]: step["output_prefix"] for step in group["steps"]}
            settings_files = {f["step_id"]: f for f in relevant if f.get("step_id") in prefixes
                              and f["relative_path"] == prefixes[f["step_id"]] + "scientific-settings.json"}
            summaries = {f["step_id"]: f for f in relevant if f.get("step_id") in prefixes
                         and f["relative_path"] == prefixes[f["step_id"]] + name}
            if key[0] == "contamination":
                native_samples = {}
                for relative, info in indexed.items():
                    native, sample = info.get("native_name"), info.get("sample_id")
                    owner = info.get("step_id")
                    if (owner in prefixes and isinstance(native, str) and isinstance(sample, str)
                            and relative == f"{prefixes[owner]}contamination_{native}.txt"):
                        native_samples[(owner, native)] = sample
                site_tables = {(f["step_id"], f["native_name"]): f for f in relevant
                               if f.get("step_id") in prefixes and isinstance(f.get("native_name"), str)
                               and f["relative_path"] == f"{prefixes[f['step_id']]}contamination_{f['native_name']}.txt"}
            for step_id in prefixes:
                summary = summaries.get(step_id)
                if summary is None:
                    if step_status[step_id] == "succeeded":
                        group["warnings"].append(f"{prefixes[step_id]}{name}: " + _translation((
                            "Il riepilogo non è disponibile.", "The summary is unavailable."), self.language))
                    continue
                try:
                    path = _scoped(context["run"], summary["relative_path"], file=True)
                    digest = summary.get("recorded_sha256")
                    rows = _summary_rows(path, digest, self.language)
                    group.setdefault("summary_truncated", False)
                    if len(rows) > _MAX_SUMMARY:
                        group["summary_truncated"] = True
                        group["warnings"].append(_translation((
                            "L’elenco mostra fino a 10.000 righe per tabella. Le altre righe sono consultabili nella tabella originale.",
                            "The list shows up to 10,000 rows per table. Additional rows are available in the original table."
                        ), self.language))
                    if digest is None:
                        summary["verification_note"] = _translation((
                            "L’archivio non contiene l’impronta SHA-256 per verificare questo riepilogo.",
                            "The archive contains no SHA-256 digest to verify this summary."
                        ), self.language)
                        group["warnings"].append(f"{summary['relative_path']}: {summary['verification_note']}")
                    guides, guide_note = None, None
                    if key[0] in {"cpi", "cpin"} and step_status[step_id] == "succeeded":
                        guides, guide_note = _cpi_guides(context["run"], settings_files.get(step_id), key[0], self.language)
                        if guide_note:
                            group["warnings"].append(f"{step_id} — {guide_note}")
                    for count, row in enumerate(islice(rows, _MAX_SUMMARY), 1):
                        entry = {"file_id": summary["id"], "row": row, "row_number": count - 1, "metrics": [],
                                 "step_id": summary.get("step_id"), "curve_file_ids": [], "plot_file_ids": []}
                        if key[0] == "fetal-sex":
                            assignment = context["parameters"].get("fetal_sex")
                            subject = assignment.get("sample_id") if isinstance(assignment, dict) else None
                            subject = subject if isinstance(subject, str) and subject else row.get("Sample")
                            entry.update(sample_id=subject, sample_label=subject, label=subject)
                            entry["site_tables"] = {f["name"]: f["id"] for f in relevant
                                if f.get("step_id") == summary["step_id"] and f["relative_path"] == prefixes[summary["step_id"]] + f["name"]
                                and f["name"] in {"Autosomal_informative_sites.txt", "X_informative_sites.txt", "Y_sites.txt"}}
                            metric_keys = ["Fetal_sex", "Ratio_A", "Ratio_B", "Ratio_C",
                                           "N_A_sites", "N_X_sites", "N_Y_sites_used", "MFF_A", "MFF_X", "MFF_Y"]
                            metric_keys.extend(k for k in ("Marker_autosomes", "Marker_x", "Marker_y") if k in row)
                        elif key[0] == "contamination":
                            native = row.get("individuo")
                            table = site_tables.get((step_id, native))
                            sample_id = native_samples.get((step_id, native), native)
                            entry.update(sample_id=sample_id, sample_label=samples.get(sample_id, {}).get("label", sample_id),
                                         label=samples.get(sample_id, {}).get("label", sample_id), site_file_id=table["id"] if table else None)
                            metric_keys = ["mean_contamination", "sd_contamination", "informative_sites"]
                        else:
                            native = row.get("Pair" if key[0] == "cpi" else "Trio")
                            family = next((f for f in families if f["native_id"] == native and f["step_id"] == summary.get("step_id")), None)
                            family_id = family["id"] if family else native
                            analysis = row.get("Analysis")
                            entry.update(family_id=family_id, family_label=self._family_label(family, samples),
                                         label=self._family_label(family, samples) or family_id, analysis=analysis,
                                         native_family=native, cutoff=row.get("Cutoff"))
                            related = [f for f in relevant if f.get("step_id") == summary.get("step_id") and f.get("family_id") == family_id]
                            curves = [f for f in related if f["kind"] == "table" and _CPI_CURVE_NAME.search(f["name"])
                                      and (not analysis or f.get("analysis") == analysis)
                                      and (key[0] != "cpi" or f.get("cutoff") == row.get("Cutoff"))]
                            entry["curve_file_ids"] = [f["id"] for f in curves]
                            entry["plot_file_ids"] = [f["id"] for f in related if f["kind"] == "pdf" and
                                                       (not analysis or f.get("analysis") == analysis)]
                            sites = [f for f in related if f["name"].endswith(("_sites.tsv", "_sites.txt")) and
                                     (key[0] != "cpi" or f["name"].endswith("_HOM_child_sites.txt") and
                                      f.get("cutoff") == row.get("Cutoff"))]
                            entry["site_file_id"] = sites[0]["id"] if len(sites) == 1 else None
                            if key[0] == "cpi":
                                counts = [f["paternal_used_at_median"] for f in related
                                          if f["id"] in entry["curve_file_ids"] and "paternal_used_at_median" in f]
                                if "Include_homozygous_child" in row:
                                    het = _read_count(row.get("N_sites_HET_child"))
                                    hom = _read_count(row.get("N_sites_HOM_child"))
                                    if het is not None and hom is not None and row.get("CPI_medianFF") not in MISSING:
                                        row["paternal_used_at_median"] = str(het + hom)
                                elif len(counts) == 1:
                                    row["paternal_used_at_median"] = str(counts[0])
                            metric_keys = (["Median_fetal_fraction_percent", "CPI_medianFF", "N_sites_mother", "N_sites_father"]
                                           if key[0] == "cpi" else ["CPI", "Log10_CPI", "N_sites", "Matching_sites", "Mismatching_sites"])
                        if key[0] == "cpin" and "No_obligatory_allele_sites" in row:
                            metric_keys.append("No_obligatory_allele_sites")
                        if "paternal_used_at_median" in row and key[0] == "cpi":
                            metric_keys.append("paternal_used_at_median")
                        if count == 1:
                            group.setdefault("summary_columns", {}).update(
                                (k, column_description(k, language=self.language, headers=row)) for k in row)
                        entry["metrics"] = [self._metric(k, row.get(k), headers=row) for k in metric_keys]
                        summary_keys = (("CPI_medianFF", *metric_keys[2:], "Median_fetal_fraction_percent")
                                        if key[0] == "cpi" else metric_keys)
                        entry["summary"] = {
                            "kind": {"fetal-sex": "fetal_sex", "cpi": "prenatal_cpi", "cpin": "postnatal_cpi", "contamination": "contamination"}[key[0]],
                            "step_status": step_status.get(summary.get("step_id")),
                            "metrics": [self._summary_metric(field, row) for field in summary_keys],
                        }
                        if key[0] == "cpi" or key[0] == "cpin" and "Mismatch_probability" in row:
                            if step_status[step_id] != "succeeded":
                                entry["summary"]["guide_band"] = None
                            else:
                                entry["summary"].update(_cpi_result(
                                    row, key[0], key[1], guides, guide_note, self.language, summary_note=summary.get("verification_note"),
                                    run=context["run"], curve=curves[0] if len(curves) == 1 else None))
                                if key[0] == "cpi":
                                    metric = entry["summary"]["metrics"][0]
                                    value = _finite_log(row.get("Log10_CPI_medianFF"))
                                    band = entry["summary"]["guide_band"]
                                    if value is None and band and _finite_log(row.get("CPI_medianFF")) != Decimal(band["log_value"]):
                                        value = Decimal(band["log_value"])
                                    if value is not None and metric["available"]:
                                        metric.update(value=str(value), description=_translation(FIELDS["Log10_CPI_medianFF"], self.language))

                        group["entries"].append(entry)
                except (OSError, ValueError) as exc:
                    group["warnings"].append(f"{summary['relative_path']}: {exc}")
            if key[0] == "contamination":
                _scope_contamination(group, context, families, native_samples, self.language)
        return {"run_id": run_id, "modules": list(groups.values()), "warnings": context["warnings"],
                "not_run": [m for m in MODULE_LABELS if m not in {s["module"] for s in context["steps"]}],
                "interpretation": {k: _translation(text, self.language) for k, text in {
                    "missing": ("NA indica un valore non disponibile; non equivale a zero.", "NA indicates an unavailable value; it is not zero."),
                    "read_observations": ("Somma delle osservazioni dei siti, non conteggio di letture uniche.", "Sum of observations across sites, not a count of unique reads."),
                    "curve_intervals": ("Gli estremi degli intervalli della curva del CPI postnatale sono inclusi.", "Postnatal CPI curve interval endpoints are inclusive."),
                    "technical_status": ("Il completamento dell’esecuzione non è una validazione clinica.", "Successful execution is not clinical validation.")}.items()}}
