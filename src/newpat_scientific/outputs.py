"""Scientific output contracts shared by individual requests and workflow plans."""

from __future__ import annotations

from array import array
from collections import Counter
import csv
import hashlib
import io
from itertools import zip_longest
import json
import math
from pathlib import Path
import sys

from newpat_scientific.chromosomes import chromosome_region, prefix_alias
from newpat_scientific.cpi_frequencies import frequency_index
from newpat_scientific.cpin_precision import PostnatalProduct, publish_cpin_precision
from newpat_scientific.dnp_frequency_usage import DnpFrequencyUsage
from newpat_scientific.errors import PlanExecutionError, ValidationError
from newpat_scientific.files import (
    DNP_OUTPUT_COLUMNS, locus_key, nonnegative_integer, require_columns,
    input_read_identity, read_identity_events, require_dnp_input, table_rows, tabular_header,
)
from newpat_scientific.panels import read_dnp_list, read_snp_list, reference_lengths
from newpat_scientific.settings import GENOTYPE_COMBINATIONS, normalize_settings, validate_settings_document


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


_CHILD_COUNTS = {f"{field}_{group}_child" for group in ("HET", "HOM") for field in ("N_sites", "Matching", "Mismatching")}
_CHILD_LOGS = {"Log10_CPI_HET_child", "Log10_CPI_HOM_child"}
_CPI_ITERATIONS = {"Iteration", "InfSites_mother", "InfSites_father", "Mismatch", "NotMismatch",
                   "CPI", "log_CPI", *_CHILD_COUNTS, *_CHILD_LOGS}
_CPI_COLUMNS = {
    "Include_homozygous_child", "Min_coverage", "Max_other_fraction", *_CHILD_COUNTS, *_CHILD_LOGS,
    "Pair", "N_sites_mother", "N_sites_father", "Median_fetal_fraction_raw",
    "Median_fetal_fraction_percent", "Max_logCPI", "Min_logCPI",
    "Median_logCPI", "Mean_logCPI", "CPI_medianFF", "Error_constant", "Min_fetal_reads", "Min_fetal_percent", "Marker_type",
}
_SNP_COLUMNS = {
    "chr", "pos", "REF", "ALT", "N_REF", "N_ALT", "N_Other", "total_count", "ratio",
    "GL0", "GL1", "GL2", "GT", "reads_discarded_for_indels",
    "ratio_reads_discarded_for_indels", "combined_bases", "combined_counts",
}
_DNP_LOCI = {"chr", "pos1", "pos2", "REF", "ALT"}


def _artifact(path: Path, root: Path, output_dir: Path) -> dict:
    resolved_output = output_dir.resolve()
    if (path.is_symlink() or not path.is_file() or not resolved_output.is_relative_to(root.resolve())
            or not path.resolve().is_relative_to(resolved_output)):
        raise PlanExecutionError("execution.output", f"Expected output is missing or outside its directory: {path.name}")
    return {"path": path.relative_to(root).as_posix(), "sha256": _sha256(path)}


def _output_columns(path: Path, columns: set[str]) -> None:
    try:
        require_columns(path, columns, "Invalid scientific result")
    except ValidationError as exc:
        raise PlanExecutionError("execution.output", str(exc)) from exc


def _cpi_bindings(step: dict) -> tuple[list[dict], list[dict]]:
    """Assign controlled aliases by typed identity, never by biological guesswork."""
    aliases = {}
    inputs, pairs = [], []
    for pair in step["inputs"]["pairs"]:
        names = {}
        for role, prefix in (("mother", "Mother"), ("father", "Father")):
            reference = pair[role]
            key = (reference.get("step"), reference["sample"])
            if key not in aliases:
                native = f"s{len(aliases) + 1:04d}"
                aliases[key] = native
                inputs.append({"source": reference.copy(), "name": f"{prefix}{native}.txt"})
            names[role] = aliases[key]
        pairs.append({
            "pair": pair["id"], "mother": pair["mother"].copy(), "father": pair["father"].copy(),
            "native_pair": f"Mother{names['mother']}-Father{names['father']}_{step.get('parameters', {}).get('marker_type', 'DNP')}s",
            "native_selection": f"{names['mother']}:{names['father']}",
        })
    return inputs, pairs



def _cpin_bindings(step: dict) -> tuple[list[dict], list[dict]]:
    aliases, inputs, trios = {}, [], []
    marker = step.get("parameters", {}).get("marker_type", "DNP")
    for trio in step["inputs"]["trios"]:
        names = {}
        for role in ("mother", "father", "child"):
            ref = trio[role]
            key = (ref.get("step"), ref["sample"])
            if key not in aliases:
                native = f"s{len(aliases) + 1:04d}"
                aliases[key] = native
                inputs.append({"source": ref.copy(), "name": f"{role.title()}{native}.txt"})
            names[role] = aliases[key]
        trios.append({"trio": trio["id"], **{role: trio[role].copy() for role in names},
                      "native_trio": f"Mother{names['mother']}-Father{names['father']}-Child{names['child']}_{marker}s",
                      "native_selection": ":".join(names.values())})
    return inputs, trios


def _expected_settings(request: dict) -> dict:
    values = normalize_settings(request["workflow"], request.get("scientific_settings"))
    if request["workflow"] == "cpi" and request.get("err_const") is not None:
        values[f"err_const_{request.get('marker_type', 'DNP').lower()}"] = request["err_const"]
    return values


def _check_cpi_summary_settings(row: dict, request: dict, settings: dict, path: Path, number: int):
    marker = request.get("marker_type", "DNP")
    if row["Marker_type"] != marker:
        raise PlanExecutionError("execution.output", "CPI summary marker differs from the request.")
    if request["workflow"] == "cpin":
        numeric = {"Min_coverage": settings["min_coverage"],
                   "Mismatch_probability": settings[f"mismatch_probability_{marker.lower()}"]}
        for pair in GENOTYPE_COMBINATIONS:
            if row[f"Include_{pair}"] != str(settings[f"include_{pair}"]).upper():
                raise PlanExecutionError("execution.output", "Postnatal site selection differs from the request.")
    else:
        if row["Include_homozygous_child"] != str(settings["include_homozygous_child"]).upper():
            raise PlanExecutionError("execution.output", "Prenatal HOM site selection differs from the request.")
        numeric = {"Min_coverage": settings["min_coverage"], "Max_other_fraction": settings["other_fraction_max"],
                   "Min_fetal_reads": settings["min_fetal_reads"], "Min_fetal_percent": settings["min_fetal_percent"],
                   "Error_constant": settings[f"err_const_{marker.lower()}"]}
    for column, expected in numeric.items():
        raw = row[column]
        if expected is None:
            agrees = raw == "NA"
        else:
            try:
                agrees = math.isclose(float(raw), expected, rel_tol=1e-12)
            except ValueError:
                agrees = False
        if not agrees:
            raise PlanExecutionError("execution.output", f"{path.name}: row {number}, {column} differs from the request.")


def _cpi_scales_agree(raw: float, log_value: float) -> bool:
    """Check R's exported 10^log_value without recomputing a potentially overflowing power."""
    if not math.isfinite(log_value) or math.isnan(raw) or raw < 0:
        return False
    # Both columns can be rounded to 15 significant digits by write.table.
    # This allowance is for serialization only, never for a decision threshold.
    margin = max(2e-14, 5e-14 * abs(log_value))
    if raw == 0:
        return log_value <= math.log10(math.ulp(0.0)) - math.log10(2) + margin
    if raw == math.inf:
        return log_value >= math.log10(sys.float_info.max) - margin
    difference = log_value - math.log10(raw)
    if raw < sys.float_info.min:
        # A subnormal product can round half a step either side of raw.
        half_step = (math.ulp(raw) / raw) / 2
        return math.log10(1 - half_step) - margin <= difference <= math.log10(1 + half_step) + margin
    return abs(difference) <= margin


def _excluded_inputs(events, workflow):
    """Match the native aliases actually selected by R, including custom role prefixes."""
    excluded = {}
    for source, chrom, first, last, _, _, action in events:
        if action == "exclude_marker":
            if workflow in {"cpi", "cpin"}:
                chrom = prefix_alias(chrom)
            key = (chrom, first) if first == last else (chrom, first, last)
            excluded.setdefault(source, set()).add(key)
    return excluded


def _family_exclusions(excluded, binding, request):
    if not excluded:
        return ()
    roles = ("mother", "father", "child") if "trio" in binding else ("mother", "father")
    selection = binding.get("native_selection") or binding.get("trio") or binding["pair"]
    result = set()
    for role, name in zip(roles, selection.split(":"), strict=True):
        prefix = request.get(role + "_prefix", role.title())
        result.update(excluded.get(prefix + name + ".txt", ()))
    return result


def _cpi_site_rows(path: Path, summary: dict, columns: set[str], context: str, excluded):
    """Check all coordinates, including excluded rows in the postnatal audit."""
    marker = summary["Marker_type"]
    coordinates = {"chr", "pos"} if marker == "SNP" else {"chr", "pos1", "pos2"}
    seen = set()
    for line, row in table_rows(path, columns | coordinates, context):
        chromosome, *positions = locus_key(row, path, line, marker)
        if chromosome_region(chromosome) == "autosomes":
            chromosome = prefix_alias(chromosome)
        elif row.get("Status", "eligible") == "eligible":
            raise PlanExecutionError("execution.output", f"{path.name}: non-autosomal CPI site at row {line}.")
        key = (chromosome, *positions)
        if key in excluded:
            raise PlanExecutionError("execution.output", f"{path.name}: ambiguous marker in CPI at row {line}.")
        if key in seen:
            raise PlanExecutionError("execution.output", f"{path.name}: duplicate locus at row {line}.")
        seen.add(key)
        yield line, row, key


def _frequency_audit(usage: DnpFrequencyUsage, root: Path, output_dir: Path, stem: str,
                     support: dict | None = None) -> dict:
    path = output_dir / f"{stem}_DNP_frequency_usage.tsv"
    counts = usage.publish(path, support)
    if counts is None:
        return {}
    return {"dnp_frequency_usage": {**_artifact(path, root, output_dir), **counts}}


def _verify_postnatal_sites(path: Path, summary: dict, counts: dict, usage: DnpFrequencyUsage,
                             product: PostnatalProduct, excluded) -> None:
    """Reconcile the one trio estimate against its selected, eligible site rows."""
    columns = {"Status", "Genotype_combination", "Paternity_status", "Paternity_Index", "Mismatch",
               "Required_paternal_allele", "Paternal_transmission", "Ref_f.pop", "Alt_f.pop"}
    observed = dict.fromkeys(counts, 0)

    def site_logs():
        for line, site, key in _cpi_site_rows(path, summary, columns, "Postnatal CPI sites", excluded):
            if site["Status"] == "mother_child_incompatible":
                observed["Maternal_incompatible_sites"] += 1
            if site["Status"] != "eligible":
                if site["Paternity_Index"] != "NA" or site["Paternity_status"] != "NA":
                    raise PlanExecutionError("execution.output", f"{path.name}: excluded site with PI at row {line}.")
                continue
            usage.add(site, path, line, key)
            group, status = site["Genotype_combination"], site["Paternity_status"]
            if group not in GENOTYPE_COMBINATIONS or summary[f"Include_{group}"] != "TRUE":
                raise PlanExecutionError("execution.output", f"{path.name}: unexpected genotype group at row {line}.")
            if group == "het_het":
                valid = status == "no_obligatory_allele" and site["Mismatch"] == "NA"
            else:
                valid = (status, site["Mismatch"]) in {("match", "FALSE"), ("mismatch", "TRUE")}
            if not valid:
                raise PlanExecutionError("execution.output", f"{path.name}: inconsistent paternal status at row {line}.")
            product.add(site, path, line, key)
            observed["N_sites"] += 1
            observed["N_" + group] += 1
            observed[{"match": "Matching_sites", "mismatch": "Mismatching_sites",
                      "no_obligatory_allele": "No_obligatory_allele_sites"}[status]] += 1
            try:
                pi = float(site["Paternity_Index"])
            except ValueError as exc:
                raise PlanExecutionError("execution.output", f"{path.name}: invalid PI at row {line}.") from exc
            if not pi > 0:
                raise PlanExecutionError("execution.output", f"{path.name}: non-positive or missing PI at row {line}.")
            if math.isfinite(pi):
                yield math.log10(pi)
                continue
            # The native log sum preserves the finite estimate when the per-site
            # ratio itself overflows. Reconstruct that term from its operands.
            try:
                if group == "het_het":
                    weight = 1.0
                    frequency = float(site["Ref_f.pop"]) + float(site["Alt_f.pop"])
                else:
                    allele = {"REF": "Ref_f.pop", "ALT": "Alt_f.pop"}[site["Required_paternal_allele"]]
                    frequency = float(site[allele])
                    weight = float(summary["Mismatch_probability"] if status == "mismatch" else site["Paternal_transmission"])
                if not 0 < frequency <= 2 or not 0 < weight <= 1:
                    raise ValueError
                log_pi = math.log10(weight) - math.log10(frequency)
                # The denominator in the table is itself rounded for export.
                if log_pi < math.log10(sys.float_info.max) - 1e-12:
                    raise ValueError
                yield log_pi
            except (KeyError, ValueError) as exc:
                raise PlanExecutionError("execution.output", f"{path.name}: inconsistent overflowing PI at row {line}.") from exc

    log_cpi = math.fsum(site_logs())
    if counts != observed:
        raise PlanExecutionError("execution.output", f"{path.name}: site counts differ from the trio summary.")
    if not counts["N_sites"]:
        if (summary["CPI"], summary["Log10_CPI"]) != ("NA", "NA"):
            raise PlanExecutionError("execution.output", "Postnatal CPI without contributing sites.")
        return
    # The native text tables round individual floating-point values for export.
    tolerance = 2e-14 * counts["N_sites"]
    try:
        published = float(summary["Log10_CPI"])
        raw = float(summary["CPI"])
    except ValueError as exc:
        raise PlanExecutionError("execution.output", "Invalid postnatal trio CPI.") from exc
    if not math.isclose(published, log_cpi, abs_tol=tolerance, rel_tol=5e-14):
        raise PlanExecutionError("execution.output", "Postnatal log10(CPI) disagrees with the eligible site indices.")
    if not _cpi_scales_agree(raw, published):
        raise PlanExecutionError("execution.output", "Postnatal CPI and log10(CPI) disagree.")


def _collect_cpin_outputs(step: dict, request: dict, root: Path, output_dir: Path, excluded) -> dict:
    summary = output_dir / "Summary_Postnatal_CPI.txt"
    summary_artifact = _artifact(summary, root, output_dir)
    count_columns = {"N_sites", "Matching_sites", "Mismatching_sites", "No_obligatory_allele_sites",
                     "Maternal_incompatible_sites", *("N_" + pair for pair in GENOTYPE_COMBINATIONS)}
    columns = count_columns | {"Trio", "Marker_type", "Log10_CPI", "CPI", "Mismatch_probability", "Min_coverage",
                               *("Include_" + pair for pair in GENOTYPE_COMBINATIONS)}
    bindings = step.get("native_bindings")
    if bindings is None:
        _, bindings = _cpin_bindings(step)
    expected = {binding["native_trio"] for binding in bindings}
    rows = {}
    warnings = []
    settings = _expected_settings(request)
    for number, row in table_rows(summary, columns, "Postnatal CPI summary"):
        name = row["Trio"]
        if name not in expected or name in rows:
            raise PlanExecutionError("execution.output", "Unexpected or duplicate postnatal CPI trio row.")
        _check_cpi_summary_settings(row, request, settings, summary, number)
        counts = {key: nonnegative_integer(row[key], summary, number, key) for key in count_columns}
        rows[name] = row, counts
        warnings.extend(_numeric_warnings(row, {"Log10_CPI", "CPI"}, summary, number,
                                         allow_missing=counts["N_sites"] == 0))
    if rows.keys() != expected:
        raise PlanExecutionError("execution.output", "Postnatal CPI results do not match the requested trios.")
    marker = request.get("marker_type", "DNP")
    frequencies = frequency_index(request) if request.get("popfreq") else None
    trios = []
    updates = {}
    for binding in bindings:
        name = binding["native_trio"]
        path = output_dir / f"{name}_sites.txt"
        artifact = _artifact(path, root, output_dir)
        usage = DnpFrequencyUsage(frequencies if marker == "DNP" else None)
        product = PostnatalProduct(marker, settings, frequencies)
        row, counts = rows[name]
        _verify_postnatal_sites(path, row, counts, usage, product, _family_exclusions(excluded, binding, request))
        if correction := product.refinement(row, counts["N_sites"]):
            updates[name] = correction
        trios.append({**binding, "sites": artifact, **_frequency_audit(usage, root, output_dir, name)})
    artifacts = {"summary": summary_artifact, "cpin-trios": trios, "quality_warnings": warnings}
    if updates:
        publish_cpin_precision(request, summary, rows, updates)
        artifacts["summary"] = _artifact(summary, root, output_dir)
    numeric_limits = output_dir / "CPI_frequency_numeric_limits.tsv"
    if numeric_limits.is_file():
        artifacts["frequency_numeric_limits"] = _artifact(numeric_limits, root, output_dir)
    return artifacts


def _pdf_artifact(path: Path, root: Path, output_dir: Path) -> dict:
    artifact = _artifact(path, root, output_dir)
    with path.open("rb") as handle:
        if handle.read(5) != b"%PDF-" or path.stat().st_size <= 5:
            raise PlanExecutionError("execution.output", f"Invalid scientific PDF: {path.name}")
    return artifact


def _collect_snp_auxiliary(output_dir: Path, root: Path, genotypes: dict) -> dict:
    """Require the complete SNPcall 2.0 result, including native summaries."""
    summary = output_dir / "summary"
    table = summary / "SNPcall_AllGenotypes.txt"
    genotype_artifact = _artifact(table, root, output_dir)
    actual = {}
    for number, row in table_rows(table, {"chr", "pos", "REF", "ALT", "GT_sample_0001"}, "SNP genotypes"):
        key = (row["chr"], nonnegative_integer(row["pos"], table, number, "pos", positive=True))
        if key in actual:
            raise PlanExecutionError("execution.output", "SNP genotype summary contains duplicate loci.")
        actual[key] = (row["REF"], row["ALT"], row["GT_sample_0001"])
    if actual != genotypes:
        raise PlanExecutionError("execution.output", "SNP genotype summary differs from its sample result.")
    resource_path = summary / "resources.tsv"
    resource_artifact = _artifact(resource_path, root, output_dir)
    resources = list(table_rows(resource_path, {"sample", "seconds", "resident_MB_start", "resident_MB_end"},
                                "SNP resources"))
    if len(resources) != 1 or resources[0][1]["sample"] != "sample_0001":
        raise PlanExecutionError("execution.output", "SNP resource summary must contain the native sample exactly once.")
    _, resource = resources[0]
    for column in ("seconds", "resident_MB_start", "resident_MB_end"):
        raw = resource[column]
        if raw == "NA" and column != "seconds":
            continue
        try:
            value = float(raw)
        except ValueError as exc:
            raise PlanExecutionError("execution.output", f"Invalid SNP resource value: {column}") from exc
        if not math.isfinite(value) or value < 0:
            raise PlanExecutionError("execution.output", f"Invalid SNP resource value: {column}")
    plots = [_pdf_artifact(output_dir / "plots" / "sample_0001" / f"sample_0001_{name}.pdf", root, output_dir)
             for name in ("N_genotypes", "Ref_read_count", "Alt_read_count", "Other_read_count")]
    plots.append(_pdf_artifact(summary / "Unassigned_genotypes.pdf", root, output_dir))
    return {"genotypes": genotype_artifact, "resources": resource_artifact, "plots": plots}


def _dnp_genotypes(output_dir: Path, root: Path, sample_names: list[str], loci: dict) -> tuple[dict, dict]:
    path = output_dir / "summary" / "output_AllGenotypes.txt"
    artifact = _artifact(path, root, output_dir)
    genotype_columns = [f"GT_{sample}" for sample in sample_names]
    columns = _DNP_LOCI | set(genotype_columns)
    if set(tabular_header(path)) != columns:
        raise PlanExecutionError("execution.output", "DNP genotype summary columns differ from the selected samples.")
    genotypes = {}
    for line, row in table_rows(path, columns, "DNP genotype summary"):
        key = locus_key(row, path, line, "DNP")
        if key in genotypes:
            raise PlanExecutionError("execution.output", "DNP genotype summary contains duplicate loci.")
        if loci.get(key) != (row["REF"], row["ALT"]):
            raise PlanExecutionError("execution.output", "DNP genotype summary loci or alleles differ from the panel.")
        genotypes[key] = tuple(row[column] for column in genotype_columns)
    if genotypes.keys() != loci.keys():
        raise PlanExecutionError("execution.output", "DNP genotype summary loci differ from the panel.")
    return artifact, genotypes


def _summary_agrees(reported: str, estimate: float | None) -> bool:
    if estimate is None:
        return reported == "NA"
    try:
        return math.isclose(float(reported), estimate, abs_tol=0.000500000001, rel_tol=5e-15)
    except ValueError:
        return False


def _prenatal_hom_sites(path: Path, summary: dict, usage: DnpFrequencyUsage, excluded) -> tuple[int, int, float]:
    """Check the fixed HOM contribution independently of the number of HET iterations."""
    columns = {"Paternal_allele", "Father_genotype", "Mismatch", "Paternity_Index"}
    sites = mismatches = 0

    def site_logs():
        nonlocal sites, mismatches
        for line, row, key in _cpi_site_rows(path, summary, columns, "Prenatal HOM sites", excluded):
            usage.add(row, path, line, key)
            try:
                pi = float(row["Paternity_Index"])
            except ValueError as exc:
                raise PlanExecutionError("execution.output", f"{path.name}: invalid PI at row {line}.") from exc
            mismatch = row["Father_genotype"] not in {"HET", row["Paternal_allele"]}
            if (math.isnan(pi) or pi <= 0 or row["Paternal_allele"] not in {"REF", "ALT"}
                    or row["Father_genotype"] not in {"REF", "HET", "ALT"}
                    or row["Mismatch"] != str(mismatch).upper()):
                raise PlanExecutionError("execution.output", f"{path.name}: invalid HOM site at row {line}.")
            sites += 1
            mismatches += int(mismatch)
            if math.isfinite(pi):
                yield math.log10(pi)
                continue
            try:
                frequency = float(row["Allele_frequency"])
                weight = float(summary["Error_constant"]) if mismatch else (0.5 if row["Father_genotype"] == "HET" else 1)
                if not 0 < frequency <= 1 or not 0 < weight <= 1:
                    raise ValueError
                log_pi = math.log10(weight) - math.log10(frequency)
                if log_pi < math.log10(sys.float_info.max) - 1e-12:
                    raise ValueError
                yield log_pi
            except (KeyError, ValueError) as exc:
                raise PlanExecutionError("execution.output", f"{path.name}: inconsistent overflowing HOM PI at row {line}.") from exc

    log_hom = math.fsum(site_logs())
    for key, value in (("N_sites_HOM_child", sites), ("Mismatching_HOM_child", mismatches),
                       ("Matching_HOM_child", sites - mismatches)):
        if nonnegative_integer(summary[key], path, 1, key) != value:
            raise PlanExecutionError("execution.output", f"{path.name}: HOM audit differs from the summary: {key}.")
    if ((sites and summary["Include_homozygous_child"] != "TRUE")
            or not _summary_agrees(summary["Log10_CPI_HOM_child"], log_hom)):
        raise PlanExecutionError("execution.output", f"{path.name}: unexpected HOM contribution.")
    return sites, mismatches, log_hom


def _prenatal_curve_support(curve: Path, iterations: Path, hom_path: Path, het_path: Path,
                            summary: dict, cutoff: str, usage: DnpFrequencyUsage, excluded) -> dict:
    """Reconcile the exported HET and HOM contributions with their dense curve and site table."""
    hom, hom_mismatch, hom_log = _prenatal_hom_sites(hom_path, summary, usage, excluded)
    reads = summary["Min_fetal_reads"]
    minimum = 1 if reads == "NA" else int(float(reads))
    # HET rows represent the sites at the first threshold. A site with k
    # fetal reads contributes through iteration k, including k itself.
    het_reads = Counter()
    for line, site, key in _cpi_site_rows(het_path, summary, {"fetal_reads"}, "Prenatal HET sites", excluded):
        count = nonnegative_integer(site["fetal_reads"], het_path, line, "fetal_reads", positive=True)
        if count < minimum:
            raise PlanExecutionError("execution.output", f"{het_path.name}: HET site below threshold at row {line}.")
        het_reads[count] += 1
        usage.add(site, het_path, line, key, count)
    active_het = het_reads.total()
    maternal = nonnegative_integer(summary["N_sites_mother"], curve, 1, "N_sites_mother")
    candidates = nonnegative_integer(summary["N_sites_father"], curve, 1, "N_sites_father")
    if candidates > maternal:
        raise PlanExecutionError("execution.output", f"{curve.name}: paternal candidates exceed maternal sites.")
    support = {"minimum_fetal_reads": None if reads == "NA" else minimum, "paternal_candidates": candidates,
               "paternal_used": 0, "missing_frequency": 0, "unassigned_father": 0,
               "median_fetal_reads": None, "paternal_used_at_median": 0}
    previous = previous_log = None
    maternal_hom = 0
    lower = upper = None
    rows = table_rows(curve, _CPI_ITERATIONS | {"Cutoff", "HET_with_frequency"}, "Prenatal CPI curve")
    exported = table_rows(iterations, _CPI_ITERATIONS, "Prenatal CPI iterations", delimiter=",")
    for offset, (internal, external) in enumerate(zip_longest(rows, exported)):
        if internal is None or external is None:
            raise PlanExecutionError("execution.output", f"{iterations.name}: number of iterations differs from the curve.")
        number, row = internal
        if any(external[1][key] != row[key] for key in _CPI_ITERATIONS):
            raise PlanExecutionError("execution.output", f"{iterations.name}: iteration differs from curve at row {number}.")
        counts = {key: nonnegative_integer(row[key], curve, number, key) for key in
                  (*_CHILD_COUNTS, "InfSites_mother", "InfSites_father", "Mismatch", "NotMismatch", "Iteration", "HET_with_frequency")}
        threshold, mother, father = (counts[key] for key in ("Iteration", "InfSites_mother", "InfSites_father"))
        het, matching, mismatch = (counts[key] for key in ("N_sites_HET_child", "Matching_HET_child", "Mismatching_HET_child"))
        if het != active_het:
            raise PlanExecutionError("execution.output", f"{het_path.name}: HET sites differ from curve at row {number}.")
        active_het -= het_reads[threshold]
        with_frequency = counts["HET_with_frequency"]
        limit = nonnegative_integer(row.get("HET_numeric_limit", "0"), curve, number, "HET_numeric_limit")
        if previous is None:
            # The native curve counts both maternal classes, but its threshold median uses HET only.
            maternal_hom = mother - maternal
            support.update(paternal_used=father, missing_frequency=candidates - with_frequency,
                           unassigned_father=with_frequency - het - limit)
            if limit:
                support["numeric_limit"] = limit
        remaining = mother - maternal_hom
        monotone = (mother, father, matching, mismatch, with_frequency, limit)
        if (threshold != minimum + offset or row["Cutoff"] != cutoff or remaining <= 0
                or hom > maternal_hom or (maternal_hom and summary["Include_homozygous_child"] != "TRUE")
                or not het + limit <= with_frequency <= min(remaining, candidates) or het != mismatch + matching
                or father != het + hom or counts["N_sites_HOM_child"] != hom or counts["Mismatching_HOM_child"] != hom_mismatch
                or counts["Matching_HOM_child"] != hom - hom_mismatch or counts["Mismatch"] != mismatch + hom_mismatch
                or counts["NotMismatch"] != father - counts["Mismatch"]
                or (previous is not None and any(now > old for now, old in zip(monotone, previous)))):
            raise PlanExecutionError("execution.output", f"{curve.name}: inconsistent counts, cutoff or threshold at row {number}.")
        try:
            het_log, recorded_hom = float(row["Log10_CPI_HET_child"]), float(row["Log10_CPI_HOM_child"])
            log_value = float(row["log_CPI"]) if father else None
            raw = float(row["CPI"]) if father else None
        except ValueError as exc:
            raise PlanExecutionError("execution.output", f"{curve.name}: invalid CPI at row {number}.") from exc
        if (not math.isfinite(het_log) or not math.isclose(recorded_hom, hom_log, abs_tol=1e-10, rel_tol=1e-12)
                or (not het and het_log != 0)
                or (father and (not _cpi_scales_agree(raw, log_value)
                                or not math.isclose(log_value, het_log + recorded_hom, abs_tol=1e-10, rel_tol=1e-12)))
                or (not father and (row["CPI"], row["log_CPI"]) != ("NA", "NA"))):
            raise PlanExecutionError("execution.output", f"{curve.name}: invalid CPI components at row {number}.")
        if previous is not None and father == previous[1] and log_value != previous_log:
            raise PlanExecutionError("execution.output", f"{curve.name}: log CPI changed with the same contributing sites at row {number}.")
        entry = (threshold, father, log_value, het, matching, mismatch, het_log)
        if 2 * remaining > maternal:
            lower = entry
        if 2 * remaining >= maternal:
            upper = entry
        previous, previous_log = monotone, log_value
    if active_het:
        raise PlanExecutionError("execution.output", f"{het_path.name}: HET reads exceed the exported curve.")
    if maternal and lower is None:
        raise PlanExecutionError("execution.output", f"{curve.name}: missing curve for informative maternal sites.")
    median_log = het_log = None
    het = matching = mismatch = 0
    if lower is not None:
        middle = round((lower[0] + upper[0]) / 2)
        _, used, median_log, het, matching, mismatch, het_log = lower if middle == lower[0] else upper
        support.update(median_fetal_reads=middle, paternal_used_at_median=used)
    for key, value in (("N_sites_HET_child", het), ("Matching_HET_child", matching), ("Mismatching_HET_child", mismatch)):
        if nonnegative_integer(summary[key], curve, 1, key) != value:
            raise PlanExecutionError("execution.output", f"{curve.name}: HET count differs from summary: {key}.")
    if "Log10_CPI_medianFF" in summary:
        exact = summary["Log10_CPI_medianFF"]
        try:
            agrees = exact == "NA" if median_log is None else math.isclose(
                float(exact), median_log, rel_tol=5e-15, abs_tol=0)
        except (ValueError, TypeError):
            agrees = False
        if not agrees:
            raise PlanExecutionError("execution.output", f"{curve.name}: full-precision median log CPI differs from the curve.")
    if (not _summary_agrees(summary["CPI_medianFF"], median_log)
            or not _summary_agrees(summary["Log10_CPI_HET_child"], het_log)):
        raise PlanExecutionError("execution.output", f"{curve.name}: median-threshold log CPI differs from the summary.")
    return support


def _collect_cpi_outputs(step: dict, request: dict, root: Path, output_dir: Path, excluded) -> dict:
    summary = output_dir / "Summary_FetalFraction_CPI.csv"
    artifact = _artifact(summary, root, output_dir)
    mode = request["cutoff_mode"]
    with summary.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        columns = reader.fieldnames or []
        required = _CPI_COLUMNS | ({"Cutoff"} if mode != "all" else set())
        if (not required.issubset(columns) or len(columns) != len(set(columns))
                or (mode == "all" and "Cutoff" in columns)):
            raise PlanExecutionError("execution.output", "CPI summary columns do not match the requested cutoff mode.")
        rows = list(reader)
    if "native_bindings" in step:
        bindings = step["native_bindings"]
    else:
        _, bindings = _cpi_bindings(step)
    cutoffs = ([None] if mode == "all" else [str(Path(request["work_dir"]) / f"{request.get('marker_type', 'DNP')}panel.txt")]
               if mode == "panel" else [panel["label"] for panel in request["cutoffs"]])
    expected = {(pair["native_pair"], cutoff) for pair in bindings for cutoff in cutoffs}
    found = {}
    warnings = []
    settings = _expected_settings(request)
    for number, row in enumerate(rows, 1):
        if None in row or any(value is None for value in row.values()):
            raise PlanExecutionError("execution.output", "Malformed CPI summary row.")
        _check_cpi_summary_settings(row, request, settings, summary, number + 1)
        key = (row["Pair"], row.get("Cutoff"))
        if key in found:
            raise PlanExecutionError("execution.output", "CPI summary contains duplicate pair/cutoff rows.")
        found[key] = number
    if set(found) != expected:
        raise PlanExecutionError("execution.output", "CPI summary does not match the declared pairs and cutoffs.")
    plots = output_dir / "plots"
    expected_plots = {"All_CPIplots.pdf", *(f"{pair['native_pair']}_CPIplot.pdf" for pair in bindings)}
    if {path.name for path in plots.glob("*.pdf")} != expected_plots:
        raise PlanExecutionError("execution.output", "CPI plots do not match the declared pair identities.")
    curves = output_dir / "curves"
    expected_curves = set()
    expected_audits = set()
    frequencies = (frequency_index(request)
                   if request.get("popfreq") and request.get("marker_type", "DNP") == "DNP" else None)
    pairs = []
    for pair in bindings:
        family_exclusions = _family_exclusions(excluded, pair, request)
        curves_for_pair = []
        for index, cutoff in enumerate(cutoffs, 1):
            curve = curves / f"{pair['native_pair']}_panel_{index}.tsv"
            expected_curves.add(curve.name)
            curve_artifact = _artifact(curve, root, output_dir)
            number = found[(pair["native_pair"], cutoff)]
            row = rows[number - 1]
            stem = pair["native_pair"] + (f"_panel_{index}" if len(cutoffs) > 1 else "")
            iterations = output_dir / f"{stem}_CPI_iterations.csv"
            hom_sites = output_dir / f"{stem}_HOM_child_sites.txt"
            audits = {"iterations": _artifact(iterations, root, output_dir), "hom_sites": _artifact(hom_sites, root, output_dir)}
            expected_audits.update((iterations.name, hom_sites.name))
            het_sites = output_dir / f"{stem}_HET_child_sites.txt"
            audits["het_sites"] = _artifact(het_sites, root, output_dir)
            expected_audits.add(het_sites.name)
            numeric_sites = output_dir / f"{stem}_numeric_exclusions.tsv"
            if numeric_sites.is_file():
                audits["numeric_exclusions"] = _artifact(numeric_sites, root, output_dir)
            usage = DnpFrequencyUsage(frequencies)
            support = _prenatal_curve_support(curve, iterations, hom_sites, het_sites, row,
                                               cutoff if cutoff is not None else "ALL", usage, family_exclusions)
            audits.update(_frequency_audit(usage, root, output_dir, stem, support))
            curves_for_pair.append({"cutoff": cutoff, "prenatal_support": support, **curve_artifact, **audits})
            context = {"Pair": pair["native_pair"], "Cutoff": cutoff or "ALL"}
            for field, reason in (("missing_frequency", "no population frequency"),
                                  ("unassigned_father", "unassigned paternal genotype"),
                                  ("numeric_limit", "required allele frequency below the numeric range")):
                if support.get(field):
                    warnings.append({"code": f"output.cpi_{field}", "file": curve.name, "row": 2,
                                     "column": "InfSites_father", "value": str(support[field]), "context": context,
                                     "message": f"{support[field]} paternal candidate site(s) excluded at the minimum fetal read threshold: {reason}."})
            fetal = {"Median_fetal_fraction_raw", "Median_fetal_fraction_percent"}
            log_stats = {"Max_logCPI", "Min_logCPI", "Median_logCPI", "Mean_logCPI"}
            for fields, used in ((fetal, support["median_fetal_reads"] is not None), (log_stats, support["paternal_used"]),
                                 ({"CPI_medianFF"}, support["paternal_used_at_median"])):
                warnings.extend(_numeric_warnings(row, fields, summary, number + 1, allow_missing=not used))
        pairs.append({
            "pair": pair["pair"], "mother": pair["mother"], "father": pair["father"],
            "native_pair": pair["native_pair"],
            "summary_rows": [{"row": found[(pair["native_pair"], cutoff)], "cutoff": cutoff} for cutoff in cutoffs],
            "plot": _pdf_artifact(plots / f"{pair['native_pair']}_CPIplot.pdf", root, output_dir),
            "curves": curves_for_pair,
        })
    audits_found = {path.name for suffix in ("*_CPI_iterations.csv", "*_HOM_child_sites.txt", "*_HET_child_sites.txt") for path in output_dir.glob(suffix)}
    if audits_found != expected_audits:
        raise PlanExecutionError("execution.output", "CPI audit tables do not match the declared pairs and cutoffs.")
    if {path.name for path in curves.glob("*.tsv")} != expected_curves:
        raise PlanExecutionError("execution.output", "CPI curves do not match the declared pairs and cutoffs.")
    artifacts = {"summary": artifact, "cpi-pairs": pairs, "quality_warnings": warnings,
                 "combined-plot": _pdf_artifact(plots / "All_CPIplots.pdf", root, output_dir)}
    for key, name in (("frequency_numeric_limits", "CPI_frequency_numeric_limits.tsv"),
                      ("excluded_chromosome_x", "CPI_excluded_X.tsv"),
                      ("excluded_non_autosomal", "CPI_excluded_non_autosomal.tsv")):
        excluded = output_dir / name
        if excluded.is_file():
            artifacts[key] = _artifact(excluded, root, output_dir)
    return artifacts


def _numeric_warnings(row: dict, columns: set[str], path: Path, number: int, *, allow_missing: bool) -> list[dict]:
    warnings = []
    context = {key: row[key] for key in ("chr", "pos", "pos1", "pos2", "Pair", "Trio", "Analysis", "Cutoff", "individuo") if key in row}
    for column in sorted(columns):
        raw = row[column].strip()
        if raw == "NA" and allow_missing:
            continue
        if raw == "NA":
            warnings.append({"code": "output.missing_estimate", "file": path.name, "row": number,
                             "column": column, "value": raw, "context": context,
                             "message": "Missing scientific estimate despite informative input; inspect the R result and model conditions."})
            continue
        try:
            number_value = float(raw)
        except ValueError as exc:
            raise PlanExecutionError("execution.output", f"{path.name}: row {number}, {column} is not numeric.") from exc
        if not math.isfinite(number_value):
            warnings.append({"code": "output.nonfinite", "file": path.name, "row": number,
                             "column": column, "value": raw, "context": context,
                             "message": "Non-finite scientific result; interpretation requires domain review. The R value is unchanged."})
    return warnings


def _read_identity(output: Path, root: Path, marker: str, samples: dict, loci: dict,
                   decisions: dict | None = None) -> tuple[dict, list, set]:
    """Bind the caller's decisions to native samples and exact panel windows."""
    path = output / "read_identity.tsv"
    # A missing optional TSV alone cannot distinguish a clean result from a
    # caller predating the check. Publish the validated event count in both cases.
    checked = {"read-identity-check": {"schema_version": 1, "events": 0}}
    if not path.exists() and not path.is_symlink():
        return checked, [], set()
    artifact = _artifact(path, root, output)
    columns = {"sample", "chr", "pos1", "pos2", "position", "reason", "action"}
    seen, unavailable, partial, missing = set(), set(), set(), set()
    if set(tabular_header(path)) != columns:
        raise PlanExecutionError("execution.output", "Unexpected read identity columns.")
    for number, row in table_rows(path, columns, "Read identity"):
        first, last, position = (nonnegative_integer(row[k], path, number, k)
                                 for k in ("pos1", "pos2", "position"))
        native, reason, action = row["sample"], row["reason"], row["action"]
        locus = (row["chr"], first, last) if marker == "DNP" else (row["chr"], first)
        key = native, locus
        event = key, position, reason, action
        if (native not in samples or locus not in loci or last != first + (marker == "DNP")
                or not first - 1 <= position <= last + 1 or event in seen
                or reason not in {"missing_qname", "repeated_qname"}
                or action not in {"exclude_marker", "exclude_group"}
                or (reason == "missing_qname" and action != "exclude_marker")):
            raise PlanExecutionError("execution.output", f"Invalid read identity decision at row {number}.")
        seen.add(event)
        if decisions is not None:
            decisions.setdefault(key, set()).add((position, reason, action))
        if reason == "missing_qname":
            missing.add(key)
        (unavailable if action == "exclude_marker" else partial).add(key)
    if not seen:
        raise PlanExecutionError("execution.output", "Empty read identity report.")
    warnings = _identity_warnings(marker, samples, unavailable, partial, missing)
    checked["read-identity-check"]["events"] = len(seen)
    return {**checked, "read-identity": artifact}, warnings, unavailable


def _identity_warnings(marker, samples, unavailable, partial, missing):
    warnings = []
    excluded = Counter(sample for sample, _ in unavailable)
    incomplete = Counter(sample for sample, _ in partial - unavailable)
    anonymous = Counter(sample for sample, _ in missing)
    for name, identifier in samples.items():
        if excluded[name] or incomplete[name]:
            warnings.append({"code": "output.read_identity", "sample": identifier, "marker": marker,
                             "excluded_markers": excluded[name], "partial_markers": incomplete[name],
                             "missing_names": anonymous[name],
                             "message": f"{marker} · {identifier} · {excluded[name]} marker(s) unavailable "
                                        f"due to ambiguous read identity, including {anonymous[name]} with missing "
                                        f"names. Incomplete groups omitted at {incomplete[name]} other marker(s)."})
    return warnings


def _match_identity(row, path, number, marker, key, decisions, unavailable):
    """Tie portable evidence to the independently written and hashed caller report."""
    if key in unavailable and (
            row["GT"] != "NA" or any(row[k] != "0" for k in ("N_REF", "N_ALT", "N_Other"))):
        raise PlanExecutionError("execution.output", "An ambiguous marker retained a genotype or counts.")
    expected = decisions.pop(key, None)
    if expected or "read_identity" in row:
        if set(read_identity_events(row, path, number, marker)) != (expected or set()):
            raise PlanExecutionError("execution.output", "Count table differs from the read identity report.")


def _identity_sources(step, request):
    """Use plan sample identities, never a basename guess when a binding exists."""
    workflow = step["workflow"]
    if workflow == "fetal-sex":
        from newpat_scientific.fetal_sex import input_roles
        inputs = step.get("inputs", {})
        result = {}
        for role in input_roles(request):
            # A combined DNP source can be projected into two regional tables.
            source = inputs.get(role, inputs.get("dnp") if role in {"autosomes", "x"} else None)
            if isinstance(source, dict):
                source = source["sample"]
            result[role] = source or Path(request[role]).stem
        return result
    if workflow == "contamination":
        return {item["name"]: ref["sample"] for item, ref in
                zip(request["samples"], step["inputs"]["samples"], strict=True)}
    if "native_bindings" in step:
        return {item["name"]: Path(item["name"]).stem for item in request["samples"]}
    selection, _ = (_cpi_bindings if workflow == "cpi" else _cpin_bindings)(step)
    return {item["name"]: item["source"]["sample"] for item in selection}


def _downstream_identity(step, request, root, output, result, reviewed_identity, events):
    path = output / "read_identity.tsv"
    if not events and not reviewed_identity:
        if path.exists() or path.is_symlink():
            raise PlanExecutionError("execution.output", "Unexpected read identity report.")
        return
    sources = _identity_sources(step, request)
    records = set(reviewed_identity)
    for source, chrom, first, last, position, reason, action in events:
        if source not in sources:
            raise PlanExecutionError("execution.output", "Unknown input in read identity report.")
        records.add((sources[source], chrom, first, last, position, reason, action))
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
    writer.writerow(("sample", "chr", "pos1", "pos2", "position", "reason", "action"))
    writer.writerows(sorted(records))
    expected = stream.getvalue().encode("utf-8")
    if path.exists() or path.is_symlink():
        _artifact(path, root, output)
        if path.read_bytes() != expected:
            raise PlanExecutionError("execution.output", "Read identity report differs from the validated inputs.")
    else:
        with path.open("xb") as handle:
            handle.write(expected)
    result["read-identity"] = _artifact(path, root, output)
    for marker in ("DNP", "SNP"):
        unavailable, partial, missing = set(), set(), set()
        for sample, chrom, first, last, _, reason, action in records:
            if (first == last) != (marker == "SNP"):
                continue
            key = sample, (chrom, first, last)
            if reason == "missing_qname":
                missing.add(key)
            (unavailable if action == "exclude_marker" else partial).add(key)
        result["quality_warnings"].extend(_identity_warnings(
            marker, {s: s for s in sources.values()}, unavailable, partial, missing))


def _collect_outputs_unchecked(step: dict, request: dict, root: Path, output_dir: Path, events) -> dict:
    if step["workflow"] == "fetal-sex":
        from newpat_scientific.fetal_sex import SUMMARY, SITE_TABLES, validate_tables
        validate_tables(request, output_dir, events=events)
        return {"summary": _artifact(output_dir / SUMMARY, root, output_dir),
                "fetal-sex-sites": {role: _artifact(output_dir / name, root, output_dir)
                                    for role, name in SITE_TABLES.items()}, "quality_warnings": []}
    excluded = _excluded_inputs(events, step["workflow"])
    if step["workflow"] == "cpin":
        return _collect_cpin_outputs(step, request, root, output_dir, excluded)
    if step["workflow"] == "cpi":
        return _collect_cpi_outputs(step, request, root, output_dir, excluded)
    if step["workflow"] == "snp-call":
        path = output_dir / "SNPcall_output.txt"
        artifact = _artifact(path, root, output_dir)
        contigs = None
        if request.get("reference"):
            contigs = reference_lengths(Path(str(request["reference"]) + ".fai"))
        elif (normalized := Path(request["work_dir"]) / "SNPpanel.tsv").is_file():
            # A pileup has no sequence dictionary. The preparer recorded its exact
            # spelling in the normalized panel; alleles and sites come from the original.
            contigs = {row.chromosome for row in read_snp_list(normalized)}
        expected = {(record.chromosome, record.position): record for record in
                    read_snp_list(Path(request["panel"]), contigs=contigs)}
        decisions = {}
        identity, warnings, unavailable = _read_identity(
            output_dir, root, "SNP", {"sample_0001": step["inputs"]["sample"]}, expected, decisions)
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t", strict=True)
            columns = reader.fieldnames or []
            if not _SNP_COLUMNS.issubset(columns) or len(columns) != len(set(columns)):
                raise PlanExecutionError("execution.output", "SNPcall result columns are missing or duplicated.")
            found = set()
            genotypes = {}
            for number, row in enumerate(reader, 2):
                if None in row or any(value is None for value in row.values()):
                    raise PlanExecutionError("execution.output", "Malformed SNPcall result row.")
                try:
                    key = row["chr"], int(row["pos"])
                except ValueError as exc:
                    raise PlanExecutionError("execution.output", "Invalid SNPcall result coordinate.") from exc
                if key in found:
                    raise PlanExecutionError("execution.output", "SNPcall result contains duplicate loci.")
                found.add(key)
                _match_identity(row, path, number, "SNP", ("sample_0001", key), decisions, unavailable)
                genotypes[key] = (row["REF"], row["ALT"], row["GT"])
                panel_record = expected.get(key)
                if panel_record is None or (row["REF"], row["ALT"]) != (
                        panel_record.reference, panel_record.alternative):
                    raise PlanExecutionError("execution.output", "SNPcall result alleles or loci differ from the selected panel.")
                counts = [nonnegative_integer(row[column], path, number, column)
                          for column in ("N_REF", "N_ALT", "N_Other")]
                if nonnegative_integer(row["total_count"], path, number, "total_count") != sum(counts):
                    raise PlanExecutionError("execution.output", "SNPcall total_count does not equal the read-count sum.")
                warnings.extend(_numeric_warnings(row, {"ratio"}, path, number, allow_missing=sum(counts[:2]) == 0))
                for column in ("GL0", "GL1", "GL2"):
                    if row[column] == "NA":
                        warnings.extend(_numeric_warnings(row, {column}, path, number,
                                                          allow_missing=sum(counts[:2]) == 0))
                        continue
                    try:
                        likelihood = float(row[column])
                    except ValueError as exc:
                        raise PlanExecutionError("execution.output", f"Invalid SNPcall {column}.") from exc
                    # Q=0 legitimately produces log(0) = -Inf in this model.
                    if math.isnan(likelihood) or likelihood == math.inf:
                        raise PlanExecutionError("execution.output", f"Invalid SNPcall {column}: NaN or +Inf.")
                if row["GT"] not in {"NA", "0/0", "0/1", "1/1"}:
                    raise PlanExecutionError("execution.output", "SNPcall genotype must be 0/0, 0/1, 1/1 or NA.")
                if ((not sum(counts[:2]) or counts[2] / sum(counts) >= request.get("scientific_settings", {}).get("other_fraction_max", 0.1)) and row["GT"] != "NA"):
                    raise PlanExecutionError("execution.output", "SNPcall genotype violates the unassigned-genotype rule.")
                if row["reads_discarded_for_indels"] != "NA":
                    nonnegative_integer(row["reads_discarded_for_indels"], path, number,
                                        "reads_discarded_for_indels")
                warnings.extend(_numeric_warnings(row, {"ratio_reads_discarded_for_indels"},
                                                  path, number, allow_missing=True))
        # R outer-joins the selected panel, retaining zero-coverage loci. A
        # header-only file is therefore incomplete for every valid panel.
        if found != set(expected):
            raise PlanExecutionError("execution.output", "SNPcall result loci do not match the selected panel.")
        preparation = []
        if request["mode"] == "bam":
            work = Path(request["work_dir"])
            preparation = [{"kind": kind, **_artifact(work / name, root, work)}
                           for kind, name in (("regions-bed", "snp_regions.bed"), ("pileup", "pileup.txt"))]
        return {**identity, "snp-tables": [{"sample": step["inputs"]["sample"], **artifact}],
                "snp-summary": _collect_snp_auxiliary(output_dir, root, genotypes),
                "preparation": preparation, "quality_warnings": warnings}
    if step["workflow"] == "dnp-call":
        directory = output_dir / "individual_outputs"
        sample_names = [item["sample_id"] for item in request["samples"]]
        expected = {f"full_output_{name}.txt" for name in sample_names}
        actual = {path.name for path in directory.glob("full_output_*.txt")}
        if expected != actual:
            raise PlanExecutionError("execution.output", f"{step['id']}: DNP tables do not match the declared sample identities.")
        tables = []
        contigs = reference_lengths(Path(str(request["reference"]) + ".fai")) if request.get("reference") else None
        expected_loci = {(row.chromosome, row.pos1, row.pos2): (row.reference, row.alternative)
                         for row in read_dnp_list(Path(request["panel"]), contigs=contigs)}
        decisions = {}
        identity, all_warnings, unavailable = _read_identity(
            output_dir, root, "DNP", dict(zip(sample_names, step["inputs"]["samples"], strict=True)),
            expected_loci, decisions)
        summary, genotypes = _dnp_genotypes(output_dir, root, sample_names, expected_loci)
        columns = DNP_OUTPUT_COLUMNS | {"GT"}
        for index, (identifier, name) in enumerate(zip(step["inputs"]["samples"], sample_names, strict=True)):
            path = directory / f"full_output_{name}.txt"
            artifact = _artifact(path, root, output_dir)
            warnings = require_dnp_input(path)
            seen = set()
            for line, row in table_rows(path, columns, "DNPcall output"):
                key = locus_key(row, path, line, "DNP")
                if expected_loci.get(key) != (row["REF"], row["ALT"]):
                    raise PlanExecutionError("execution.output", "DNPcall result loci or alleles do not match the selected panel.")
                _match_identity(row, path, line, "DNP", (name, key), decisions, unavailable)
                if row["GT"] != genotypes[key][index]:
                    raise PlanExecutionError("execution.output", f"DNP genotype summary differs from sample {name}.")
                seen.add(key)
            if seen != expected_loci.keys():
                raise PlanExecutionError("execution.output", "DNPcall result loci or alleles do not match the selected panel.")
            all_warnings.extend({**warning, "code": warning["code"].replace("input.", "output.", 1)}
                                for warning in warnings)
            tables.append({"sample": identifier, "native_name": name, **artifact})
        native_plots = sorted((output_dir / "plots").glob("*/*.pdf")) + sorted((output_dir / "summary").glob("*.pdf"))
        return {**identity, "dnp-tables": tables, "dnp-summary": {"genotypes": summary},
                "plots": [_pdf_artifact(path, root, output_dir) for path in native_plots],
                "quality_warnings": all_warnings}

    return _collect_contamination_outputs(step, request, root, output_dir, excluded)


def _contamination_value(path, row, column, number):
    try:
        fraction = float(row[column])
        if math.isfinite(fraction) and 0 <= fraction <= 1:
            return fraction
    except ValueError:
        pass
    raise PlanExecutionError("execution.output", f"{path.name}: row {number}, {column} must be a finite fraction in [0, 1].")


def _check_contamination_summary(summary, number, row, values, path):
    count = nonnegative_integer(row["informative_sites"], summary, number, "informative_sites")
    if len(values) != count:
        raise PlanExecutionError("execution.output", f"{path.name}: informative site count differs from its summary.")
    mean = math.fsum(values) / count if count else None
    sd = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / (count - 1)) if count > 1 else None
    # Native write.table serializes individual fractions and statistics separately.
    for column, expected in (("mean_contamination", mean), ("sd_contamination", sd)):
        if expected is None:
            matches = row[column].strip() == "NA"
        else:
            actual = _contamination_value(summary, row, column, number)
            matches = math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-15)
        if not matches:
            raise PlanExecutionError("execution.output", f"{path.name}: {column} differs from the informative sites.")


def _collect_contamination_outputs(step, request, root, output_dir, excluded):
    summary = output_dir / "contamination_summary.txt"
    artifact = _artifact(summary, root, output_dir)
    _output_columns(summary, {"individuo", "informative_sites", "mean_contamination", "sd_contamination"})
    rows = {}
    for number, row in table_rows(summary, {
        "individuo", "informative_sites", "mean_contamination", "sd_contamination",
    }, "Contamination summary"):
        name = row["individuo"]
        if name in rows:
            raise PlanExecutionError("execution.output", "Duplicate sample in Contamination summary.")
        rows[name] = (number, row)
    expected_names = [Path(sample["name"]).stem for sample in request["samples"]]
    if sorted(rows) != sorted(expected_names):
        raise PlanExecutionError("execution.output", "Contamination summary does not match the selected sample identities.")
    tables = []
    for reference, name, sample in zip(step["inputs"]["samples"], expected_names, request["samples"], strict=True):
        unavailable = excluded.get(sample["name"], ())
        path = output_dir / f"contamination_{name}.txt"
        table_artifact = _artifact(path, root, output_dir)
        coordinate_columns = ({"chr", "pos"} if request.get("marker_type", "DNP") == "SNP" else {"chr", "pos1", "pos2"})
        _output_columns(path, coordinate_columns | {"contamination"})
        found = set()
        values = array("d")
        for number, row in table_rows(path, coordinate_columns | {"contamination"}, "Contamination output"):
            key = locus_key(row, path, number)
            if key in unavailable:
                raise PlanExecutionError("execution.output", f"{path.name}: ambiguous marker in contamination at row {number}.")
            if key in found:
                raise PlanExecutionError("execution.output", f"{path.name}: duplicate locus at row {number}.")
            found.add(key)
            values.append(_contamination_value(path, row, "contamination", number))
        summary_number, summary_row = rows[name]
        _check_contamination_summary(summary, summary_number, summary_row, values, path)
        tables.append({"sample": reference["sample"], "source": reference.copy(),
                       "native_name": name, **table_artifact})
    return {"summary": artifact, "contamination-tables": tables, "quality_warnings": []}


def _collect_outputs(step: dict, request: dict, root: Path, output_dir: Path, *, reviewed_identity=()) -> dict:
    try:
        caller = step["workflow"] in {"dnp-call", "snp-call"}
        events = () if caller else input_read_identity(request)
        result = _collect_outputs_unchecked(step, request, root, output_dir, events)
        settings = output_dir / "scientific-settings.json"
        artifact = _artifact(settings, root, output_dir)
        document = json.loads(settings.read_text(encoding="utf-8"))
        actual = validate_settings_document(document, step["workflow"])
        if actual != _expected_settings(request):
            raise PlanExecutionError("execution.output", "Scientific settings sidecar differs from the requested parameters.")
        result["scientific-settings"] = artifact
        if not caller:
            _downstream_identity(step, request, root, output_dir, result, reviewed_identity, events)
        return result
    except PlanExecutionError:
        raise
    except (ValidationError, UnicodeError, csv.Error, json.JSONDecodeError) as exc:
        raise PlanExecutionError("execution.output", str(exc)) from exc


def validate_standalone_outputs(request: dict) -> dict:
    """Apply plan output contracts to native aliases of a single request."""
    workflow = request["workflow"]
    step = {"id": "analysis", "workflow": workflow}
    if workflow == "dnp-call":
        step["inputs"] = {"samples": [sample["sample_id"] for sample in request["samples"]]}
    elif workflow == "snp-call":
        step["inputs"] = {"sample": "sample_0001"}
    elif workflow == "contamination":
        step["inputs"] = {"samples": [{"sample": Path(sample["name"]).stem}
                                      for sample in request["samples"]]}
    elif workflow == "cpin":
        bindings = []
        marker = request.get("marker_type", "DNP")
        for trio in request["trios"].split(","):
            mother, father, child = [value.strip() for value in trio.split(":")]
            bindings.append({"trio": f"{mother}:{father}:{child}", "mother": {"sample": mother},
                             "father": {"sample": father}, "child": {"sample": child},
                             "native_trio": f"Mother{mother}-Father{father}-Child{child}_{marker}s"})
        step["native_bindings"] = bindings
    elif workflow == "cpi":
        bindings = []
        for pair in request["pairs"].split(","):
            mother, father = [value.strip() for value in pair.split(":")]
            bindings.append({"pair": f"{mother}:{father}", "mother": {"sample": mother},
                             "father": {"sample": father},
                             "native_pair": f"Mother{mother}-Father{father}_{request.get('marker_type', 'DNP')}s"})
        step["native_bindings"] = bindings
    output = Path(request["out_dir"])
    root = output.parent
    return _collect_outputs(step, request, root, output)

