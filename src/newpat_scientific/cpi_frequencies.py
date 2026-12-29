"""Use the validated decimal frequencies, independent of R's table formatting."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from newpat_scientific.chromosomes import prefix_alias
from newpat_scientific.errors import ValidationError
from newpat_scientific.files import FrequencyRow, locus_key, population_frequency_rows


def frequency_key(row: dict, path: Path, number: int, marker: str) -> tuple:
    chromosome, *positions = locus_key(row, path, number, marker)
    return (prefix_alias(chromosome), *positions)


def frequency_index(request: dict) -> dict[tuple, FrequencyRow]:
    """Build one step-local lookup using the same aliases as the CPI joins."""
    path = Path(request["popfreq"])
    marker = request.get("marker_type", "DNP")
    frequencies = {
        frequency_key(entry.fields, path, entry.number, marker): entry
        for entry in population_frequency_rows(path, marker)
    }
    report = Path(request["work_dir"]) / "input-validation.json"
    if report.is_file():
        expected = json.loads(report.read_text(encoding="utf-8")).get("population_sha256")
        with path.open("rb") as handle:
            actual = hashlib.file_digest(handle, "sha256").hexdigest()
        if expected is not None and actual != expected:
            raise ValidationError("Population frequencies changed during the CPI calculation.")
    return frequencies
