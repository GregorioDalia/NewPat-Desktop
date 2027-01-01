"""Validate and stage marker-aware prenatal CPI inputs inside the runtime."""

from __future__ import annotations

from pathlib import Path
import re
import unicodedata

from newpat_scientific.chromosomes import chromosome_region
from newpat_scientific.cpi_staging import CpiStaging
from newpat_scientific.errors import ValidationError
from newpat_scientific.presentation import validate_request_presentation
from newpat_scientific.files import (
    FileIdentities, locus_key, nonnegative_integer, table_rows,
    inspect_count_input, read_identity_events, require_file, FrequencyAlleles, detect_marker_type,
    write_input_report,
)
from newpat_scientific.panels import read_position_panel, write_position_panel
from newpat_scientific.settings import normalize_settings


REQUEST_FIELDS = {
    "schema_version", "workflow", "samples", "pairs", "mother_prefix", "father_prefix",
    "popfreq", "cutoff_mode", "cutoffs", "work_dir", "out_dir",
}


def validate_cutoff_label(label: str, *, language: str = "it") -> None:
    # R parses comma/equal separators, then writes the curve as unquoted TSV.
    # A literal double quote can be decoded as a field delimiter on readback.
    if not label or any(char in ',="' or unicodedata.category(char) == "Cc" for char in label):
        raise ValidationError(
            "Enter a CPI panel name without commas, equal signs, double quotes or control characters."
            if language == "en" else
            "Etichetta cutoff non valida. Evitare virgole, '=', virgolette doppie e caratteri di controllo.")


def _absolute_path(value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or any(
        unicodedata.category(char) == "Cc" for char in value
    ):
        raise ValidationError(f"{label}: percorso non valido.")
    path = Path(value)
    if not path.is_absolute():
        raise ValidationError(f"{label}: occorre un percorso assoluto nel container.")
    return path.resolve()


def _name_component(value: object, label: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not value and not empty) or any(
        char in "/\\" or unicodedata.category(char) == "Cc" for char in value
    ):
        raise ValidationError(f"{label} deve essere un nome senza separatori o caratteri di controllo.")
    return value


def normalize_pairs(pairs: object, mother_prefix: object, father_prefix: object) -> tuple[str, list[str]]:
    """Return canonical pair text and unique selected filenames in request order.

    R constructs pair output names independently of file prefixes. Distinct pairs
    that would overwrite a plot, including on Windows, are rejected explicitly.
    """
    mother = _name_component(mother_prefix, "Prefisso madre", empty=True)
    father = _name_component(father_prefix, "Prefisso padre", empty=True)
    if not isinstance(pairs, str) or not pairs:
        raise ValidationError("Coppie CPI mancanti o non valide.")
    normalized: list[str] = []
    selected: list[str] = []
    output_names: set[str] = set()
    sample_names: dict[str, str] = {}
    sample_roles: dict[str, str] = {}
    for pair in pairs.split(","):
        identifiers = [part.strip() for part in pair.split(":")]
        if len(identifiers) != 2 or not all(identifiers):
            raise ValidationError(f"Coppia CPI non valida: {pair}")
        if any(re.fullmatch(r"[A-Za-z0-9_.-]+", identifier) is None for identifier in identifiers):
            raise ValidationError("Identificativi CPI: usare lettere, numeri, punto, trattino o underscore.")
        if f"{mother}{identifiers[0]}".casefold() == f"{father}{identifiers[1]}".casefold():
            raise ValidationError("Madre e padre devono riferirsi a campioni distinti.")
        for label, prefix, identifier in (
            ("Madre", mother, identifiers[0]), ("Padre", father, identifiers[1]),
        ):
            _name_component(identifier, f"Identificativo {label}")
            name = f"{prefix}{identifier}.txt"
            folded = name.casefold()
            if folded in sample_names and sample_names[folded] != name:
                raise ValidationError(f"Nomi campione CPI ambigui: {sample_names[folded]} e {name}.")
            if folded in sample_roles and sample_roles[folded] != label:
                raise ValidationError(f"Campione CPI {name}: ruoli madre/padre incompatibili tra coppie.")
            sample_roles[folded] = label
            if folded not in sample_names:
                sample_names[folded] = name
                selected.append(name)
        normalized_pair = ":".join(identifiers)
        if normalized_pair in normalized:
            raise ValidationError("Coppia CPI duplicata.")
        normalized.append(normalized_pair)
        output = f"Mother{identifiers[0]}-Father{identifiers[1]}_DNPs".casefold()
        if output in output_names:
            raise ValidationError("Coppie CPI distinte produrrebbero lo stesso nome di risultato.")
        output_names.add(output)
    return ",".join(normalized), selected


def prepare_cpi(request: object) -> list[str]:
    """Validate a CPI request before writing staged inputs."""
    if not isinstance(request, dict) or not REQUEST_FIELDS.issubset(request) or set(request) - REQUEST_FIELDS - {"presentation", "marker_type", "scientific_settings", "err_const"}:
        raise ValidationError("Richiesta CPI non valida: campi mancanti o inattesi.")
    validate_request_presentation(request)
    if type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise ValidationError("Versione della richiesta CPI non supportata.")
    if request["workflow"] != "cpi":
        raise ValidationError("Workflow della richiesta CPI non valido.")
    popfreq = require_file(_absolute_path(request["popfreq"], "Frequenze di popolazione"),
                           "Frequenze di popolazione")
    marker = detect_marker_type(popfreq, whitespace=False)
    if request.get("marker_type") not in (None, "auto", marker):
        raise ValidationError("Tipo di marcatore diverso dalle frequenze di popolazione.")
    overrides = normalize_settings("cpi", request.get("scientific_settings", {}))
    if request.get("err_const") is not None:
        overrides[f"err_const_{marker.lower()}"] = request["err_const"]
    settings = normalize_settings("cpi", overrides)
    error = settings[f"err_const_{marker.lower()}"]
    pairs, required_names = normalize_pairs(
        request["pairs"], request["mother_prefix"], request["father_prefix"],
    )
    selected = request["samples"]
    if not isinstance(selected, list) or not selected:
        raise ValidationError("Nessuna tabella di input per CPI.")
    samples: dict[str, Path] = {}
    identities = FileIdentities()
    frequencies = FrequencyAlleles(popfreq, marker)
    warnings = frequencies.warnings
    count_contigs = {}
    identity_events = {}
    for item in selected:
        if not isinstance(item, dict) or set(item) != {"path", "name"}:
            raise ValidationError("Descrizione campione CPI non valida.")
        name = _name_component(item["name"], "Nome campione")
        if name not in required_names or name in samples:
            raise ValidationError(f"Campione CPI inatteso o duplicato: {name}")
        source = require_file(_absolute_path(item["path"], "Output del caller"), "Output del caller")
        identities.claim_sample(source, name, "CPI")
        issues, count_contigs[name] = inspect_count_input(
            source, marker, cpi=True, frequencies=frequencies, identity_events=identity_events.setdefault(name, {}))
        warnings.extend(issues)
        samples[name] = source
    if set(samples) != set(required_names):
        raise ValidationError("Mancano campioni richiesti dalle coppie CPI.")
    staging = CpiStaging(count_contigs, frequencies)

    mode = request["cutoff_mode"]
    cutoffs = request["cutoffs"]
    if not isinstance(mode, str) or mode not in {"all", "panel", "named"}:
        raise ValidationError("Modalità cutoff CPI non valida.")
    if not isinstance(cutoffs, list) or (
        (mode == "all" and cutoffs) or (mode == "panel" and len(cutoffs) != 1)
        or (mode == "named" and not cutoffs)
    ):
        raise ValidationError("Pannelli cutoff incoerenti con la modalità CPI.")
    panels = []
    labels: set[str] = set()
    for item in cutoffs:
        if not isinstance(item, dict) or set(item) != {"label", "path"}:
            raise ValidationError("Descrizione cutoff CPI non valida.")
        label = item["label"]
        if not isinstance(label, str):
            raise ValidationError("Etichetta cutoff CPI non valida.")
        label = label.strip()
        if mode == "panel":
            if label:
                raise ValidationError("Il pannello singolo CPI non richiede un'etichetta.")
        else:
            validate_cutoff_label(label)
        if label in labels:
            raise ValidationError(f"Etichetta cutoff duplicata: {label}")
        labels.add(label)
        source = require_file(_absolute_path(item["path"], "Pannello cutoff"), "Pannello cutoff")
        records = read_position_panel(source, marker_type=marker, contigs=staging.contigs, warnings=warnings)
        frequencies.check_panel(source, records)
        panels.append((label, source, records))

    work_dir = _absolute_path(request["work_dir"], "Cartella di lavoro")
    out_dir = _absolute_path(request["out_dir"], "Cartella risultati")
    if work_dir.is_relative_to(out_dir) or out_dir.is_relative_to(work_dir):
        raise ValidationError("Le cartelle di lavoro e risultati devono essere distinte e non sovrapposte.")
    sources = [popfreq, *samples.values(), *(source for _, source, _ in panels)]
    for source in sources:
        if source.is_relative_to(work_dir) or source.is_relative_to(out_dir):
            raise ValidationError("Gli input non possono trovarsi nelle cartelle di lavoro o risultati.")
    for directory in (work_dir, out_dir):
        if directory.exists() and not directory.is_dir():
            raise ValidationError(f"La destinazione non è una cartella: {directory}")
    if out_dir.is_dir() and any(out_dir.iterdir()):
        raise ValidationError("La cartella risultati deve essere vuota.")
    # R parses cutoff_map with unescaped comma/equal separators. Original panel
    # paths are safe because only the normalized staging paths reach that parser.
    if panels and any(char in str(work_dir) for char in ",="):
        raise ValidationError("Il percorso di lavoro CPI per i cutoff non può contenere virgole o '='.")
    staged_dir = work_dir / "inputs"
    native_panels = [work_dir / (f"{marker}panel.txt" if mode == "panel" else f"cutoff_{number:03d}.tsv")
                     for number in range(1, len(panels) + 1)]
    native_population = work_dir / "population.tsv"
    for destination in [staged_dir, *native_panels, native_population, work_dir / "input-validation.json"]:
        if destination.exists() or destination.is_symlink():
            raise ValidationError(f"Preparazione già presente: {destination}")

    # All validation precedes staging. Reused samples are copied only once.
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    staged_dir.mkdir()
    popfreq, normalized = staging.prepare(samples, staged_dir, popfreq, native_population)
    maps = []
    for (label, _, records), destination in zip(panels, native_panels):
        write_position_panel(records, destination, marker_type=marker)
        maps.append(f"{label}={destination}" if label else str(destination))
    normalized.extend((source, destination) for (_, source, _), destination in zip(panels, native_panels))
    write_input_report(work_dir, "cpi", warnings, normalized=normalized, population=Path(request["popfreq"]),
                       identities=identity_events)
    arguments = [
        "--pileup_dir", str(staged_dir), "--out_dir", str(out_dir),
        f"--pairs={pairs}", f"--mother_prefix={request['mother_prefix']}",
        f"--father_prefix={request['father_prefix']}", "--popfreq", str(popfreq),
        "--err_const", str(error),
    ]
    for key in ("min_fetal_reads", "min_fetal_percent"):
        if settings[key] is not None:
            arguments.extend(("--" + key, str(settings[key])))
    if maps:
        arguments.append("--cutoff_map=" + ",".join(maps))
    return arguments


def _shared_candidates(work: Path, marker: str, mother: str, father: str, panel: Path | None,
                       settings: dict, expected_maternal: int) -> int:
    """Count qualifying shared loci before frequency and paternal genotype selection."""
    coordinates = {"chr", "pos"} if marker == "SNP" else {"chr", "pos1", "pos2"}
    selected = None if panel is None else {
        locus_key(row, panel, line, marker) for line, row in table_rows(panel, coordinates, "CPI panel")
    }

    unavailable = set()

    def covered(name):
        path = work / "inputs" / name
        columns = coordinates | {"N_REF", "N_ALT", "N_Other", "total_count"}
        for line, row in table_rows(path, columns, "CPI counts", whitespace=True):
            key = locus_key(row, path, line, marker)
            if chromosome_region(key[0]) != "autosomes" or (selected is not None and key not in selected):
                continue
            if "read_identity" in row and any(action == "exclude_marker"
                    for _, _, action in read_identity_events(row, path, line, marker)):
                unavailable.add(key)
                continue
            if row["total_count"] == "NA":
                continue
            total = nonnegative_integer(row["total_count"], path, line, "total_count")
            if total < (settings["min_coverage"] or 1):
                continue
            ref, alt, other = (nonnegative_integer(row[col], path, line, col)
                               for col in ("N_REF", "N_ALT", "N_Other"))
            if ref + alt + other != total:
                raise ValidationError("CPI: inconsistent staged read counts.")
            yield key, ref, alt

    maternal = set()
    for key, ref, alt in covered(mother):
        if ref + alt == 0:
            continue
        ratio = ref / (ref + alt)
        if ratio >= settings["homozygous_ref_min"]:
            reads = alt
        elif ratio <= settings["homozygous_alt_max"]:
            reads = ref
        else:
            continue
        if (reads >= (settings["min_fetal_reads"] or 1)
                and 100 * reads / (ref + alt) >= (settings["min_fetal_percent"] or 0)):
            maternal.add(key)
    count = other_only = 0
    for key, ref, alt in covered(father):
        if key in maternal:
            count += 1
            other_only += int(ref + alt == 0)
    # Paternal ambiguity excludes the same coordinate from this pair's
    # maternal fraction. Match R even when reconciling an all-Other father.
    maternal.difference_update(unavailable)
    if not other_only or len(maternal) != expected_maternal:
        raise ValidationError("CPI: unable to reconcile missing paternal candidate count.")
    return count


def publish_cpi_summary(request: dict) -> None:
    """Resolve the native 0/0 count only when an all-Other father passed the filters.

    The native curve already keeps these candidates without assigning a genotype
    or PI. Its HET_with_frequency omits sites without a population row, so that
    column alone cannot replace N_sites_father. Preserve the native CSV in work.
    """
    settings = normalize_settings("cpi", request.get("scientific_settings"))
    if settings["other_fraction_max"] != 1:
        return
    work, output = Path(request["work_dir"]), Path(request["out_dir"])
    path = output / "Summary_FetalFraction_CPI.csv"
    if path.is_symlink() or not path.is_file():
        raise ValidationError("Missing or invalid prenatal CPI summary.")
    marker = request.get("marker_type", "DNP")
    pairs = {}
    for pair in request["pairs"].split(","):
        mother, father = (name.strip() for name in pair.split(":"))
        pairs[f"Mother{mother}-Father{father}_{marker}s"] = (
            request["mother_prefix"] + mother + ".txt", request["father_prefix"] + father + ".txt")
    if request["cutoff_mode"] == "all":
        panels = {None: None}
    elif request["cutoff_mode"] == "panel":
        panel = work / f"{marker}panel.txt"
        panels = {str(panel): panel}
    else:
        panels = {entry["label"].strip(): work / f"cutoff_{index:03d}.tsv"
                  for index, entry in enumerate(request["cutoffs"], 1)}
    columns = {"Pair", "N_sites_mother", "N_sites_father"}
    lines = None
    for line, row in table_rows(path, columns, "CPI summary", delimiter=","):
        if row["N_sites_father"] != "NA":
            continue
        if row["Pair"] not in pairs or row.get("Cutoff") not in panels:
            raise ValidationError("Unexpected prenatal CPI pair or cutoff.")
        maternal = nonnegative_integer(row["N_sites_mother"], path, line, "N_sites_mother")
        count = _shared_candidates(work, marker, *pairs[row["Pair"]], panels[row.get("Cutoff")],
                                   settings, maternal)
        # Preserve R's exact quoting and precision outside the one missing cell.
        # Pair and Cutoff cannot contain commas or newlines in the native map.
        if lines is None:
            original = path.read_bytes()
            lines = original.splitlines(keepends=True)
        index = list(row).index("N_sites_father")
        fields = lines[line - 1].split(b",")
        if len(fields) != len(row) or fields[index] != b"NA":
            raise ValidationError("Unexpected native prenatal CPI summary format.")
        fields[index] = str(count).encode("ascii")
        lines[line - 1] = b",".join(fields)
    if lines is not None:
        with (work / "native-Summary_FetalFraction_CPI.csv").open("xb") as native:
            native.write(original)
        prepared = output / ".cpi-summary.csv"
        with prepared.open("xb") as stream:
            stream.writelines(lines)
        prepared.replace(path)
