"""Review native count-table rows and prepare a private input for one downstream step."""
from __future__ import annotations

from bisect import bisect_right
import csv
from dataclasses import dataclass
import hashlib
from operator import itemgetter
import os
from pathlib import Path
import re
import shlex

from newpat_scientific.chromosomes import chromosome_region, prefix_alias
from newpat_scientific.errors import ValidationError
from newpat_scientific.files import locus_key, read_identity_events


def imported_table_ids(workflow, inputs):
    """Only these count tables actually contribute to the selected calculation."""
    if workflow == "fetal-sex":
        return {value for value in inputs.values() if isinstance(value, str)}
    if workflow == "contamination":
        references = inputs["samples"]
    elif workflow in {"cpi", "cpin"}:
        family_key = "pairs" if workflow == "cpi" else "trios"
        references = (ref for family in inputs[family_key] for role, ref in family.items() if role != "id")
    else:
        return set()
    return {ref["sample"] for ref in references if "step" not in ref}


def validate_review(review, marker, *, allow_empty=False):
    if (not isinstance(review, dict) or set(review) - {"reasons"} != {"source_sha256", "loci"}
            or not isinstance(review["source_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", review["source_sha256"])
            or not isinstance(review["loci"], list) or (not allow_empty and not review["loci"])):
        raise ValidationError("Invalid manual locus selection or count-table fingerprint.")
    if "reasons" in review:
        reasons = review["reasons"]
        if (not isinstance(reasons, list) or len(reasons) != len(review["loci"])
                or any(not isinstance(s, str) or not s.isprintable() or len(s) > 500 for s in reasons)):
            raise ValidationError("Provide at most 500 printable characters per exclusion reason.")
    keys = set()
    for locus in review["loci"]:
        if (not isinstance(locus, list) or len(locus) != (2 if marker == "SNP" else 3)
                or not isinstance(locus[0], str) or not locus[0] or not locus[0].isprintable()
                or any(c.isspace() for c in locus[0])
                or any(type(pos) is not int or pos < 1 for pos in locus[1:])
                or (marker == "DNP" and locus[2] <= locus[1])):
            raise ValidationError(f"Invalid {marker} coordinates in manual locus selection.")
        keys.add(tuple(locus))
    if len(keys) != len(review["loci"]):
        raise ValidationError("Duplicate coordinates in manual locus selection.")
    return keys


def exclusion_reasons(review):
    """Keep each optional explanation bound to its coordinates across edits and sorting."""
    loci = review.get("loci", [])
    reasons = review.get("reasons", [""] * len(loci))
    return {tuple(key): reason.strip() for key, reason in zip(loci, reasons, strict=True)}


def _family_key(key):
    return (prefix_alias(key[0]), *key[1:])


def _records(source, path, marker, *, digest, pending=None, resume=None):
    """Yield complete logical records. Header and blank records pass through unchanged on export."""
    number = 0

    def lines():
        nonlocal number
        for raw in source:
            number += 1
            if digest is not None:
                digest.update(raw)
            if pending is not None:
                pending.extend(raw)
            yield raw.decode("utf-8-sig" if number == 1 else "utf-8")

    try:
        source_lines = lines()
        for first in source_lines:
            if first.strip():
                break
            if pending is not None:
                yield None, None, number
        else:
            raise ValidationError(f"{path.name}: missing count-table header.")
        if "\t" in first:
            header = next(csv.reader([first], delimiter="\t", strict=True))
            rows = csv.reader(source_lines, delimiter="\t", strict=True)
        else:
            header = shlex.split(first)
            rows = (shlex.split(line) for line in source_lines)
        coordinates = {"pos"} if marker == "SNP" else {"pos1", "pos2"}
        if (not {"chr", "N_REF", "N_ALT", "N_Other", *coordinates}.issubset(header)
                or not all(header) or len(set(header)) != len(header)):
            raise ValidationError(f"{path.name}: expected a {marker} count table.")
        if pending is not None:
            yield None, None, number
        if resume is not None:
            number, position = resume
            source.seek(position)
        for fields in rows:
            if not fields or (len(fields) == 1 and not fields[0].strip()):
                if pending is not None:
                    yield None, None, number
                continue
            if len(fields) != len(header):
                raise ValidationError(f"{path.name}: incomplete count-table row {number}.")
            row = dict(zip(header, fields, strict=True))
            yield locus_key(row, path, number, marker), row, number
    except (csv.Error, ValueError) as exc:
        raise ValidationError(f"{path.name}: invalid count-table text at line {number}.") from exc


def _scan(path, marker, *, visit, output=None):
    """Always rehash the full source for selections and byte-preserving copies."""
    digest = hashlib.sha256()
    derived = hashlib.sha256()
    pending = bytearray() if output is not None else None
    total = kept = 0
    with path.open("rb") as source:
        for key, row, number in _records(source, path, marker, digest=digest, pending=pending):
            keep = key is None or visit(key, row, number)
            if key is not None:
                total += 1
                kept += int(keep)
            if output is not None:
                if keep:
                    output.write(pending)
                    derived.update(pending)
                pending.clear()
    return {"source_sha256": digest.hexdigest(), "total": total, "retained": kept,
            **({"filtered_sha256": derived.hexdigest()} if output is not None else {})}


@dataclass(frozen=True, slots=True)
class _ReviewIndex:
    sha256: str
    total: int
    matched: int
    # Matched rows, physical lines and byte offset after a complete logical row.
    checkpoints: tuple[tuple[int, int, int], ...]


_MAX_CHECKPOINTS = 1024
_INITIAL_STRIDE = 256


def _signature(stat):
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino


def _matches(key, row, needle):
    if not needle:
        return True
    location = f"{key[0]}:" + "-".join(str(pos) for pos in key[1:])
    return needle in location.casefold() or any(needle in row.get(k, "").casefold() for k in ("REF", "ALT"))


def review_page(path, marker, *, offset=0, limit=100, query="", indexes=None, language="en"):
    if (type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200
            or not isinstance(query, str) or len(query) > 1000):
        raise ValidationError("Invalid count-table page.")
    needle = query.strip().casefold()
    if marker == "DNP":
        # The desktop shows a typographic dash between the two positions.
        needle = re.sub(r"(?<=\d)–(?=\d+$)", "-", needle)
    rows, marks = [], []
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        cacheable = indexes is not None and opened.st_ino and opened.st_ctime_ns and source.seekable()
        cache_key = (path, _signature(opened), marker, needle)
        index = indexes.get(cache_key) if cacheable else None
        matched = total = 0
        stop = offset + limit
        resume = None
        if index is not None:
            stop = min(stop, index.matched)
            # Equal match counts can skip entire blocks that contain no search hits.
            block = bisect_right(index.checkpoints, offset, key=itemgetter(0))
            if block:
                matched, line, position = index.checkpoints[block - 1]
                resume = (line, position)
        digest = hashlib.sha256() if index is None else None
        stride = _INITIAL_STRIDE
        if index is None or offset < stop:
            for key, row, line in _records(source, path, marker, digest=digest, resume=resume):
                total += 1
                if _matches(key, row, needle):
                    if offset <= matched < stop:
                        rows.append({"locus": list(key), **{k: row[k] for k in
                                     ("REF", "ALT", "N_REF", "N_ALT", "N_Other", "total_count") if k in row}})
                    matched += 1
                    if index is not None and matched == stop:
                        break
                if cacheable and index is None and total % stride == 0:
                    marks.append((matched, line, source.tell()))
                    if len(marks) > _MAX_CHECKPOINTS:
                        del marks[::2]
                        stride *= 2
        named = path.stat()
        if (_signature(os.fstat(source.fileno())) != _signature(opened) or not os.path.samestat(opened, named)
                or (named.st_size, named.st_mtime_ns) != (opened.st_size, opened.st_mtime_ns)
                or (index is not None and len(rows) != max(0, stop - offset))):
            message = ("la tabella è cambiata. Ripeti la selezione dei loci." if language == "it"
                       else "the table has changed. Review the loci again.")
            raise ValidationError(f"{path.name}: {message}")
    if index is None:
        index = _ReviewIndex(digest.hexdigest(), total, matched, tuple(marks))
        if cacheable:
            indexes.put(cache_key, index)
    return {"source_sha256": index.sha256, "total": index.total, "retained": index.total,
            "rows": rows, "matched": index.matched, "offset": offset, "limit": limit}


def cpi_loci(step):
    if step["workflow"] not in {"cpi", "cpin"}:
        return set()
    reviews = step["parameters"].get("locus_reviews", {})
    field = "pairs" if step["workflow"] == "cpi" else "trios"
    # Keep historical batch receipts readable, but never execute one shared
    # selection for several families, even if a raw plan bypassed the wizard.
    if reviews and len(step["inputs"][field]) != 1:
        raise ValidationError("Manual exclusions require one CPI family per reviewed step.")
    selected = {}
    for review in reviews.values():
        for key, reason in exclusion_reasons(review).items():
            if selected.setdefault(_family_key(key), reason) != reason:
                raise ValidationError("Conflicting reasons for the same CPI locus.")
    return set(selected)


def cpi_table_selection(source, marker, previous, requested_review, previous_review):
    """Match the explicitly chosen CPI coordinates in each individual's original table."""
    selected = exclusion_reasons(previous)
    desired = {_family_key(key): reason for key, reason in exclusion_reasons(requested_review).items()}
    requested = set(desired) | {_family_key(key) for key in previous_review.get("loci", [])}
    matched = set()

    def compare(key, _row, _number):
        canonical = _family_key(key)
        if canonical in requested:
            if canonical in matched:
                raise ValidationError(f"{source.name}: ambiguous chromosome aliases at {key}.")
            matched.add(canonical)
            if canonical in desired:
                selected[key] = desired[canonical]
            else:
                selected.pop(key, None)
        return True

    info = _scan(source, marker, visit=compare)
    if previous and info["source_sha256"] != previous["source_sha256"]:
        raise ValidationError(f"{source.name}: the count table has changed.")
    ordered = sorted(selected)
    reasons = [selected[key] for key in ordered]
    return {"source_sha256": info["source_sha256"], "loci": [list(key) for key in ordered],
            **({"reasons": reasons} if any(reasons) else {})}


class EmptyFetalRegion(ValidationError):
    """A reviewed table can no longer support the fetal sex step."""


def filter_counts(source: Path, marker, review, *, destination: Path | None = None,
                  required_regions=(), family_loci=(), language="en", removed_identity=None):
    wanted = validate_review(review, marker, allow_empty=True)
    found, retained_regions = set(), set()
    duplicate = inconsistent_family = False

    def fail(it, en):
        raise ValidationError(f"{source.name}: " + (it if language == "it" else en))

    def retain(key, row, number):
        nonlocal duplicate, inconsistent_family
        if key in wanted:
            if key in found:
                duplicate = True
            found.add(key)
            # The downstream preparer only sees retained rows. Preserve both
            # decisions if the user also removed a caller-annotated marker.
            if "read_identity" in row:
                decisions = read_identity_events(row, source, number, marker, language=language)
                if removed_identity is not None and decisions:
                    removed_identity[key] = decisions
            return False
        if family_loci and (prefix_alias(key[0]), *key[1:]) in family_loci:
            inconsistent_family = True
        if required_regions:
            retained_regions.add(chromosome_region(key[0]))
        return True

    # Only remove files created by this invocation, including on an interrupted write.
    stream = destination.open("xb") if destination is not None else None
    try:
        try:
            info = _scan(source, marker, visit=retain, output=stream)
        finally:
            if stream is not None:
                stream.close()
        if info["source_sha256"] != review["source_sha256"]:
            fail("la tabella è cambiata. Ripeti la selezione dei loci.",
                 "the table has changed. Review the loci again.")
        if duplicate:
            fail("coordinate selezionate duplicate nella tabella.", "selected coordinates occur twice in the table.")
        if inconsistent_family:
            fail("un locus escluso dal CPI è ancora presente nella selezione di un familiare.",
                 "a locus excluded from the CPI is still present in a family member’s selection.")
        if found != wanted:
            fail("alcuni loci selezionati sono assenti.", "some selected loci are absent.")
        missing = [region for region in required_regions if region not in retained_regions]
        if missing:
            labels = ", ".join({"autosomes": "1–22", "x": "X", "y": "Y"}[r] for r in missing)
            message = (f"Sesso fetale non valutabile, nessun locus disponibile per {labels} dopo la selezione."
                       if language == "it" else
                       f"Fetal sex cannot be assessed, no loci remain for {labels} after selection.")
            raise EmptyFetalRegion(f"{source.name}: {message}")
        return {**info, "loci": review["loci"], **({"reasons": review["reasons"]} if "reasons" in review else {})}
    except BaseException:
        if stream is not None:
            destination.unlink(missing_ok=True)
        raise


def required_regions(step, sample_id):
    if step["workflow"] == "fetal-sex":
        role = next(role for role, sample in step["inputs"].items() if sample == sample_id)
        return ("autosomes", "x") if role == "dnp" else (role,)
    return ()
