from __future__ import annotations

from collections.abc import Collection
import csv
import re
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from newpat_scientific.errors import ValidationError
from newpat_scientific.chromosomes import chromosome_region, prefix_alias
from newpat_scientific.files import alignment_suffix, input_text, nonnegative_integer, numeric_token


@dataclass(frozen=True)
class DnpRecord:
    chromosome: str
    pos1: int
    pos2: int
    reference: str
    alternative: str


@dataclass(frozen=True)
class SnpRecord:
    chromosome: str
    position: int
    reference: str
    alternative: str


def reference_lengths(index: Path) -> dict[str, int]:
    lengths: dict[str, int] = {}
    with input_text(index) as handle:
        for number, line in enumerate(handle, 1):
            columns = line.rstrip("\r\n").split("\t")
            if len(columns) < 5 or not columns[0] or columns[0] in lengths:
                raise ValidationError(f"{index.name}: riga {number}, indice FASTA non valido.")
            lengths[columns[0]] = nonnegative_integer(columns[1], index, number, "length")
    return lengths


def require_reference_windows(lengths: dict[str, int], windows) -> dict[str, int]:
    """Check one-based window bounds and return the lengths of targeted contigs."""
    targets = {}
    for chromosome, first, last in windows:
        if chromosome not in lengths or first < 1 or last > lengths[chromosome]:
            raise ValidationError(f"Finestra del pannello fuori dal riferimento FASTA: {chromosome}:{first}-{last}.")
        targets[chromosome] = lengths[chromosome]
    return targets


def read_bam_dictionary(header: Path, bam: Path, *, md5s: dict[str, str] | None = None) -> tuple[dict[str, int], bool]:
    """Read the sequence dictionary in BAM target order from samtools view -H."""
    sequences: dict[str, int] = {}
    coordinate_sorted = False
    with input_text(header) as handle:
        for line in handle:
            fields = line.rstrip("\r\n").split("\t")
            if fields[0] == "@HD":
                coordinate_sorted = "SO:coordinate" in fields[1:]
            if fields[0] != "@SQ":
                continue
            tags = dict(field.split(":", 1) for field in fields[1:] if ":" in field)
            name, length = tags.get("SN"), tags.get("LN", "")
            if not name or name in sequences or not length.isdecimal() or int(length) <= 0:
                raise ValidationError(f"{bam.name}: voce @SQ non valida o duplicata.")
            if md5s is not None and "M5" in tags:
                digest = tags["M5"].lower()
                if not re.fullmatch(r"[a-f0-9]{32}", digest):
                    raise ValidationError(f"{bam.name}: MD5 (M5) non valido per {name}.")
                md5s[name] = digest
            sequences[name] = int(length)
    return sequences, coordinate_sorted


def require_bam_targets(bam: Path, sequences: dict[str, int], targets: Collection[str],
                        reference: dict[str, int]) -> None:
    """Require exact panel names and reject conflicting lengths anywhere both dictionaries overlap."""
    if alignment_suffix(bam) == ".cram":
        for name in sequences:
            if name not in reference:
                raise ValidationError(f"{bam.name}: contig CRAM assente dal riferimento FASTA locale: {name}.")
    target_aliases = {prefix_alias(name) for name in targets}
    observed = {}
    for name in sequences:
        key = prefix_alias(name)
        if key in target_aliases and key in observed:
            raise ValidationError(f"{bam.name}: contig distinti {observed[key]} e {name} "
                                  "corrispondono allo stesso cromosoma del pannello.")
        observed[key] = name
    for name in targets:
        if name not in sequences:
            raise ValidationError(f"{bam.name}: contig del pannello assente dal dizionario BAM: {name}.")
    for name, length in sequences.items():
        if name in reference and reference[name] != length:
            raise ValidationError(
                f"{bam.name}: lunghezza discordante per {name} "
                f"(BAM {length}, FASTA {reference[name]})."
            )


class _PanelSites:
    """Resolve names against the selected data before comparing biological loci."""
    def __init__(self, path, contigs, region, warnings):
        self.path = path
        self.region = region
        self.warnings = warnings
        self.names = {}
        self.seen = {}
        self.records = []
        for name in contigs or ():
            key = prefix_alias(name)
            if key in self.names and self.names[key] != name:
                self.names[key] = None
            else:
                self.names[key] = name

    def add(self, chromosome, positions, alleles, number):
        key = prefix_alias(chromosome)
        name = self.names.setdefault(key, chromosome)
        if name is None:
            raise ValidationError(f"{self.path.name}: riga {number}, più contig distinti corrispondono "
                                  f"al cromosoma {chromosome}. Verificare la nomenclatura dei dati.")
        locus = (name, *positions)
        label = f"{chromosome}:" + "-".join(map(str, positions))
        if self.region and chromosome_region(name) != self.region:
            raise ValidationError(f"{self.path.name}: riga {number}, il marcatore {label} "
                                  f"non appartiene alla regione {self.region}.")
        previous = self.seen.get(locus)
        if previous is not None:
            previous_alleles, previous_line = previous
            if previous_alleles != alleles:
                raise ValidationError(f"{self.path.name}: posizione duplicata {label}, alleli discordanti "
                                      f"alle righe {previous_line} ({'/'.join(previous_alleles)}) "
                                      f"e {number} ({'/'.join(alleles)}).")
            if self.warnings is not None:
                self.warnings.append({"code": "input.duplicate_marker", "path": str(self.path), "row": number,
                                      "message": f"Marcatore identico {label}: mantenuta la riga {previous_line}."})
            return
        self.seen[locus] = alleles, number
        record_class = SnpRecord if len(positions) == 1 else DnpRecord
        self.records.append(record_class(name, *positions, *alleles))


def read_dnp_list(path: Path, *, contigs=None, region=None, warnings=None) -> list[DnpRecord]:
    sites = _PanelSites(path, contigs, region, warnings)
    columns = ("chr", "pos1", "pos2", "ref", "alt")
    order = None
    with input_text(path) as handle:
        for line_number, line in enumerate(handle, start=1):
            # DNPcall uses read.table() with its whitespace separator.
            row = line.split()
            if not row or all(not value.strip() for value in row):
                continue
            if len(row) != 5:
                raise ValidationError(
                    f"DNP_list: riga {line_number} con {len(row)} colonne, attese 5."
                )
            if order is None:
                header = tuple(value.lower() for value in row)
                if set(header) == set(columns):
                    order = [header.index(name) for name in columns]
                    continue
                order = range(len(columns))
            chromosome, pos1_text, pos2_text, reference, alternative = (row[i] for i in order)
            # The caller builds locus keys as chr:pos1|chr:pos2 and splits
            # them using these delimiters. Reject ambiguous names up front.
            if any(char in chromosome for char in (":", "|", "\0")):
                raise ValidationError(f"DNP_list: cromosoma non rappresentabile alla riga {line_number}.")
            try:
                pos1 = int(numeric_token(pos1_text))
                pos2 = int(numeric_token(pos2_text))
            except ValueError as exc:
                raise ValidationError(
                    f"DNP_list: coordinate non numeriche alla riga {line_number}."
                ) from exc
            # DNPcall includes the base preceding pos1 in its four-base
            # window. Its zero-based BED start is pos1 - 2, so position 1
            # cannot produce a valid interval and must fail before execution.
            if pos1 < 2:
                raise ValidationError(
                    f"DNP_list: pos1 deve essere almeno 2 per includere la base precedente alla riga {line_number}."
                )
            if pos2 != pos1 + 1:
                raise ValidationError(
                    f"DNP_list: pos2 deve essere pos1 + 1 alla riga {line_number}."
                )
            reference = reference.upper()
            alternative = alternative.upper()
            if len(reference) != 2 or len(alternative) != 2:
                raise ValidationError(
                    f"DNP_list: REF e ALT devono essere dinucleotidi alla riga {line_number}."
                )
            if set(reference + alternative) - set("ACGT"):
                raise ValidationError(
                    f"DNP_list: allele non valido alla riga {line_number}."
                )
            if reference == alternative:
                raise ValidationError(f"DNP_list: REF e ALT devono essere distinti alla riga {line_number}.")
            sites.add(chromosome, (pos1, pos2), (reference, alternative), line_number)
    if not sites.records:
        raise ValidationError(f"DNP_list vuoto: {path}")
    return sites.records


def write_dnp_list(records: list[DnpRecord], destination: Path) -> None:
    """Write the validated five-column panel consumed by DNPcall."""
    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        for record in records:
            writer.writerow([record.chromosome, record.pos1, record.pos2,
                             record.reference, record.alternative])


def write_position_panel(records: list[DnpRecord | SnpRecord], destination: Path, marker_type: str | None = None) -> None:
    """Normalize positions and retain optional reference/alternative alleles."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    snp = marker_type == "SNP" or (records and isinstance(records[0], SnpRecord))
    alleles = bool(records) and all(record.reference and record.alternative for record in records)
    if any(bool(record.reference or record.alternative) != alleles for record in records):
        raise ValidationError("Il pannello deve contenere REF/ALT per tutti i siti oppure per nessuno.")
    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow((["chr", "pos"] if snp else ["chr", "pos1", "pos2"] if alleles else ["n°DNP", "chr", "pos1", "pos2"]) + (["REF", "ALT"] if alleles else []))
        for index, record in enumerate(records, 1):
            values = ([record.chromosome, record.position] if snp else
                      ([record.chromosome, record.pos1, record.pos2] if alleles else
                       [f"DNP{index:03d}", record.chromosome, record.pos1, record.pos2]))
            writer.writerow(values + ([record.reference, record.alternative] if alleles else []))


def _snp_panel_rows(path: Path):
    columns = ("chr", "pos", "ref", "alt")
    with input_text(path) as handle:
        reader = csv.reader(handle, delimiter="\t", strict=True)
        rows = ((reader.line_num, row) for row in reader if row)
        first = next(rows, None)
        if first is None:
            raise ValidationError(f"Lista SNP vuota: {path}")
        names = tuple(field.strip().lower() for field in first[1])
        headerless = len(names) != len(set(names)) or set(names) not in (set(columns), set(columns[1:]))
        if headerless:
            if len(names) == 4:
                names = columns
            elif len(names) == 3:
                names = columns[1:]
            else:
                raise ValidationError(f"Lista SNP {path.name}: attese le colonne chr, pos, ref, alt oppure "
                                      "pos, ref, alt, con o senza intestazione.")
            rows = chain((first,), rows)
        for number, fields in rows:
            if len(fields) != len(names):
                raise ValidationError(f"{path.name}: riga {number}, attese {len(names)} colonne, trovate {len(fields)}.")
            yield number, dict(zip(names, fields, strict=True)), headerless


def read_snp_list(path: Path, *, for_bed: bool = True, contigs=None, region=None, warnings=None) -> list[SnpRecord]:
    """Accept SNPcall 2.0 panels and normalize the legacy chr:position format.

    Both interfaces use a three-base window. Coordinates must therefore leave
    room for both neighbours in R's signed 32-bit coordinate representation.
    ``for_bed`` remains a compatibility argument for existing callers.
    """
    sites = _PanelSites(path, contigs, region, warnings)
    for line_number, row, headerless in _snp_panel_rows(path):
        coordinate = row["pos"].strip()
        try:
            if "chr" in row:
                chromosome, position_text = row["chr"].strip(), coordinate
            else:
                chromosome, position_text = coordinate.rsplit(":", 1)
            if headerless and not re.fullmatch(r"[0-9]+", position_text):
                raise ValueError
            position = int(numeric_token(position_text))
        except ValueError as exc:
            raise ValidationError(
                f"Lista SNP: coordinata non valida alla riga {line_number}: {coordinate}"
            ) from exc
        if (not 2 <= position <= 2147483646 or not chromosome or ":" in chromosome
                or any(c.isspace() for c in chromosome)):
            raise ValidationError(
                f"Lista SNP: posizione fuori intervallo 2..2147483646 o cromosoma non valido alla riga {line_number}: {coordinate}"
            )
        alleles = [row[name].strip().upper() for name in ("ref", "alt")]
        if any(len(allele) != 1 or allele not in "ACGT" for allele in alleles) or alleles[0] == alleles[1]:
            raise ValidationError(f"{path.name}: riga {line_number}, ref e alt devono essere basi distinte A/C/G/T.")
        sites.add(chromosome, (position,), tuple(alleles), line_number)
    if not sites.records:
        raise ValidationError(f"Lista SNP vuota: {path}")
    return sites.records


def read_snp_positions(path: Path, *, for_bed: bool = True, contigs=None, region=None) -> list[tuple[str, int]]:
    return [(row.chromosome, row.position) for row in read_snp_list(path, for_bed=for_bed, contigs=contigs, region=region)]


def read_regional_panel(path: Path, marker_type: str, region: str) -> list[SnpRecord | DnpRecord]:
    if region not in {"autosomes", "x", "y"} or marker_type not in {"SNP", "DNP"}:
        raise ValidationError("Tipo di marcatore o regione del pannello non validi.")
    reader = read_snp_list if marker_type == "SNP" else read_dnp_list
    return reader(path, region=region)


def write_snp_list(records: list[SnpRecord], destination: Path) -> None:
    with destination.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["chr", "pos", "ref", "alt"])
        for row in records:
            writer.writerow([row.chromosome, row.position, row.reference, row.alternative])


def read_position_panel(path: Path, marker_type: str = "DNP", *, contigs=None, region=None, warnings=None,
                        language: str = "it") -> list[DnpRecord | SnpRecord]:
    """Read typed coordinates, preserving optional alleles for downstream CPI."""
    if marker_type not in {"SNP", "DNP"}:
        raise ValidationError("Tipo marcatore non valido: usare SNP oppure DNP.")
    with input_text(path, language=language) as handle:
        rows = [(number, next(csv.reader([line], delimiter="\t", strict=True)))
                for number, line in enumerate(handle, 1) if line.strip()]
    if not rows:
        raise ValidationError(f"Pannello vuoto: {path}")
    if len(rows[0][1]) == 1:
        rows = [(number, row[0].split() if len(row) == 1 else row) for number, row in rows]
    first_line, fields = rows[0]
    names = [re.sub(r"[^a-z0-9]", "", name.lower()) for name in fields]
    if marker_type == "SNP" and (set(names) == {"pos", "ref", "alt"} or
                                 (len(names) == 3 and ":" in fields[0])):
        return read_snp_list(path, for_bed=False, contigs=contigs, region=region, warnings=warnings)
    coordinates = ["chr", "pos"] if marker_type == "SNP" else ["chr", "pos1", "pos2"]
    width = len(names)
    if all(name in names for name in coordinates):
        labels = [field.strip().casefold() for field in fields]
        if (not all(labels) or len(set(labels)) != width
                or any(names.count(name) > 1 for name in (*coordinates, "ref", "alt"))):
            raise ValidationError(f"{path.name}: row {first_line}, empty or duplicate panel column names."
                                  if language == "en" else
                                  f"{path.name}: riga {first_line}, colonne vuote o duplicate nel pannello.")
        columns = [names.index(name) for name in coordinates]
        if ("ref" in names) != ("alt" in names):
            raise ValidationError(f"Il pannello richiede entrambe le colonne REF e ALT: {path}")
        allele_columns = [names.index(name) for name in ("ref", "alt")] if "ref" in names else []
        rows = rows[1:]
    else:
        # Only a header can identify annotation columns. A headerless panel is
        # either coordinates alone or coordinates followed by both alleles.
        size = len(coordinates)
        if width not in (size, size + 2):
            raise ValidationError(f"{path.name}: row {first_line}, expected {size} or {size + 2} columns, found {width}."
                                  if language == "en" else
                                  f"{path.name}: riga {first_line}, attese {size} o {size + 2} colonne, trovate {width}.")
        columns = list(range(size))
        allele_columns = [size, size + 1] if width == size + 2 else []
    sites = _PanelSites(path, contigs, region, warnings)
    for number, row in rows:
        if len(row) != width:
            raise ValidationError(f"{path.name}: row {number}, expected {width} columns, found {len(row)}."
                                  if language == "en" else
                                  f"{path.name}: riga {number}, attese {width} colonne, trovate {len(row)}.")
        chromosome = row[columns[0]].strip()
        try:
            positions = [int(numeric_token(row[index])) for index in columns[1:]]
        except ValueError as exc:
            raise ValidationError(f"Pannello: coordinate non intere alla riga {number}.") from exc
        if (not chromosome or any(char.isspace() for char in chromosome) or min(positions) < 1
                or (marker_type == "DNP" and positions[1] <= positions[0])):
            raise ValidationError(f"Pannello: coordinate non valide alla riga {number}.")
        alleles = [row[index].strip().upper() for index in allele_columns] if allele_columns else ["", ""]
        length = 1 if marker_type == "SNP" else 2
        if allele_columns and (any(len(value) != length or set(value) - set("ACGT") for value in alleles) or alleles[0] == alleles[1]):
            raise ValidationError(f"Pannello: REF/ALT devono essere alleli {marker_type} distinti alla riga {number}.")
        sites.add(chromosome, positions, tuple(alleles), number)
    if not sites.records:
        raise ValidationError(f"Pannello senza siti: {path}")
    return sites.records


def write_snp_bed(positions: list[tuple[str, int]], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        for chromosome, position in positions:
            writer.writerow([chromosome, position - 2, position + 1])
