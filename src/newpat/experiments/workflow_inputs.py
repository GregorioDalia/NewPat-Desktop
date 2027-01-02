"""Input selection, read-only aliases and presentation shared by workflow entry points."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import time

from newpat.errors import InputValidationError, ValidationError
from newpat.experiments.tracking import input_stat_snapshot
from newpat.experiments.mounts import INPUT_ROOT, InputMounts
from newpat.validation.files import FileIdentities, require_file, require_sidecar
from newpat.validation.integrity import reference_sha256
from newpat_scientific.cpi import validate_cutoff_label
from newpat_scientific.files import FrequencyAlleles, alignment_index_suffixes, alignment_suffix
from newpat_scientific.panels import read_position_panel
from newpat_scientific.reference_index import verify_layout


def bind_alignment(mounts: InputMounts, bam: Path, target: PurePosixPath) -> list[Path]:
    if alignment_suffix(bam) == ".cram":
        with bam.open("rb") as stream:
            header = stream.read(26)
        if len(header) != 26 or header[:4] != b"CRAM":
            raise ValidationError(f"{bam.name}: intestazione CRAM mancante o incompleta.")
    mounts.bind_file(bam, target=target)
    inputs = [bam]
    # BAM sidecars are not experiment inputs unless selected explicitly.
    # Preserve the separate legacy CRAM input inventory.
    if alignment_suffix(bam) != ".cram":
        return inputs
    for suffix in alignment_index_suffixes(bam):
        for candidate in (Path(str(bam) + suffix), bam.with_suffix(suffix)):
            if candidate.is_file():
                index = candidate.resolve()
                mounts.bind_file(index, target=PurePosixPath(str(target) + suffix))
                inputs.append(index)
                break
    return inputs


@dataclass(frozen=True)
class ReviewedReference:
    """Identity of the exact FASTA and indexes whose layout the desktop checked."""
    fasta: Path
    fasta_sha256: str
    index_sha256: str
    gzi_sha256: str | None = None

    def recheck(self) -> None:
        """At launch, prove that all bytes still match the reviewed layout."""
        files = [(self.fasta, self.fasta_sha256), (Path(str(self.fasta) + ".fai"), self.index_sha256)]
        if self.gzi_sha256 is not None:
            files.append((Path(str(self.fasta) + ".gzi"), self.gzi_sha256))
        try:
            before = {}
            for path, _ in files:
                before[path] = input_stat_snapshot(path.stat())
            for path, expected in files:
                with path.open("rb") as stream:
                    if reference_sha256(stream) != expected:
                        raise _changed_reference(path)
            for path, _ in files:
                if input_stat_snapshot(path.stat()) != before[path]:
                    raise _changed_reference(path)
        except OSError as exc:
            raise _changed_reference(path) from exc


def _changed_reference(path: Path) -> InputValidationError:
    return InputValidationError("input_changed", f"Il file {path.name} è cambiato. Controllalo prima di riprovare.",
                                filename=path.name)


def bind_reference(mounts: InputMounts, reference: Path, *, language="it",
                   verified: ReviewedReference | None = None) -> tuple[PurePosixPath, list[Path]]:
    reference = require_file(reference, "FASTA")
    index = require_sidecar(reference, ".fai", "Indice FASTA")
    compressed = reference.suffix.lower() in {".gz", ".bgz", ".bgzf"}
    target = INPUT_ROOT / "reference" / ("genome.fa.gz" if compressed else "genome.fa")
    mounts.bind_file(reference, target=target)
    mounts.bind_file(index, target=PurePosixPath(str(target) + ".fai"))
    inputs = [reference, index]
    gzi = None
    if compressed:
        gzi = require_sidecar(reference, ".gzi", "Indice FASTA BGZF")
        mounts.bind_file(gzi, target=PurePosixPath(str(target) + ".gzi"))
        inputs.append(gzi)
    if verified is None:
        start = time.monotonic()
        mounts.fasta_sha256 = verify_layout(reference, index, compressed, language, gzi)
        mounts.fasta_validation_seconds = time.monotonic() - start
    else:
        # The catalog has just checked the full hashes, or launch has rechecked them.
        if verified.fasta != reference or compressed != (verified.gzi_sha256 is not None):
            raise _changed_reference(reference)
        mounts.fasta_sha256 = verified.fasta_sha256
    return target, inputs


def sample_presentation(samples: list[dict]) -> dict:
    """Keep original names separate from controlled engine identities and paths."""
    return {
        "samples": {sample["sample_id"]: Path(sample["original_path"]).name for sample in samples},
        "pairs": {},
    }


def select_bams(
    *, bam: Path | None, bams: list[Path] | None, bamlist: Path | None,
) -> tuple[list[Path], Path | None]:
    """Resolve BAM selection once for direct analyses and composed workflows."""
    if sum((bam is not None, bams is not None, bamlist is not None)) != 1:
        raise ValidationError("Indicare uno o più --bam oppure un solo --bamlist.")
    source_list = None
    if bamlist is not None:
        source_list = require_file(bamlist, "Lista BAM")
        selected = []
        try:
            lines = source_list.read_text(encoding="utf-8-sig").splitlines()
        except UnicodeError as exc:
            raise ValidationError(f"Lista BAM: usare un file di testo UTF-8: {source_list}") from exc
        for line in lines:
            value = line.strip()
            if not value:
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            entry = Path(value).expanduser()
            selected.append(entry if entry.is_absolute() else source_list.parent / entry)
    else:
        selected = [bam] if bam is not None else list(bams or [])
    if not selected:
        raise ValidationError("La lista BAM è vuota.")
    checked = [require_file(path, "BAM") for path in selected]
    identities = FileIdentities()
    seen = {}
    for path, source in zip(checked, selected, strict=True):
        key = identities.key(path)
        if key in seen:
            raise ValidationError(f"I file {seen[key]} e {source} indicano lo stesso BAM nella lista.")
        seen[key] = source
    return checked, source_list


def select_cpi_cutoffs(
    *, panel: Path | None, cutoffs: list[tuple[str, Path]] | None,
    cutoff_map: str | None, panel_option: str = "--panel", marker_type: str = "DNP", language: str = "it",
    frequencies: FrequencyAlleles | None = None,
) -> tuple[str, list[tuple[str, Path]]]:
    if sum((panel is not None, cutoffs is not None, cutoff_map is not None)) > 1:
        raise ValidationError(f"Scegliere {panel_option}, --cutoff oppure --cutoff-map.")
    requested_cutoffs = list(cutoffs or [])
    if cutoffs is not None and not requested_cutoffs:
        raise ValidationError("Indicare almeno un cutoff.")
    if cutoff_map is not None:
        if not cutoff_map.strip():
            raise ValidationError("La mappa cutoff è vuota; ometterla per la modalità ALL.")
        for value in cutoff_map.split(","):
            value = value.strip()
            if "=" in value:
                label, filename = (part.strip() for part in value.split("=", 1))
            else:
                label, filename = value, value
            if not filename:
                raise ValidationError("Percorso cutoff mancante.")
            requested_cutoffs.append((label, Path(filename)))
    if panel is not None:
        requested_cutoffs.append(("", panel))
    normalized_cutoffs = []
    labels = set()
    for label, source in requested_cutoffs:
        label = label.strip()
        if panel is None:
            validate_cutoff_label(label, language=language)
            if label in labels:
                raise ValidationError(f"Etichetta cutoff duplicata: {label}")
            labels.add(label)
        source = require_file(source, "Pannello cutoff")
        records = read_position_panel(source, marker_type, region="autosomes", language=language)
        if frequencies is not None:
            frequencies.check_panel(source, records)
        normalized_cutoffs.append((label, source))
    cutoff_mode = "panel" if panel is not None else "named" if normalized_cutoffs else "all"
    return cutoff_mode, normalized_cutoffs
