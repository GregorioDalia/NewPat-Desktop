"""Use one literal autosome name for every R join in a CPI step."""
from __future__ import annotations

from pathlib import Path
import shutil

from newpat_scientific.chromosomes import chromosome_region, prefix_alias
from newpat_scientific.files import FrequencyAlleles, has_tsv_quotes, write_native_table


class CpiStaging:
    def __init__(self, counts: dict[str, set[str]], frequencies: FrequencyAlleles):
        self.header_changes = frequencies.header_changes
        # Prefer the spelling already present in all counts. If the family
        # mixes aliases, use chrN consistently regardless of sample order.
        names = {}
        self.contigs = set()
        for contigs in counts.values():
            for raw in contigs:
                name = raw.strip()
                if chromosome_region(name) != "autosomes":
                    self.contigs.add(name)
                    continue
                key = prefix_alias(name)
                if names.setdefault(key, name) != name:
                    names[key] = "chr" + key
        # A panel can still require frequencies after the last count row
        # for a chromosome was excluded. Keep the counts' spelling first.
        for raw in sorted(frequencies.contigs):
            name = raw.strip()
            if chromosome_region(name) == "autosomes":
                names.setdefault(prefix_alias(name), name)
        self.contigs.update(names.values())

        def changes(contigs):
            return {name: target for name in contigs
                    if (target := names.get(prefix_alias(name.strip()), name.strip())) != name}

        self.count_changes = {sample: changes(contigs) for sample, contigs in counts.items()}
        self.frequency_changes = changes(frequencies.contigs)

    def prepare(self, samples: dict[str, Path], staged: Path, population: Path, native_population: Path):
        normalized = []
        for name, source in samples.items():
            target = staged / name
            if changes := self.count_changes[name]:
                write_native_table(source, target, changes, whitespace=True)
                normalized.append((source, target))
            else:
                shutil.copy2(source, target)
        if self.frequency_changes or self.header_changes or has_tsv_quotes(population):
            write_native_table(population, native_population, self.frequency_changes,
                               header_changes=self.header_changes)
            normalized.append((population, native_population))
            population = native_population
        return population, normalized
