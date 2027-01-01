"""Prepare maternal cfDNA calling tables for the upstream three-region R interface."""

from __future__ import annotations

import csv
import math
from pathlib import Path
import shutil

from newpat_scientific.chromosomes import chromosome_region, primary_chromosome
from newpat_scientific.errors import ValidationError
from newpat_scientific.files import (
    detect_marker_type, input_read_identity, locus_key, nonnegative_integer, read_identity_events, require_file, table_rows,
    write_input_report,
)
from newpat_scientific.settings import normalize_settings

ROLES = ("autosomes", "x", "y")
NATIVE_FLAGS = {
    "max_other_fraction": "max_other_fraction", "maternal_hom_threshold": "maternal_hom_threshold",
    "include_zero_coverage_y": "include_zero_coverage_Y", "min_fetal_reads": "min_fetal_reads",
    "min_fetal_percent": "min_fetal_percent", "a_threshold": "A_threshold",
    "b_female_max": "B_female_max", "b_male_min": "B_male_min",
    "c_female_max": "C_female_max", "c_male_min": "C_male_min",
}
SUMMARY = "Fetal_sex_summary.txt"
SITE_TABLES = {"autosomes": "Autosomal_informative_sites.txt", "x": "X_informative_sites.txt", "y": "Y_sites.txt"}
COUNTS = ("N_REF", "N_ALT", "N_Other", "total_count")
QUALIFIED_MARKERS = {"autosomes": "DNP", "x": "DNP", "y": "SNP"}
CLASSIFICATION_THRESHOLDS = ("a_threshold", "b_female_max", "b_male_min", "c_female_max", "c_male_min")
NOT_CLASSIFIED = "Not classified"


def _marker_columns(marker):
    return ("chr", "pos", "REF", "ALT") if marker == "SNP" else ("chr", "pos1", "pos2", "REF", "ALT")


def input_roles(fields):
    return ("dnp", "y") if isinstance(fields, dict) and "dnp" in fields else ROLES


_ITALIAN_REGIONS = {"autosomes": "autosomi", "x": "cromosoma X", "y": "cromosoma Y",
                    "dnp": "autosomi e cromosoma X"}


def _table_label(role, language):
    return (f"cfDNA materno, {_ITALIAN_REGIONS[role]}" if language == "it" else
            f"Maternal cfDNA {role}")


def _region_markers(sources, declared=None, *, language="en"):
    observed = {}
    for role, path in sources.items():
        table = require_file(Path(path), _table_label(role, language), language=language)
        observed[role] = detect_marker_type(table, language=language)
    if "dnp" in observed:
        if observed != {"dnp": "DNP", "y": "SNP"}:
            raise ValidationError("La tabella combinata richiede DNP per autosomi e X e una tabella SNP per Y."
                                  if language == "it" else
                                  "The combined DNP input requires autosomal/X DNPs and Y SNPs.")
        observed = QUALIFIED_MARKERS.copy()
    if declared is not None and declared != observed:
        raise ValidationError("I tipi di marcatori regionali non corrispondono alle coordinate nelle tabelle del sesso fetale."
                              if language == "it" else
                              "Regional marker types differ from the coordinates in the Fetal Sex tables.")
    return observed


def _check_table(path: Path, role: str, marker_type: str, split_files=None, *, project_regions=False,
                 warnings=None, identities=None, language: str = "en") -> None:
    label = _table_label(role, language)
    path = require_file(path, label, language=language)
    markers = _marker_columns(marker_type)
    allele_length = 1 if marker_type == "SNP" else 2
    regions = {"autosomes", "x"} if role == "dnp" else {role}
    observed = set()
    seen = {}
    writers = {}
    empty_totals = 0
    first_empty_total = None
    for number, row in table_rows(path, set(markers) | set(COUNTS), label, language=language):
        chromosome, *positions = locus_key(row, path, number, marker_type, language=language)
        if project_regions:
            # Project the same key shown in manual review and write it into the staged copy.
            # Standalone inputs go directly to R and still require an unpadded chromosome.
            row["chr"] = chromosome
        region = chromosome_region(row["chr"])
        if region not in regions:
            if project_regions and role in {"dnp", "y"}:
                continue
            raise ValidationError(f"{path.name}: riga {number}, cromosoma non previsto per la tabella "
                                  f"«{_ITALIAN_REGIONS[role]}»." if language == "it" else
                                  f"{path.name}: chromosome on line {number} does not belong to {role}.")
        key = (primary_chromosome(chromosome), *positions)
        if key in seen:
            raise ValidationError(f"{path.name}: marcatore duplicato alle righe {seen[key]} e {number}."
                                  if language == "it" else
                                  f"{path.name}: duplicate marker on lines {seen[key]} and {number}.")
        seen[key] = number
        ref_allele, alt_allele = row["REF"].upper(), row["ALT"].upper()
        if (len(ref_allele) != allele_length or len(alt_allele) != allele_length
                or any(base not in "ACGT" for base in ref_allele + alt_allele)
                or ref_allele == alt_allele):
            if language == "it":
                size = "una base" if marker_type == "SNP" else "due basi"
                raise ValidationError(f"{path.name}: riga {number}, REF e ALT devono essere distinti. "
                                      f"Per i marcatori {marker_type} indicare {size} per allele (A/C/G/T).")
            expected = "single SNP bases" if marker_type == "SNP" else "two-base DNP alleles"
            raise ValidationError(f"{path.name}: REF and ALT must be distinct {expected} on line {number} (A/C/G/T).")
        observed.add(region)
        ref, alt, other = (nonnegative_integer(row[col], path, number, col, language=language)
                           for col in COUNTS[:3])
        events = read_identity_events(row, path, number, marker_type, language=language)
        if events and identities is not None:
            identities.setdefault(role, {})[(chromosome, *positions)] = events
        excluded = any(action == "exclude_marker" for _, _, action in events)
        portable_zero = "read_identity" in row and row.get("GT") == "NA"
        if (not excluded and marker_type == "DNP" and (project_regions or portable_zero)
                and row["total_count"] == "NA" and not (ref or alt or other)):
            # DNPcall outer-joins the panel with its counts of retained reads. An absent group has zero retained reads.
            row["total_count"] = "0"
            empty_totals += 1
            if first_empty_total is None:
                first_empty_total = number
        # Keep the caller's missing total on an excluded row. It must remain
        # distinguishable from a measured zero through any split or projection.
        if not (excluded and row["total_count"] == "NA") and nonnegative_integer(
                row["total_count"], path, number, "total_count", language=language) < ref + alt + other:
            raise ValidationError(f"{path.name}: riga {number}, total_count è inferiore a N_REF + N_ALT + N_Other."
                                  if language == "it" else
                                  f"{path.name}: total_count is too small on line {number}.")
        if split_files is not None:
            if region not in writers:
                writer = csv.DictWriter(split_files[region], fieldnames=list(row), delimiter="\t",
                                        lineterminator="\n")
                writer.writeheader()
                writers[region] = writer
            writers[region].writerow(row)
    if empty_totals and warnings is not None:
        warnings.append({"code": "fetal_sex.no_retained_reads", "row": first_empty_total, "path": str(path),
                         "count": empty_totals, "message": f"Staged {empty_totals} DNP loci with zero retained reads."})
    if not seen:
        raise ValidationError(f"{path.name}: nessun marcatore per {_ITALIAN_REGIONS[role]} nella tabella."
                              if language == "it" else
                              f"{path.name}: no {role} markers in the calling table.")
    if regions != observed:
        missing_roles = sorted(regions - observed)
        if language == "it":
            missing = ", ".join(_ITALIAN_REGIONS[r] for r in missing_roles)
            raise ValidationError(f"{path.name}: nella tabella DNP combinata mancano i marcatori per {missing}.")
        missing = ", ".join(missing_roles)
        raise ValidationError(f"{path.name}: combined DNP table is missing {missing} markers.")


def validate_inputs(autosomes=None, x=None, y=None, *, dnp=None, project_regions=False, region_markers=None,
                    identities=None, warnings=None, language: str = "en") -> dict[str, str]:
    """Return the regional marker types checked against the actual input tables."""
    tables = {key: path for key, path in (("autosomes", autosomes), ("x", x), ("y", y), ("dnp", dnp))
              if path is not None}
    if set(tables) != set(input_roles(tables)):
        raise ValidationError("Seleziona la tabella DNP combinata e quella di Y oppure tre tabelle per autosomi, X e Y."
                              if language == "it" else
                              "Provide either combined DNP and Y tables, or autosomes, X and Y tables.")
    markers = _region_markers(tables, region_markers, language=language)
    for role, path in tables.items():
        _check_table(path, role, "DNP" if role == "dnp" else markers[role],
                     project_regions=project_regions, warnings=warnings, identities=identities, language=language)
    return markers


def _split_dnp(source: Path, work: Path, *, identities=None, warnings=None) -> tuple[Path, Path]:
    # R derives Sample from the autosomal filename. Keep the source basename.
    directory = work / "regional-dnp"
    directory.mkdir()
    try:
        (directory / "autosomes").mkdir()
        autosomes = directory / "autosomes" / source.name
        x = directory / "X.tsv"
        with autosomes.open("x", encoding="utf-8", newline="") as auto_file, x.open(
                "x", encoding="utf-8", newline="") as x_file:
            _check_table(source, "dnp", "DNP", {"autosomes": auto_file, "x": x_file},
                         identities=identities, warnings=warnings)
    except BaseException:
        shutil.rmtree(directory)
        raise
    return autosomes, x


def stage_calling_tables(sources: dict[str, Path], directory: Path, *, sample: str | None = None, region_markers=None):
    """Stage the three maternal regions in original row order. Keep declared regional DNP roles strict."""
    markers = _region_markers(sources, region_markers)
    directory.mkdir()
    warnings = []
    try:
        (directory / "autosomes").mkdir()
        original_autosomes = sources["dnp"] if "dnp" in sources else sources["autosomes"]
        autosomal_name = f"full_output_{sample}.txt" if sample is not None else original_autosomes.name
        tables = {"autosomes": directory / "autosomes" / autosomal_name,
                  "x": directory / "X.tsv", "y": directory / "Y.tsv"}
        with tables["autosomes"].open("x", encoding="utf-8", newline="") as autosomes, tables["x"].open(
                "x", encoding="utf-8", newline="") as x:
            if "dnp" in sources:
                _check_table(sources["dnp"], "dnp", "DNP", {"autosomes": autosomes, "x": x},
                             project_regions=True, warnings=warnings)
            else:
                _check_table(sources["autosomes"], "autosomes", markers["autosomes"], {"autosomes": autosomes},
                             project_regions=True, warnings=warnings)
                _check_table(sources["x"], "x", markers["x"], {"x": x}, project_regions=True, warnings=warnings)
        with tables["y"].open("x", encoding="utf-8", newline="") as y:
            _check_table(sources["y"], "y", markers["y"], {"y": y}, project_regions=True, warnings=warnings)
    except BaseException:
        shutil.rmtree(directory)
        raise
    normalizations = [(sources[role] if role in sources else sources["dnp"], output)
                      for role, output in tables.items()]
    return tables, warnings, normalizations


def prepare_fetal_sex(request: dict, *, caller_warnings=(), caller_normalizations=()) -> list[str]:
    from newpat_scientific.presentation import validate_request_presentation

    roles = input_roles(request)
    fields = {"schema_version", "workflow", *roles, "work_dir", "out_dir"}
    if (not isinstance(request, dict) or not fields.issubset(request)
            or set(request) - fields - {"scientific_settings", "presentation", "region_markers"}
            or type(request["schema_version"]) is not int or request["schema_version"] != 1
            or request["workflow"] != "fetal-sex"):
        raise ValidationError("Invalid fetal-sex v1 request.")
    validate_request_presentation(request)
    paths = {}
    for key in (*roles, "work_dir", "out_dir"):
        raw = request[key]
        if not isinstance(raw, str) or not Path(raw).is_absolute() or '\x00' in raw:
            raise ValidationError(f"{key}: expected an absolute path.")
        paths[key] = Path(raw)
    work, out = paths["work_dir"], paths["out_dir"]
    sources = {role: paths[role] for role in roles}
    if (work.is_symlink() or out.is_symlink() or work.resolve().is_relative_to(out.resolve())
            or out.resolve().is_relative_to(work.resolve())
            or any(s.resolve().is_relative_to(d.resolve()) for s in sources.values() for d in (work, out))):
        raise ValidationError("Fetal-sex inputs and working/output directories must be separate.")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValidationError("Fetal-sex output directory must be new or empty.")
    values = normalize_settings("fetal-sex", request.get("scientific_settings"))
    normalized = list(caller_normalizations)
    identities = {}
    warnings = []
    if "dnp" in sources:
        _region_markers(sources, request.get("region_markers"))
        _check_table(sources["y"], "y", "SNP", identities=identities)
        work.mkdir(parents=True, exist_ok=True)
        autosomes, x = _split_dnp(sources["dnp"], work, identities=identities, warnings=warnings)
        normalized = [(sources["dnp"], autosomes), (sources["dnp"], x)]
    else:
        validate_inputs(**sources, region_markers=request.get("region_markers"), identities=identities, warnings=warnings)
        work.mkdir(parents=True, exist_ok=True)
        # A standalone annotated DNP can also contain ordinary uncovered
        # loci. Only create a working copy when a missing total needs fixing.
        zero_totals = {w["path"] for w in warnings if w["code"] == "fetal_sex.no_retained_reads"}
        for role, source in sources.items():
            if str(source) not in zero_totals:
                continue
            prepared = work / role / source.name
            prepared.parent.mkdir()
            with prepared.open("x", encoding="utf-8", newline="") as handle:
                _check_table(source, role, "DNP", {role: handle})
            normalized.append((source, prepared))
            sources[role] = prepared
        autosomes, x = sources["autosomes"], sources["x"]
    out.mkdir(parents=True, exist_ok=True)
    write_input_report(work, "fetal-sex", [*caller_warnings, *warnings], normalized=normalized, identities=identities)
    # The R script requires a new destination even when the client has already created out.
    argv = ["--autosomes", str(autosomes), "--X", str(x), "--Y", str(sources["y"]),
            "--out", str(out / ".native-fetal-sex")]
    for key, flag in NATIVE_FLAGS.items():
        value = values[key]
        if value is not None:
            argv.extend(["--" + flag, str(value).upper() if isinstance(value, bool) else str(value)])
    return argv


def _y_site_counts(records, path: Path, include_zero: bool) -> tuple[int, int, int]:
    """Count Y sites in one pass, checking the recorded flags against the selected policy."""
    total = covered = included = 0
    for number, row in records:
        has_reads = nonnegative_integer(row["Y_reads"], path, number, "Y_reads", language="en") > 0
        used = include_zero or has_reads
        if row["Covered"] != str(has_reads).upper() or row["Included"] != str(used).upper():
            raise ValidationError(f"{path.name}: row {number}, inconsistent Covered or Included flag.")
        total += 1
        covered += has_reads
        included += used
    return total, covered, included


def _excluded_loci(events):
    return {(primary_chromosome(chrom), first, last)
            for _, chrom, first, last, _, _, action in events if action == "exclude_marker"}


def _checked_sites(records, path, marker, excluded):
    for number, row in records:
        chrom, *positions = locus_key(row, path, number, marker, language="en")
        if (primary_chromosome(chrom), positions[0], positions[-1]) in excluded:
            raise ValidationError(f"{path.name}: row {number} retains an excluded marker.")
        yield number, row


def validate_tables(request: dict, directory: Path, *, events=None) -> None:
    values = normalize_settings("fetal-sex", request.get("scientific_settings"))
    path = directory / SUMMARY
    settings_columns = {key: flag[:1].upper() + flag[1:] for key, flag in NATIVE_FLAGS.items()}
    columns = {"Sample", "Fetal_sex", "N_A_original", "N_A_sites", "N_X_original", "N_X_sites",
               "N_Y_sites", "N_Y_covered_sites", "N_Y_sites_used", "Fetal_reads_A", "Fetal_reads_X",
               "Reads_Y", "MFF_A", "MFF_X", "MFF_Y", "Ratio_A", "Ratio_B", "Ratio_C",
               *settings_columns.values()}
    rows = list(table_rows(path, columns, "Fetal-sex summary"))
    if len(rows) != 1:
        raise ValidationError("Expected one fetal-sex summary row per maternal cfDNA sample.")
    number, row = rows[0]
    sample = Path(request["dnp"] if "dnp" in request else request["autosomes"]).stem.removeprefix("full_output_")
    markers = _region_markers({role: request[role] for role in input_roles(request)}, request.get("region_markers"))
    qualified = markers == QUALIFIED_MARKERS
    if not qualified:
        if (row.get("Classification_status") != "unqualified_marker_combination"
                or any(row.get("Marker_" + role) != marker for role, marker in markers.items())):
            raise ValidationError("Fetal-sex summary does not identify the unqualified marker combination.")
    allowed = {"F", "M", "Undetermined"} if qualified else {NOT_CLASSIFIED}
    if row["Sample"] != sample or row["Fetal_sex"] not in allowed:
        raise ValidationError("Fetal-sex sample identity or classification is invalid.")
    for key, col in settings_columns.items():
        expected = values[key]
        raw = row[col]
        if expected is None or (not qualified and key in CLASSIFICATION_THRESHOLDS):
            valid = raw == "NA"
        elif isinstance(expected, bool):
            valid = raw == str(expected).upper()
        else:
            try:
                valid = math.isclose(float(raw), expected, rel_tol=1e-12)
            except ValueError:
                valid = False
        if not valid:
            raise ValidationError(f"Fetal-sex summary differs from the requested {col}.")
    excluded = _excluded_loci(input_read_identity(request) if events is None else events)
    affected = {chromosome_region(chrom) for chrom, _, _ in excluded}
    unavailable = set()
    for role, denominator, missing in (
        ("autosomes", "N_A_original", ("Fetal_reads_A", "MFF_A", "Ratio_A", "Ratio_B")),
        ("x", "N_X_original", ("Fetal_reads_X", "MFF_X", "Ratio_A", "Ratio_C")),
        ("y", "N_Y_sites_used", ("Reads_Y", "MFF_Y", "Ratio_B", "Ratio_C")),
    ):
        if role in affected and not nonnegative_integer(row[denominator], path, number, denominator):
            unavailable.update(missing)
    if any(row[field] != "NA" for field in unavailable):
        raise ValidationError("A fetal-sex estimate was reported without eligible markers after read exclusions.")
    for col in ("MFF_A", "MFF_X", "MFF_Y", "Ratio_A", "Ratio_B", "Ratio_C"):
        if row[col] == "NA":
            if (col == "MFF_Y" and col not in unavailable) or row["Fetal_sex"] in {"F", "M"}:
                raise ValidationError(f"Unexpected missing value in fetal-sex summary: {col}.")
            continue
        try:
            value = float(row[col])
        except ValueError as exc:
            raise ValidationError(f"Invalid fetal-sex estimate: {col}.") from exc
        if not value >= 0 or not math.isfinite(value) and not (col.startswith("Ratio_") and row[col] == "Inf"):
            raise ValidationError(f"Invalid fetal-sex estimate: {col}.")
    for role, count_col in zip(ROLES, ("N_A_sites", "N_X_sites", "N_Y_sites"), strict=True):
        count = nonnegative_integer(row[count_col], path, number, count_col)
        extra = {"Y_reads", "Covered", "Included"} if role == "y" else {
            "ratio_Ref_mother", "ratio_Other", "fetal_reads", "fetal_percent"}
        audit = directory / SITE_TABLES[role]
        records = table_rows(audit, set(_marker_columns(markers[role])) | set(COUNTS) | extra, role)
        if role in affected:
            records = _checked_sites(records, audit, markers[role], excluded)
        if role == "y":
            actual, covered, included = _y_site_counts(records, audit, values["include_zero_coverage_y"])
            for field, measured in (("N_Y_covered_sites", covered), ("N_Y_sites_used", included)):
                if nonnegative_integer(row[field], path, number, field, language="en") != measured:
                    raise ValidationError(f"Fetal-sex summary {field} differs from the Y site table.")
        else:
            actual = sum(1 for _ in records)
        if count != actual:
            raise ValidationError(f"Fetal-sex summary differs from the {role} site table.")


def publish_outputs(request: dict) -> None:
    """Expose the four native output files after a successful process and contract check."""
    out = Path(request["out_dir"])
    native = out / ".native-fetal-sex"
    names = (SUMMARY, *SITE_TABLES.values())
    if (native.is_symlink() or not native.is_dir()
            or {p.name for p in native.iterdir()} != set(names)
            or any((native / n).is_symlink() or not (native / n).is_file() for n in names)):
        raise ValidationError("Incomplete fetal-sex output directory.")
    for name in names:
        if (out / name).exists() or (out / name).is_symlink():
            raise ValidationError(f"Fetal-sex destination already exists: {name}")
    with (Path(request["work_dir"]) / "effective-scientific-settings.json").open("rb") as src:
        with (out / "scientific-settings.json").open("xb") as dst:
            shutil.copyfileobj(src, dst)
    for name in names:
        (native / name).rename(out / name)
    native.rmdir()
