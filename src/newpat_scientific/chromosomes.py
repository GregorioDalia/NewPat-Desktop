"""Names of primary human chromosomes in the GRCh37 and GRCh38 assemblies."""
from __future__ import annotations

import re

_PRIMARY_NAMES = frozenset([*(str(number) for number in range(1, 23)), "X", "Y"])
_GRCH37_REFSEQ_VERSIONS = (10, 11, 11, 11, 9, 11, 13, 10, 11, 10, 9, 11,
                          10, 8, 9, 9, 10, 9, 9, 10, 8, 10, 10, 9)
_ACCESSIONS = {}
for number, version in enumerate(_GRCH37_REFSEQ_VERSIONS, 1):
    label = ("X" if number == 23 else "Y" if number == 24 else str(number))
    for increment in (0, 1):
        _ACCESSIONS[f"NC_{number:06d}.{version + increment}"] = label
        _ACCESSIONS[f"CM{662 + number:06d}.{1 + increment}"] = label


def prefix_alias(chromosome: str) -> str:
    """Compare chr1/1 through chrY/Y only. Accessions retain assembly identity."""
    label = re.sub(r"^chr", "", chromosome, flags=re.IGNORECASE).upper()
    return label if label in _PRIMARY_NAMES else chromosome


def primary_chromosome(chromosome: str) -> str | None:
    name = prefix_alias(chromosome)
    return name if name in _PRIMARY_NAMES else _ACCESSIONS.get(name.upper())


def chromosome_region(chromosome: str) -> str | None:
    name = primary_chromosome(chromosome)
    if name is None:
        return None
    return {"X": "x", "Y": "y"}.get(name, "autosomes")
