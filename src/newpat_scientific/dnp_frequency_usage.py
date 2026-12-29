"""DNP deviations for one verified prenatal curve or postnatal trio."""

from __future__ import annotations

from pathlib import Path

from newpat_scientific.errors import ValidationError
from newpat_scientific.files import FrequencyRow


class DnpFrequencyUsage:
    """Keep only contributors with a nonzero exact decimal deviation."""

    def __init__(self, frequencies: dict[tuple, FrequencyRow] | None):
        self.frequencies = frequencies
        self.sites = {}

    def add(self, site: dict, path: Path, line: int, key: tuple, fetal_reads: int | None = None) -> None:
        if self.frequencies is None:
            return
        entry = self.frequencies.get(key)
        if entry is None:
            raise ValidationError(f"{path.name}: no population frequency for contributing site at row {line}.")
        if entry.delta:
            if key in self.sites:
                raise ValidationError(f"{path.name}: duplicate contributing DNP at row {line}.")
            self.sites[key] = (site["chr"], entry, fetal_reads)

    def publish(self, path: Path, support: dict | None = None) -> dict | None:
        """Publish exact source tokens, with median membership for prenatal CPI.

        A qualifying HOM contributes at every iteration, but without an HET
        threshold sequence there is no curve and no CPI to attribute it to.
        """
        median = support["median_fetal_reads"] if support is not None else None
        if not self.sites or (support is not None and median is None):
            if path.is_symlink() or path.exists():
                raise ValidationError(f"{path.name}: unexpected frequency usage table.")
            return None
        header = "chr\tpos1\tpos2\tRef_f.pop\tAlt_f.pop\tFrequency_delta"
        lines = [header + ("\tUsed_at_median" if median is not None else "")]
        counts = {"count": len(self.sites)}
        if median is not None:
            counts["count_at_median"] = 0
        for (_, pos1, pos2), (chromosome, entry, reads) in self.sites.items():
            ref, alt = entry.fields["Ref_f.pop"], entry.fields["Alt_f.pop"]
            line = f"{chromosome}\t{pos1}\t{pos2}\t{ref}\t{alt}\t{entry.delta:+f}"
            if median is not None:
                used = reads is None or reads >= median
                counts["count_at_median"] += int(used)
                line += "\tTRUE" if used else "\tFALSE"
            lines.append(line)
        data = ("\n".join(lines) + "\n").encode("utf-8")
        # A second verification may read, but must never overwrite, an audit.
        try:
            with path.open("xb") as handle:
                handle.write(data)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                raise ValidationError(f"{path.name}: frequency usage differs from contributing sites.")
        return counts
