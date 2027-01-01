"""Column descriptions, missing data and display metrics shared by the GUI and its reports."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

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
    "Frequency_delta": ("Scarto delle frequenze (REF + ALT − 1)", "Frequency difference (REF + ALT − 1)"),
    "Used_at_median": ("Usato alla soglia mediana", "Used at the median threshold"),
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
READ_IDENTITY_REASONS = {
    "repeated_qname": ("Identificativo ripetuto alla stessa posizione", "Repeated read name at one position"),
    "missing_qname": ("Identificativo mancante", "Missing read name"),
}
READ_IDENTITY_ACTIONS = {
    "exclude_marker": ("Marcatore non valutabile", "Marker unavailable"),
    "exclude_group": ("Gruppo incompleto omesso", "Incomplete group omitted"),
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


def translation(pair, language="it"):
    return pair[1 if language == "en" else 0]


def column_description(key: str, *, language="it", samples: dict | None = None, headers=()) -> dict:
    """Describe a native column without changing its identifier or values."""
    label = FIELDS.get(key)
    if key == "read_identity":
        label = ("Identità delle letture", "Read identity")
    if "reason" in headers and "action" in headers and "position" in headers:
        label = {"sample": ("Campione", "Sample"), "position": ("Posizione interessata", "Affected position"),
                 "reason": ("Motivo", "Reason"), "action": ("Azione", "Action")}.get(key, label)
    if key == "Log10_CPI_native":
        # Audit value only. FIELDS also drives the list of reported estimates.
        label = ("log₁₀(CPI) nativo di R", "log₁₀(CPI) from R")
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
        role_label = translation({"mother": ("madre", "mother"), "father": ("padre", "father"),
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
    result = {"key": key, "label": translation(label, language), "unit": None, "scale": 1}
    if "Include_homozygous_child" in headers and key in {"Min_coverage", "Min_fetal_reads", "Min_fetal_percent"}:
        result["values"] = {"NA": translation(("Disattivato", "Off"), language)}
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
        result.update(unit="ln", description=translation((
            "Somma di logaritmi naturali, non una probabilità normalizzata.",
            "Sum of natural logarithms, not a normalized probability."), language))
    elif key in {"CPI_medianFF", "Log10_CPI_medianFF", "Log10_CPI", "Log10_CPI_HET_child", "Log10_CPI_HOM_child", "log_CPI", "Max_logCPI", "Min_logCPI", "Median_logCPI", "Mean_logCPI"}:
        result["unit"] = "log10"
        if key == "CPI_medianFF":
            result["description"] = translation((
                "Valore all’iterazione più vicina al numero mediano arrotondato di letture fetali nei siti materni informativi. Lo script lo riporta a tre decimali.",
                "Value at the iteration nearest the rounded median fetal read count across informative maternal sites. The script reports it to three decimal places."), language)
    elif key == "Through_min_child_reads":
        result["description"] = translation((
            "La tabella storica include entrambi gli estremi dell’intervallo di letture del figlio.",
            "The historical table includes both endpoints of the child read interval."), language)
    elif key == "seconds":
        result["unit"] = "s"
    elif key in {"resident_MB_start", "resident_MB_end"}:
        result.update(unit="MiB", description=translation((
            "Misura istantanea della memoria residente; non è il picco di memoria.",
            "Resident memory at this instant; this is not peak memory."), language))
    if key == "Fetal_sex":
        result["values"] = {k: translation(v, language) for k, v in {
            "F": ("Femminile", "Female"), "M": ("Maschile", "Male"),
            "Undetermined": ("Indeterminato", "Undetermined"),
            "Not classified": ("Non classificato dallo script R",
                               "Not classified by the R script"),
        }.items()}
    if key == "Classification_status":
        result["values"] = {"unqualified_marker_combination": translation((
            "Lo script R non classifica questa combinazione", "The R script does not classify this marker combination"
        ), language)}
    if "reason" in headers and "action" in headers and "position" in headers:
        if key == "sample" and samples:
            result["values"] = samples
        if key in {"reason", "action"}:
            values = READ_IDENTITY_REASONS if key == "reason" else READ_IDENTITY_ACTIONS
            result["values"] = {k: translation(v, language) for k, v in values.items()}
    if key in {"Status", "Reason"}:
        result["values"] = {k: translation(v, language) for k, v in SITE_REASONS.items()}
    if key == "Genotype_combination":
        result["values"] = {k: translation(v, language) for k, v in GENOTYPE_COMBINATIONS.items()}
    if key == "Paternity_status":
        result["values"] = {k: translation(v, language) for k, v in {
            "match": ("Compatibile", "Match"), "mismatch": ("Incompatibile", "Mismatch"),
            "no_obligatory_allele": ("Nessun allele paterno obbligato", "No obligatory paternal allele"),
        }.items()}
    if key == "Analysis":
        result["values"] = {
            "all_compatible_sites": translation(("Tutti i siti compatibili con la madre", "All sites compatible with the mother"), language),
            "heterozygous_child_sites": translation(("Siti con figlio eterozigote", "Heterozygous child sites"), language),
        }
    if "indels" in key:
        result["description"] = translation((
            "Osservazioni nella base centrale, prima del filtro sull’intera finestra.",
            "Central-base observations before filtering the whole window."), language)
    return result


def prenatal_support_fields(row):
    # Earlier summaries recorded candidate paternal sites; the revised model records contributing sites.
    return ("N_sites_mother", "paternal_used_at_median" if "Include_homozygous_child" in row else "N_sites_father")


def read_count(value):
    if value is None or value in MISSING:
        return None
    # Plain, short count fields are exact without constructing a Decimal.
    if isinstance(value, str) and len(value) <= 18 and value.isascii() and value.isdigit():
        return int(value)
    try:
        number = Decimal(value)
    except (TypeError, ValueError, InvalidOperation):
        return None
    # Native counts are integers. Keep their sum exact, including R's scientific
    # notation, and reject implausibly large exponents before allocating an int.
    if not number.is_finite() or number < 0 or number.adjusted() > 308 or number != number.to_integral_value():
        return None
    return int(number)


def marker_types(marker):
    return ("DNP", "SNP") if marker == "DNP+SNP" else (marker,)


def display_metric(key, value, language, *, headers=()):
    result = column_description(key, language=language, headers=headers)
    result["value"] = None if value is None or value in MISSING else value
    result["raw_value"] = value
    result["available"] = result["value"] is not None
    return result


def summary_metric(key, row, language):
    # The original cell remains available in the detail table even when
    # an imported or incomplete archive contains an inconsistent estimate.
    value = row.get(key)
    metric = display_metric(key, value, language, headers=row)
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
            valid = read_count(value) is not None
        elif key in {"mean_contamination", "sd_contamination"}:
            count = read_count(row.get("informative_sites"))
            minimum_sites = 2 if key == "sd_contamination" else 1
            valid = valid and 0 <= numeric <= 1 and count is not None and count >= minimum_sites
        elif key in {"CPI", "Log10_CPI", "CPI_medianFF", "Median_fetal_fraction_percent"}:
            support = {"CPI": ("N_sites",), "Log10_CPI": ("N_sites",),
                       "CPI_medianFF": prenatal_support_fields(row),
                       "Median_fetal_fraction_percent": ("N_sites_mother",)}[key]
            # Some older summaries omit the count columns. A present entry
            # must record positive support before we highlight its estimate.
            valid = valid and all(read_count(row[field]) for field in support if field in row)
            if key in {"CPI", "Median_fetal_fraction_percent"}:
                valid = valid and numeric >= 0
    except (ValueError, TypeError, InvalidOperation):
        valid = False
    if not valid:
        metric.update(value=None, available=False)
    return metric
