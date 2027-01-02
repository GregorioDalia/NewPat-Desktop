"""Prepare DNPcall's native files inside the scientific image.

The R script retains its equals-delimited option interface and delegates BAM
acquisition to the bundled argv-based helper. Safe container aliases keep that
interface unambiguous; original host paths are retained by the client.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata

from newpat_scientific.errors import ValidationError
from newpat_scientific.presentation import validate_request_presentation
from newpat_scientific.scratch import verify_reference_indexes
from newpat_scientific.files import alignment_index_suffixes, require_file, require_sidecar, write_input_report
from newpat_scientific.panels import read_dnp_list, reference_lengths, require_reference_windows, write_dnp_list
from newpat_scientific.settings import normalize_settings, validate_call_acquisition


REQUEST_FIELDS = {
    "schema_version", "workflow", "panel", "samples", "reference", "parallel",
    "work_dir", "out_dir",
}


@dataclass(frozen=True)
class DnpPreparation:
    native_arguments: list[str]
    working_dir: Path


def _absolute_path(value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or any(
        unicodedata.category(char) == "Cc" for char in value
    ):
        raise ValidationError(f"{label}: percorso non valido.")
    path = Path(value)
    if not path.is_absolute():
        raise ValidationError(f"{label}: occorre un percorso assoluto nel container.")
    return path.resolve()


def _native_path(path: Path, label: str) -> str:
    # Posix separators also keep preparation tests portable on Windows. In the
    # Linux image these paths are absolute container-side aliases.
    value = path.as_posix()
    if re.fullmatch(r"[A-Za-z0-9_./:-]+", value) is None:
        raise ValidationError(
            f"{label}: DNPcall richiede un alias di input senza spazi o caratteri speciali."
        )
    return value


def valid_sample_alias(path: Path, position: int, count: int) -> bool:
    # A regional step may select just one of the BAMs mounted for the full plan.
    if path.stem == f"sample_{position:04d}":
        return True
    return (count == 1 and path.stem != "sample_0000"
            and re.fullmatch(r"sample_(?:[0-9]{4}|[1-9][0-9]{4,})", path.stem) is not None)


def prepare_dnp(request: object, *, cancelled=None) -> DnpPreparation:
    """Validate all inputs before writing the native R panel and sample list."""
    if (not isinstance(request, dict) or not REQUEST_FIELDS.issubset(request)
            or set(request) - REQUEST_FIELDS - {"presentation", "scientific_settings"}):
        raise ValidationError("Richiesta DNPcall non valida: campi mancanti o inattesi.")
    validate_request_presentation(request)
    if type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise ValidationError("Versione della richiesta DNPcall non supportata.")
    if request["workflow"] != "dnp-call":
        raise ValidationError("Workflow della richiesta DNPcall non valido.")
    validate_call_acquisition("dnp-call", normalize_settings("dnp-call", request.get("scientific_settings")))
    if type(request["parallel"]) is not bool:
        raise ValidationError("La modalità parallela DNPcall deve essere booleana.")
    selected = request["samples"]
    if not isinstance(selected, list) or not selected:
        raise ValidationError("Nessun BAM selezionato per DNPcall.")

    panel = require_file(_absolute_path(request["panel"], "Pannello DNP"), "Pannello DNP")
    reference = require_file(_absolute_path(request["reference"], "FASTA"), "FASTA")
    native_reference = _native_path(reference, "FASTA")
    fasta_index = require_sidecar(reference, ".fai", "Indice FASTA").resolve()
    lengths = reference_lengths(fasta_index)
    warnings = []
    records = read_dnp_list(panel, contigs=lengths, warnings=warnings)
    require_reference_windows(lengths, (
        (row.chromosome, row.pos1 - 1, row.pos2 + 1) for row in records
    ))
    sources = [panel, reference, fasta_index]
    gzi = None
    if reference.suffix.lower() in {".gz", ".bgz", ".bgzf"}:
        gzi = require_sidecar(reference, ".gzi", "Indice FASTA BGZF").resolve()
        sources.append(gzi)
    reference_check = verify_reference_indexes(reference, fasta_index, gzi, cancelled=cancelled)

    bams: list[str] = []
    seen: set[tuple[int, int]] = set()
    for number, item in enumerate(selected, start=1):
        if not isinstance(item, dict) or set(item) != {"path", "sample_id"}:
            raise ValidationError("Descrizione campione DNPcall non valida.")
        bam = require_file(_absolute_path(item["path"], "BAM"), "BAM")
        native_bam = _native_path(bam, "BAM")
        if (item["sample_id"] != bam.stem or bam.suffix not in {".bam", ".cram"}
                or not valid_sample_alias(bam, number, len(selected))):
            raise ValidationError("L'allineamento e l'ID devono usare lo stesso alias numerato DNPcall.")
        info = bam.stat()
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            raise ValidationError("Lo stesso BAM compare più volte nella richiesta DNPcall.")
        seen.add(identity)
        bams.append(native_bam)
        sources.append(bam)
        # Protect adjacent user files from output-directory collisions too.
        # Regional acquisition uses indexes produced inside this run's scratch.
        for suffix in alignment_index_suffixes(bam):
            for candidate in (Path(str(bam) + suffix), bam.with_suffix(suffix)):
                if candidate.is_file():
                    sources.append(candidate.resolve())

    work_dir = _absolute_path(request["work_dir"], "Cartella di lavoro")
    out_dir = _absolute_path(request["out_dir"], "Cartella risultati")
    if work_dir.name != "work" or out_dir.name != "output" or work_dir.parent != out_dir.parent:
        raise ValidationError("DNPcall richiede cartelle work e output nella stessa radice di esecuzione.")
    run_dir = work_dir.parent
    for source in sources:
        if source.is_relative_to(work_dir) or source.is_relative_to(out_dir):
            raise ValidationError("Gli input non possono trovarsi nelle cartelle di lavoro o risultati.")
    for directory in (run_dir, work_dir, out_dir):
        if directory.exists() and not directory.is_dir():
            raise ValidationError(f"La destinazione non è una cartella: {directory}")
    if out_dir.is_dir() and any(out_dir.iterdir()):
        raise ValidationError("La cartella risultati deve essere vuota.")
    native_panel = work_dir / "DNP_list.txt"
    bamlist = work_dir / "bamlist.txt"
    for destination in (
        native_panel, bamlist, run_dir / "mpileup.txt", run_dir / "pileups", run_dir / "bedfile_for_mpileup.bed",
        work_dir / "input-validation.json",
    ):
        if destination.exists() or destination.is_symlink():
            raise ValidationError(f"Preparazione già presente: {destination}")

    # All validation precedes writes; large files are read through their mounts.
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_dnp_list(records, native_panel)
    write_input_report(work_dir, "dnp-call", warnings, normalized=[(panel, native_panel)],
                       reference_check=reference_check)
    with bamlist.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("".join(path + "\n" for path in bams))
    arguments = [
        "--bamlist=work/bamlist.txt", "--DNPs=work/DNP_list.txt",
        # R searches options with unanchored regular expressions and takes the
        # first match. Keep fixed options before the reference so a safe alias
        # such as /inputs/--output/genome.fa cannot become the output directory.
        "--out=output", f"--reference={native_reference}",
    ]
    if request["parallel"]:
        arguments.append("--parallel")
    return DnpPreparation(arguments, run_dir)
