"""Use one literal autosome name for every R join in a CPI step."""
from __future__ import annotations

import csv
from pathlib import Path
import shutil

from newpat_scientific.chromosomes import chromosome_region, prefix_alias
from newpat_scientific.files import table_rows


class CpiStaging:
    def __init__(self, counts: dict[str, set[str]], frequencies: set[str]):
        # Prefer the spelling already present in all counts. If the family
        # mixes aliases, use chrN consistently regardless of sample order.
        names = {}
        self.contigs = set()
        for contigs in counts.values():
            for name in contigs:
                if chromosome_region(name) != "autosomes":
                    self.contigs.add(name)
                    continue
                key = prefix_alias(name)
                if names.setdefault(key, name) != name:
                    names[key] = "chr" + key
        self.contigs.update(names.values())

        def changes(contigs):
            return {name: target for name in contigs
                    if (target := names.get(prefix_alias(name.strip()))) and target != name}

        self.count_changes = {sample: changes(contigs) for sample, contigs in counts.items()}
        self.frequency_changes = changes(frequencies)

    def prepare(self, samples: dict[str, Path], staged: Path, population: Path, native_population: Path):
        normalized = []
        for name, source in samples.items():
            target = staged / name
            if changes := self.count_changes[name]:
                _write_table(source, target, changes, counts=True)
                normalized.append((source, target))
            else:
                shutil.copy2(source, target)
        if self.frequency_changes or _has_quotes(population):
            _write_table(population, native_population, self.frequency_changes, counts=False)
            normalized.append((population, native_population))
            population = native_population
        return population, normalized


def _has_quotes(source: Path) -> bool:
    # Even without aliases, quoted TSV needs decoding before R reads it
    # with quote="". Keep the original path for already plain tables.
    with source.open("rb") as handle:
        return any(b'"' in chunk for chunk in iter(lambda: handle.read(128 * 1024), b""))


def _write_table(source: Path, target: Path, changes: dict[str, str], *, counts: bool):
    # Reuse the validators' parsers and preserve all other fields as text.
    # read.table uses whitespace for counts, so quote fields containing spaces.
    with target.open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out, delimiter="\t", lineterminator="\n",
                            quotechar='"' if counts else None,
                            quoting=csv.QUOTE_ALL if counts else csv.QUOTE_NONE)
        for index, (_, row) in enumerate(table_rows(source, {"chr"}, "CPI", whitespace=counts)):
            if index == 0:
                writer.writerow(row.keys())
            row["chr"] = changes.get(row["chr"], row["chr"])
            writer.writerow(row.values())
