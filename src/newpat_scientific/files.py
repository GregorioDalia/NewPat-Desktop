from __future__ import annotations

import csv
from contextlib import contextmanager
from decimal import Decimal, DecimalException, Inexact, InvalidOperation, localcontext
import hashlib
import json
import math
from pathlib import Path
import re
import shlex
from typing import NamedTuple

from newpat_scientific.chromosomes import prefix_alias
from newpat_scientific.errors import LocalizedValidationError, ValidationError


_ALLELIC_COUNTS = {"REF", "ALT", "N_REF", "N_ALT", "N_Other"}
CONTAMINATION_COLUMNS = {"chr", "pos1", "pos2"} | _ALLELIC_COUNTS
DNP_OUTPUT_COLUMNS = CONTAMINATION_COLUMNS | {"total_count"}
_FREQUENCY_TOLERANCE = Decimal("0.000001")
_UNSAFE_TSV_FIELD = re.compile(r"[\t\r\n\x00]")
# shlex splits on space, tab, CR and LF only. Other whitespace, escaping
# and quotes require its full grammar, including on malformed rows.
_SHELL_FIELDS = re.compile(r"""["'\\]|[^\S \t\r\n]""")


def alignment_suffix(path: Path) -> str:
    """Preserve CRAM in mounted paths and keep legacy BAM aliases for other input names."""
    return ".cram" if path.suffix.lower() == ".cram" else ".bam"


def alignment_index_suffixes(path: Path) -> tuple[str, ...]:
    return (".crai",) if alignment_suffix(path) == ".cram" else (".bai", ".csi")


def cram_reference_options(alignment: Path, reference: Path | None) -> list[str]:
    """The samtools view reader must decode CRAM against the experiment's local FASTA."""
    if alignment_suffix(alignment) != ".cram":
        return []
    if reference is None:
        raise ValidationError("CRAM richiede il riferimento FASTA locale.")
    return ["-T", str(reference)]

class FileIdentities:
    def __init__(self):
        self._fallback_paths: list[Path] = []
        self._sample_names = {}

    def key(self, path: Path) -> tuple[int, int] | int:
        """Follow links, like samefile. Keep its comparison on less capable filesystems."""
        info = path.stat()
        if (info.st_dev or 0) > 0 and (info.st_ino or 0) > 0:
            return info.st_dev, info.st_ino
        for number, previous in enumerate(self._fallback_paths):
            if path.samefile(previous):
                return number
        self._fallback_paths.append(path)
        return len(self._fallback_paths) - 1

    def claim_sample(self, path: Path, name: str, workflow: str) -> None:
        key = self.key(path)
        if key in self._sample_names:
            raise ValidationError(f"I campioni {workflow} {self._sample_names[key]} e {name} usano la stessa tabella.")
        self._sample_names[key] = name


@contextmanager
def input_text(path: Path, *, language: str = "it"):
    """Translate expected text/parser failures at the shared input boundary."""
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            yield handle
    except UnicodeError as exc:
        raise ValidationError(f"{path.name}: invalid encoding. Save the file as UTF-8." if language == "en" else
                              f"{path.name}: codifica non valida. Salvare il file come UTF-8.") from exc
    except csv.Error as exc:
        raise ValidationError(f"{path.name}: invalid table ({exc})." if language == "en" else
                              f"{path.name}: tabella non valida ({exc}).") from exc


def table_rows(path: Path, required: set[str], context: str, *, whitespace: bool = False,
               delimiter: str = "\t", language: str = "it", plain_tsv: bool = False):
    """Yield complete, uniquely named rows without retaining a whole input table."""
    with input_text(path, language=language) as handle:
        if whitespace:
            def split_rows():
                for number, line in enumerate(handle, 1):
                    if not line.strip():
                        continue
                    try:
                        fields = shlex.split(line, comments=False) if _SHELL_FIELDS.search(line) else line.split()
                        yield number, fields
                    except ValueError as exc:
                        raise ValidationError(f"{path.name}: row {number}, invalid quoting." if language == "en" else
                                              f"{path.name}: riga {number}, delimitazione non valida.") from exc
            rows = split_rows()
        else:
            reader = csv.reader(handle, delimiter=delimiter, strict=True)
            rows = ((reader.line_num, row) for row in reader if row)
        first = next(rows, None)
        if first is None:
            raise ValidationError(f"Empty file: {path}" if language == "en" else f"File vuoto: {path}")
        header_number, names = first
        if plain_tsv:
            _check_tsv_fields(names, path, header_number, language, context)
        missing = sorted(required - set(names))
        if missing:
            columns = ", ".join(missing)
            raise ValidationError(f"{context}: missing columns in {path.name}: {columns}" if language == "en" else
                                  f"{context}: colonne mancanti in {path.name}: {columns}")
        if len(names) != len(set(names)) or any(not name for name in names):
            raise ValidationError(f"{context}: empty or duplicate column names in {path.name}." if language == "en" else
                                  f"{context}: colonne vuote o duplicate in {path.name}.")
        for number, row in rows:
            if plain_tsv:
                _check_tsv_fields(row, path, number, language, context)
            if len(row) != len(names):
                raise ValidationError(
                    f"{path.name}: row {number}, expected {len(names)} columns, found {len(row)}."
                    if language == "en" else
                    f"{path.name}: riga {number}, attese {len(names)} colonne, trovate {len(row)}.")
            yield number, dict(zip(names, row, strict=True))


def numeric_token(value: str) -> str:
    """Exclude Python-only separators and Unicode digits before int, float or Decimal parsing."""
    if "_" in value or not value.isascii():
        raise ValueError
    return value


def nonnegative_integer(value: str, path: Path, number: int, column: str, *,
                        positive=False, language: str = "it") -> int:
    try:
        # Ordinary positions and counts are already unsigned base-ten integers.
        # Keep Decimal for signs, exponents, padded values and very long tokens.
        if len(value) <= 18 and value.isascii() and value.isdigit():
            number_value = int(value)
            if positive and not number_value:
                raise ValueError
            return number_value
        parsed = Decimal(numeric_token(value))
        if (not parsed.is_finite() or not math.isfinite(float(parsed))
                or parsed != parsed.to_integral_value() or parsed < (1 if positive else 0)):
            raise ValueError
        return int(parsed)
    except (InvalidOperation, ValueError, OverflowError) as exc:
        if language == "en":
            condition = "positive" if positive else "non-negative"
            raise ValidationError(f"{path.name}: row {number}, {column} must be a {condition} integer.") from exc
        condition = "positivo" if positive else "non negativo"
        raise ValidationError(f"{path.name}: riga {number}, {column} deve essere un intero {condition}.") from exc


def locus_key(row: dict, path: Path, number: int, marker_type: str | None = None, *,
              language: str = "it") -> tuple:
    chromosome = row["chr"].strip()
    if not chromosome or any(char.isspace() for char in chromosome):
        raise ValidationError(f"{path.name}: row {number}, invalid chromosome." if language == "en" else
                              f"{path.name}: riga {number}, cromosoma non valido.")
    # Quotes remaining after decoding are literal data, not another layer of delimiters.
    if chromosome.startswith(("'", '"')) or chromosome.endswith(("'", '"')):
        raise ValidationError(f"{path.name}: row {number}, invalid quoting around the chromosome."
                              if language == "en" else
                              f"{path.name}: riga {number}, virgolette non valide attorno al cromosoma.")
    snp = marker_type == "SNP" or (marker_type is None and "pos" in row)
    positions = tuple(nonnegative_integer(row[name], path, number, name, positive=True, language=language)
                      for name in (("pos",) if snp else ("pos1", "pos2")))
    if len(positions) == 2 and positions[1] <= positions[0]:
        raise ValidationError(f"{path.name}: row {number}, pos2 must be greater than pos1." if language == "en" else
                              f"{path.name}: riga {number}, pos2 deve essere maggiore di pos1.")
    return chromosome, *positions


def _warning(path: Path, number: int, code: str, message: str) -> dict:
    return {"code": code, "path": str(path), "row": number, "message": message}


def detect_marker_type(path: Path, *, whitespace: bool = True, language: str = "it") -> str:
    columns = set(tabular_header(path, whitespace=whitespace, language=language))
    snp, dnp = "pos" in columns, {"pos1", "pos2"}.issubset(columns)
    if snp == dnp or "chr" not in columns:
        raise ValidationError(f"{path.name}: expected SNP chr/pos or DNP chr/pos1/pos2 coordinates."
                              if language == "en" else
                              f"{path.name}: attese coordinate SNP chr/pos oppure DNP chr/pos1/pos2.")
    return "SNP" if snp else "DNP"


def read_identity_events(row: dict, path: Path, number: int, marker: str, *, language="it") -> tuple:
    """Decode only explicit, marker-local evidence. GT=NA alone has many other causes."""
    raw = row.get("read_identity")
    if raw in (None, "NA", ""):
        return ()

    def invalid():
        message = ("invalid read identity decision or inconsistent counts" if language == "en" else
                   "decisione sull’identità delle letture non valida o conteggi incoerenti")
        raise ValidationError(f"{path.name} ({number}): {message} [read_identity].")

    key = locus_key(row, path, number, marker, language=language)
    first, last = key[1], key[-1]
    if first < 2 or last != first + (marker == "DNP"):
        invalid()
    events = []
    # At most three different decisions per position, including both flanks.
    if len(raw) > (last - first + 3) * 3 * 48:
        invalid()
    for entry in raw.split("|"):
        match = re.fullmatch(r"([1-9][0-9]{0,9}):(repeated_qname|missing_qname):(exclude_group|exclude_marker)", entry)
        if not match:
            invalid()
        position, reason, action = match.groups()
        event = int(position), reason, action
        if (not first - 1 <= event[0] <= last + 1 or event in events or
                (reason == "missing_qname" and action != "exclude_marker")):
            invalid()
        events.append(event)
    if any(action == "exclude_marker" for _, _, action in events):
        if (row.get("GT", "NA") != "NA" or row.get("total_count", "NA") not in {"0", "NA"} or
                any(row.get(field) != "0" for field in ("N_REF", "N_ALT", "N_Other"))):
            invalid()
    return tuple(events)


def require_count_input(path: Path, marker_type: str | None = None, *, cpi: bool = True,
                        contigs: set[str] | None = None, language: str = "it",
                        frequencies: FrequencyAlleles | None = None, identity_events: dict | None = None) -> list[dict]:
    if contigs is None:
        return _counts(path, cpi=cpi, marker_type=marker_type, language=language, frequencies=frequencies,
                       identity_events=identity_events)
    warnings, names = inspect_count_input(
        path, marker_type, cpi=cpi, language=language, frequencies=frequencies, identity_events=identity_events)
    contigs.update(name.strip() for name in names)
    return warnings


def inspect_count_input(path: Path, marker_type: str | None, *, cpi: bool,
                        language: str = "it", frequencies: FrequencyAlleles | None = None,
                        identity_events: dict | None = None) -> tuple[list[dict], set[str]]:
    """Also return original names so staging detects padding before normalizing aliases."""
    names = set()
    warnings = _counts(path, cpi=cpi, marker_type=marker_type, contigs=names, language=language,
                       frequencies=frequencies, identity_events=identity_events)
    return warnings, names


def _counts(path: Path, *, cpi: bool, marker_type: str | None = None,
            contigs: set[str] | None = None, language: str = "it",
            frequencies: FrequencyAlleles | None = None, identity_events: dict | None = None) -> list[dict]:
    seen = set()
    warnings = []
    detected = detect_marker_type(path, language=language)
    if marker_type is not None and marker_type != detected:
        raise ValidationError(f"{path.name}: expected {marker_type}, found {detected}." if language == "en" else
                              f"{path.name}: atteso {marker_type}, trovato {detected}.")
    marker_type = detected
    allele_length = 1 if marker_type == "SNP" else 2
    coordinates = {"chr", "pos"} if marker_type == "SNP" else {"chr", "pos1", "pos2"}
    # A panel selects sites and cannot establish which alleles a table counted.
    required = coordinates | _ALLELIC_COUNTS
    if cpi:
        required.add("total_count")
    module = "CPI" if cpi else ("Contamination" if language == "en" else "Contaminazione")
    context = f"Invalid {module} input" if language == "en" else f"Input {module} non compatibile"
    for number, row in table_rows(path, required, context, whitespace=cpi, language=language, plain_tsv=not cpi):
        key = locus_key(row, path, number, language=language)
        if contigs is not None:
            contigs.add(row["chr"])
        identity = (prefix_alias(key[0]), *key[1:]) if cpi else key
        if identity in seen:
            raise ValidationError(f"{path.name}: row {number}, duplicate coordinates: {key}." if language == "en" else
                                  f"{path.name}: riga {number}, coordinate duplicate: {key}.")
        seen.add(identity)
        if "read_identity" in row:
            events = read_identity_events(row, path, number, marker_type, language=language)
            if events and identity_events is not None:
                identity_events[key] = events
        counts = [nonnegative_integer(row[name], path, number, name, language=language)
                  for name in ("N_REF", "N_ALT", "N_Other")]
        if "total_count" in row:
            # The relationship to N_Other is scientific provenance, not a
            # repair rule: preserve supplied totals rather than recomputing.
            # Native DNPcall outer-joins every panel locus after filling primary
            # counts: a zero-coverage locus legitimately retains total_count=NA.
            # Preserve this absence; never synthesize a total or missing counts.
            missing_zero_total = row["total_count"].strip() == "NA" and not any(counts)
            total = None if missing_zero_total else nonnegative_integer(
                row["total_count"], path, number, "total_count", language=language)
            if total is not None and total != sum(counts):
                if cpi:
                    raise LocalizedValidationError(
                        "input.total_count_mismatch", language,
                        it=f"{path.name}: riga {number}, total_count diverso da N_REF + N_ALT + N_Other.",
                        en=f"{path.name}: row {number}, total_count differs from N_REF + N_ALT + N_Other.")
                warnings.append(_warning(path, number, "input.total_count_mismatch",
                    "total_count differs from N_REF + N_ALT + N_Other; supplied values are preserved."))
        for name in ("REF", "ALT"):
            allele = row[name]
            if len(allele) != allele_length or any(base not in "ACGTacgt" for base in allele):
                size_it, size_en = ("una base", "one base") if allele_length == 1 else ("due basi", "two bases")
                raise ValidationError(
                    f"{path.name}: row {number}, invalid {name} for {marker_type}. "
                    f"Enter one allele with {size_en} (A/C/G/T)." if language == "en" else
                    f"{path.name}: riga {number}, {name} non valido per marcatori {marker_type}. "
                    f"Indicare un solo allele di {size_it} (A/C/G/T).")
        if row["REF"].upper() == row["ALT"].upper():
            raise ValidationError(f"{path.name}: row {number}, REF and ALT must be distinct." if language == "en" else
                                  f"{path.name}: riga {number}, REF e ALT devono essere distinti.")
        if frequencies is not None:
            frequencies.check(identity, row["REF"], row["ALT"], path, number)
        if "ratio_REF_ALT" in row:
            raw = row["ratio_REF_ALT"].strip()
            if raw in {"NA", "NaN", ""}:
                if counts[0] + counts[1] > 0:
                    warnings.append(_warning(path, number, "input.missing_ratio",
                        "Supplied ratio_REF_ALT is missing despite REF/ALT reads; analyses use the observed counts."))
                continue
            try:
                ratio = float(numeric_token(raw))
                if not math.isfinite(ratio) or not 0 <= ratio <= 1:
                    raise ValueError
            except ValueError as exc:
                raise ValidationError(
                    f"{path.name}: row {number}, ratio_REF_ALT must be finite and between 0 and 1."
                    if language == "en" else
                    f"{path.name}: riga {number}, ratio_REF_ALT deve essere finito tra 0 e 1.") from exc
            if counts[0] + counts[1] and not math.isclose(
                    ratio, counts[0] / (counts[0] + counts[1]), rel_tol=0, abs_tol=1e-6):
                warnings.append(_warning(path, number, "input.ratio_mismatch",
                    "Supplied ratio_REF_ALT differs from counts; analyses use the observed counts."))
    return warnings


def require_dnp_input(path: Path) -> list[dict]:
    """Check imported CPI/DNP count tables; never repair or deduplicate data."""
    return _counts(path, cpi=True, marker_type="DNP")


class FrequencyRow(NamedTuple):
    number: int
    fields: dict[str, str]
    total: Decimal
    delta: Decimal
    warnings: list[dict]

    @property
    def outside_tolerance(self) -> bool:
        # abs(Decimal) can silently round to the caller's context precision.
        return self.delta.copy_abs() > _FREQUENCY_TOLERANCE


def _frequency_difference(ref: Decimal, alt: Decimal, path: Path, number: int, language: str):
    # Both inputs are in (0, 1]. Keep all supplied decimal places and one
    # integer digit. Bound expansion of exponents and never silently round.
    with localcontext() as ctx:
        ctx.traps[Inexact] = True
        places = -min(ref.as_tuple().exponent, alt.as_tuple().exponent)
        ctx.prec = max(28, min(places + 1, csv.field_size_limit() + 1))
        try:
            total = ref + alt
            return total, total - 1
        except DecimalException as exc:
            raise ValidationError(f"{path.name}: row {number}, cannot represent the exact difference."
                                  if language == "en" else
                                  f"{path.name}: riga {number}, impossibile rappresentare lo scarto esatto.") from exc


def _check_tsv_fields(fields, path: Path, number: int, language: str, context: str) -> None:
    # Contamination and CPI frequencies use unquoted TSV. Delimiters inside a decoded
    # field would silently change row/column boundaries in read.table.
    if any(_UNSAFE_TSV_FIELD.search(field) for field in fields):
        raise ValidationError(
            f"{path.name}: row {number}, TSV fields cannot contain tabs, line breaks or NUL."
            if language == "en" else
            f"{path.name}: riga {number}, i campi TSV non possono contenere "
            "tabulazioni, ritorni a capo o NUL.")

    if len(fields) == 1 and " " in fields[0]:
        raise ValidationError(
            f"{context}. {path.name}: row {number}, separate columns with tabs."
            if language == "en" else
            f"{context}. {path.name}: riga {number}, separare le colonne con tabulazioni.")


def has_tsv_quotes(source: Path) -> bool:
    # The unquoted R readers would treat delimiters as literal text.
    with source.open("rb") as handle:
        return any(b'"' in chunk for chunk in iter(lambda: handle.read(128 * 1024), b""))


def write_native_table(source: Path, target: Path, changes: dict[str, str], *, whitespace: bool = False,
                       header_changes: dict[str, str] | None = None):
    """Preserve cell values except for declared chromosome aliases."""
    with target.open("x", encoding="utf-8", newline="") as out:
        # CPI count tables alone use R's whitespace separator and need quoting for embedded spaces.
        writer = csv.writer(out, delimiter="\t", lineterminator="\n",
                            quotechar='"' if whitespace else None,
                            quoting=csv.QUOTE_ALL if whitespace else csv.QUOTE_NONE)
        rows = table_rows(source, {"chr"}, "NewPat", whitespace=whitespace, plain_tsv=not whitespace)
        header_written = False
        for _, row in rows:
            if not header_written:
                writer.writerow([header_changes.get(name, name) for name in row] if header_changes else row.keys())
                header_written = True
            row["chr"] = changes.get(row["chr"], row["chr"])
            writer.writerow(row.values())
        if not header_written:
            # Empty contamination tables represent a sample with no sites.
            writer.writerow(tabular_header(source, whitespace=whitespace))


def _allele_columns(fields, path: Path, language: str) -> dict[str, str]:
    # Old frequency tables omit *both* columns. Never silently treat a partial
    # pair or two spellings of the same column as unrelated annotations.
    names = [(field.strip().upper(), field) for field in fields if field.strip().upper() in ("REF", "ALT")]
    columns = dict(names)
    if names and (len(names) != 2 or len(columns) != 2):
        raise LocalizedValidationError(
            "input.frequency_allele_columns", language,
            it=f"{path.name}: nelle frequenze indicare una sola colonna REF e una ALT oppure ometterle entrambe.",
            en=f"{path.name}: supply exactly one REF and one ALT column in the frequencies or omit both.")
    return columns


class FrequencyAlleles:
    """One validated population table, keyed like the CPI joins. Local to an input check."""

    def __init__(self, path: Path, marker: str, *, language: str = "it"):
        self.path = path
        self.language = language
        self.contigs: set[str] = set()
        self.header_changes: dict[str, str] = {}
        self.loci: dict[tuple, tuple[str, str, int]] = {}
        self.warnings = require_population_frequencies(
            path, marker, contigs=self.contigs, language=language, alleles=self)

    def check(self, key: tuple, ref: str, alt: str, source: Path, row: int | None = None):
        expected = self.loci.get(key)
        if expected is None or expected[:2] == (ref.upper(), alt.upper()):
            return
        locus = f"{key[0]}:" + "-".join(map(str, key[1:]))
        detail = f"{locus} ({ref}/{alt} ≠ {expected[0]}/{expected[1]})"
        it = f"{source.name}, riga {row}" if row else source.name
        en = f"{source.name}, row {row}" if row else source.name
        raise LocalizedValidationError(
            "input.frequency_allele_mismatch", self.language,
            it=f"{it}: alleli REF/ALT discordanti dalle frequenze di popolazione "
               f"({self.path.name}, riga {expected[2]}) per {detail}.",
            en=f"{en}: alleles differ from population frequencies "
               f"({self.path.name}, row {expected[2]}) for {detail}.")

    def check_panel(self, source: Path, records):
        if not self.loci:
            return
        for record in records:
            if record.reference:
                positions = ((record.position,) if hasattr(record, "position")
                             else (record.pos1, record.pos2))
                self.check((prefix_alias(record.chromosome), *positions),
                           record.reference, record.alternative, source)


def population_frequency_rows(path: Path, marker_type: str | None = None, *,
                              contigs: set[str] | None = None, language: str = "it",
                              alleles: FrequencyAlleles | None = None):
    """Stream validated source decimals for both the engine and desktop review."""
    seen = set()
    detected = detect_marker_type(path, whitespace=False, language=language)
    if marker_type is not None and detected != marker_type:
        raise ValidationError(f"{path.name}: {detected} frequencies are incompatible with {marker_type}."
                              if language == "en" else
                              f"{path.name}: frequenze {detected} incompatibili con {marker_type}.")
    coordinates = {"chr", "pos"} if detected == "SNP" else {"chr", "pos1", "pos2"}
    context = "Invalid population frequencies" if language == "en" else "Frequenze di popolazione non compatibili"
    columns = None
    for number, row in table_rows(path, coordinates | {"Ref_f.pop", "Alt_f.pop"}, context,
                                  language=language, plain_tsv=True):
        key = locus_key(row, path, number, language=language)
        if contigs is not None:
            contigs.add(row["chr"])
        identity = (prefix_alias(key[0]), *key[1:])
        if identity in seen:
            raise ValidationError(f"{path.name}: row {number}, duplicate frequency coordinates: {key}."
                                  if language == "en" else
                                  f"{path.name}: riga {number}, coordinate duplicate nelle frequenze: {key}.")
        seen.add(identity)
        if columns is None:
            columns = _allele_columns(row, path, language)
            if alleles is not None:
                alleles.header_changes = {raw: name for name, raw in columns.items() if raw != name}
        if columns:
            ref, alt = (row[columns[name]].upper() for name in ("REF", "ALT"))
            size = 1 if detected == "SNP" else 2
            if ref == alt or len(ref) != size or len(alt) != size or set(ref + alt) - set("ACGT"):
                raise LocalizedValidationError(
                    "input.frequency_alleles", language,
                    it=f"{path.name}: riga {number}, le frequenze richiedono alleli REF e ALT "
                       f"distinti e validi per {detected} (A/C/G/T).",
                    en=f"{path.name}: row {number}, frequencies require distinct valid "
                       f"{detected} REF and ALT alleles (A/C/G/T).")
            if alleles is not None:
                alleles.loci[identity] = (ref, alt, number)
        warnings = []
        values = []
        for column in ("Ref_f.pop", "Alt_f.pop"):
            try:
                # This decimal-comma mode is part of the native CPI interface.
                token = numeric_token(row[column]).replace(",", ".")
                value = Decimal(token)
                if not value.is_finite() or not 0 < value <= 1:
                    raise ValueError
                # Only this diagnostic concerns the numeric range of the R input.
                if float(token) == 0:
                    warning = _warning(path, number, "input.frequency_below_numeric_range",
                                       f"{key}: {column}={row[column]} is a positive frequency below the numeric range. "
                                       "CPI contributions requiring this frequency are excluded.")
                    warnings.append({**warning, "column": column, "value": row[column]})
            except (ValueError, InvalidOperation) as exc:
                raise ValidationError(
                    f"{path.name}: row {number}, {column} must be finite, greater than 0 and at most 1."
                    if language == "en" else
                    f"{path.name}: riga {number}, {column} deve essere finita tra 0 e 1.") from exc
            values.append(value)
        total, delta = _frequency_difference(*values, path, number, language)
        yield FrequencyRow(number, row, total, delta, warnings)
    if not seen:
        raise ValidationError(f"Population frequencies contain no loci: {path.name}" if language == "en" else
                              f"Frequenze di popolazione senza loci: {path.name}")


def require_population_frequencies(path: Path, marker_type: str | None = None, *,
                                   contigs: set[str] | None = None, language: str = "it",
                                   alleles: FrequencyAlleles | None = None) -> list[dict]:
    warnings = []
    for entry in population_frequency_rows(path, marker_type, contigs=contigs, language=language, alleles=alleles):
        warnings.extend(entry.warnings)
        if entry.outside_tolerance:
            warnings.append(_warning(path, entry.number, "input.frequency_sum",
                "REF and ALT frequencies do not sum to one; their interpretation requires domain review."))
    return warnings


def input_read_identity(request: dict):
    """Reuse the decisions collected during validation, before R filtered any rows."""
    validation = Path(request["work_dir"]) / "input-validation.json"
    if not validation.is_file():
        return ()
    return json.loads(validation.read_bytes()).get("read_identity", ())


def write_input_report(work_dir: Path, workflow: str, warnings: list[dict], *,
                       normalized=None, population: Path | None = None, reference_check=None,
                       identities: dict | None = None) -> None:
    """Record warnings and normalization provenance without changing source data."""
    copies = []
    for original, prepared in normalized or []:
        values = {"source": str(original), "prepared": str(prepared)}
        for label, path in (("source_sha256", original), ("prepared_sha256", prepared)):
            with path.open("rb") as handle:
                values[label] = hashlib.file_digest(handle, "sha256").hexdigest()
        copies.append(values)
    report = {"schema_version": 1, "workflow": workflow, "status": "validated",
              "warnings": warnings, "normalizations": copies}
    # Persist only observed events. Never scan a BAM or a count table again for reporting.
    if identities and any(identities.values()):
        report["read_identity"] = [
            [source, key[0], key[1], key[-1], position, reason, action]
            for source, loci in identities.items() for key, events in loci.items()
            for position, reason, action in events
        ]
    if reference_check is not None:
        report["reference_check"] = reference_check
    if population is not None:
        # CPI publication uses the original decimals after R has finished.
        with population.open("rb") as handle:
            report["population_sha256"] = hashlib.file_digest(handle, "sha256").hexdigest()
    destination = work_dir / "input-validation.json"
    with destination.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    for warning in warnings:
        print(f"NewPat input warning [{warning['code']}]: {Path(warning['path']).name}, "
              f"row {warning['row']}: {warning['message']}", flush=True)


def require_file(path: Path, label: str, *, language: str = "it") -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise ValidationError(f"{label} not found: {resolved}" if language == "en" else
                              f"{label} non trovato: {resolved}")
    return resolved


def require_directory(path: Path, label: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_dir():
        raise ValidationError(f"{label} non trovata: {resolved}")
    return resolved


def require_sidecar(path: Path, suffix: str, label: str) -> Path:
    sidecar = Path(f"{path}{suffix}")
    if not sidecar.is_file():
        raise ValidationError(f"{label} non trovato: {sidecar}")
    return sidecar


def tabular_header(path: Path, *, whitespace: bool = False, language: str = "it") -> list[str]:
    with input_text(path, language=language) as handle:
        first_line = handle.readline()
    if not first_line:
        raise ValidationError(f"Empty file: {path}" if language == "en" else f"File vuoto: {path}")
    if whitespace:
        return [part.strip('\"\'') for part in first_line.split()]
    try:
        return next(csv.reader([first_line.rstrip("\r\n")], delimiter="\t", strict=True))
    except csv.Error as exc:
        raise ValidationError(f"{path.name}: invalid table header ({exc})." if language == "en" else
                              f"{path.name}: intestazione tabulare non valida ({exc}).") from exc


def require_columns(
    path: Path, required: set[str], context: str, *, whitespace: bool = False
) -> None:
    header = tabular_header(path, whitespace=whitespace)
    current = set(header)
    missing = sorted(required - current)
    if missing:
        raise ValidationError(
            f"{context}: colonne mancanti in {path.name}: {', '.join(missing)}"
        )
    if len(header) != len(current) or any(not name for name in header):
        raise ValidationError(f"{context}: colonne vuote o duplicate in {path.name}.")


def require_contamination_input(path: Path) -> list[dict]:
    return _counts(path, cpi=False)


_SAM_QNAME = re.compile(r"[!-?A-~]{1,254}")


# Common rows are checked in one pass. In compact mpileup a signed length,
# start mark with mapping quality or end mark is part of the same observation.
_PILEUP_BASES = re.compile(r"[.,ACGTNacgtn*<>]+")
_PILEUP_TOKEN = re.compile(r"(?:\^[!-~])?(?:[.,ACGTacgt](?:[+-][0-9]+)*|[Nn*<>])\$?")
_PHRED = re.compile(r"[!-~]+")


def _pileup_depth(bases: str) -> int:
    if _PILEUP_BASES.fullmatch(bases):
        return len(bases)
    offset = count = 0
    while offset < len(bases):
        token = _PILEUP_TOKEN.match(bases, offset)
        if token is None:
            return -1
        offset = token.end()
        count += 1
    return count


def _require_pileup_observations(path: Path, number: int, bases: str, qualities: str, depth: int) -> None:
    if depth == 0:
        if bases in {"", "*"} and qualities in {"", "*"}:
            return
        raise ValidationError(f"{path.name}: riga {number}, basi o qualità presenti con profondità zero.")
    if len(qualities) != depth:
        raise ValidationError(f"{path.name}: riga {number}, attese {depth} qualità per le basi "
                              f"ma trovate {len(qualities)}. Verificare il formato del pileup.")
    if not _PHRED.fullmatch(qualities):
        raise ValidationError(f"{path.name}: riga {number}, qualità non valide.")
    if _pileup_depth(bases) != depth:
        raise ValidationError(f"{path.name}: riga {number}, basi non coerenti con la profondità. "
                              "Verificare il formato del pileup e le opzioni per gli indel.")


def _require_pileup_qnames(path: Path, number: int, field: str, depth: int) -> None:
    if depth == 0:
        if field in {"", "*"}:
            return
        reason = "QNAME presenti con profondità zero"
    else:
        names = field.split(",")
        if len(names) != depth:
            reason = f"attesi {depth} QNAME, trovati {len(names)}"
        elif any(name == "*" or not _SAM_QNAME.fullmatch(name) for name in names):
            reason = "QNAME mancante o non valido"
        else:
            return
    raise ValidationError(
        f"{path.name}: riga {number}, {reason}. SNPcall richiede un identificativo per ogni "
        "osservazione. Fornire un pileup distinto per ciascun campione, generato con --output-QNAME."
    )


def require_snp_pileup(path: Path, *, allow_empty: bool = False, generated: bool = False,
                       contigs: set[str] | None = None) -> None:
    """Check a QNAME pileup whose field layout identifies a single sample.

    NewPat controls the column layout of its generated intermediates and allows
    them to be empty when the entire panel has zero coverage. Imported data
    also need template identifiers consistent with the number of observations.
    """
    expected_width = None
    positions: dict[str, set[int]] = {}
    with input_text(path) as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            fields = line.rstrip("\r\n").split("\t")
            width = len(fields)
            if expected_width is None:
                # samtools repeats the same fields (at least depth, bases and
                # qualities) for every BAM after three shared site columns.
                sample_fields = width - 3
                ambiguous = sample_fields >= 6 and any(
                    sample_fields % divisor == 0 for divisor in range(2, math.isqrt(sample_fields) + 1)
                )
                if width < 7 or ambiguous:
                    raise ValidationError(
                        f"{path.name}: riga {number}, trovate {width} colonne. "
                        "Il formato deve identificare un solo campione e avere almeno 7 colonne, con QNAME nella settima. "
                        "Fornire un file distinto per ciascun campione, generato da un solo BAM "
                        "con --output-QNAME senza campi extra."
                    )
                expected_width = width
            elif width != expected_width:
                raise ValidationError(
                    f"{path.name}: riga {number}, trovate {width} colonne invece di {expected_width}. "
                    "Usare lo stesso formato per tutte le righe e un file distinto per ciascun campione, "
                    "generato da un solo BAM con --output-QNAME senza campi extra."
                )
            try:
                depth = int(numeric_token(fields[3]))
                position = int(numeric_token(fields[1]))
                if not fields[0] or position < 1 or depth < 0:
                    raise ValueError
            except ValueError as exc:
                raise ValidationError(f"Pileup SNP: riga {number} non valida o intestazione presente.") from exc
            if contigs is not None:
                contigs.add(fields[0])
            if not generated:
                chrom = prefix_alias(fields[0])
                if chrom not in positions:
                    positions[chrom] = set()
                if position in positions[chrom]:
                    raise ValidationError(
                        f"{path.name}: riga {number}, posizione pileup duplicata {fields[0]}:{position}. "
                        "Fornire una sola riga per posizione."
                    )
                positions[chrom].add(position)
                _require_pileup_qnames(path, number, fields[6], depth)
                _require_pileup_observations(path, number, fields[4], fields[5], depth)
    if expected_width is None and not (allow_empty or generated):
        raise ValidationError(f"Pileup SNP vuoto: {path}")
