"""Resolve postnatal CPI decisions from the source decimals, before archiving."""
from __future__ import annotations

import csv
from decimal import (
    Context, Decimal, Inexact, MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_CEILING, ROUND_FLOOR,
    localcontext,
)
import math
from pathlib import Path

from newpat_scientific.errors import ValidationError
from newpat_scientific.files import FrequencyRow


def _decision_values(numerator: Decimal, denominator: Decimal, limits: tuple):
    """Return a proven power of ten or separate the log from all decision limits.

    The decimal quotient and log10 are correctly rounded. Enclose each operation
    by its adjacent decimals, increasing precision if any boundary intersects
    the resulting interval. Only an exact division AND exact log prove equality.
    """
    for precision in (20, 40, 80, 160, 320, 640, 1280):
        with localcontext(Context(prec=precision, Emin=MIN_EMIN, Emax=MAX_EMAX)) as ctx:
            cpi = numerator / denominator
            log = cpi.log10()
            if not ctx.flags[Inexact]:
                return cpi, log
            low = cpi.next_minus().log10().next_minus()
            high = cpi.next_plus().log10().next_plus()
            if not any(low <= limit <= high for limit in limits):
                return cpi, log
    raise ValidationError("Insufficient decimal precision to resolve the postnatal CPI threshold.")


class PostnatalProduct:
    """Accumulate the original ratios while validating one trio's eligible loci."""

    def __init__(self, marker: str, settings: dict, frequencies: dict[tuple, FrequencyRow] | None):
        self.frequencies = frequencies
        self.mismatch = Decimal(str(settings[f"mismatch_probability_{marker.lower()}"]))
        # Sign is a decision criterion too, including for custom same-sign limits.
        self.limits = (Decimal(str(float(settings["log_cpi_lower"]))), Decimal(0),
                       Decimal(str(float(settings["log_cpi_upper"]))))
        self.factors = []
        self.down = Context(prec=24, rounding=ROUND_FLOOR, Emin=MIN_EMIN, Emax=MAX_EMAX)
        self.up = Context(prec=24, rounding=ROUND_CEILING, Emin=MIN_EMIN, Emax=MAX_EMAX)
        self.low = self.high = Decimal(1)

    def add(self, site: dict, path: Path, line: int, key: tuple) -> None:
        if self.frequencies is None:
            # Standalone validation of older exports may have no source table.
            return
        entry = self.frequencies.get(key)
        if entry is None:
            raise ValidationError(f"{path.name}: missing frequency at row {line}.")
        status = site["Paternity_status"]
        if status == "no_obligatory_allele":
            # Both frequencies matter, even when REF + ALT differs from 1.
            weight, denominator = Decimal(1), entry.total
        else:
            column = {"REF": "Ref_f.pop", "ALT": "Alt_f.pop"}.get(site["Required_paternal_allele"])
            transmission = site["Paternal_transmission"]
            valid = ("0",) if status == "mismatch" else ("0.5", "1")
            if not column or transmission not in valid:
                raise ValidationError(f"{path.name}: invalid paternal contribution at row {line}.")
            weight = self.mismatch if status == "mismatch" else Decimal(transmission)
            denominator = Decimal(entry.fields[column].replace(",", "."))
        if weight == denominator:
            return  # Unit factors cannot widen the interval or alter the exact product.
        self.factors.append((weight, denominator))
        # All operands are positive. Round outwards to keep the true product
        # inside a fixed-cost enclosure, even for long custom panels.
        self.low = self.down.divide(self.down.multiply(self.low, weight), denominator)
        self.high = self.up.divide(self.up.multiply(self.high, weight), denominator)

    def refinement(self, row: dict, sites: int) -> tuple[str, str] | None:
        if self.frequencies is None or not sites:
            return None
        refined = row.get("Log10_CPI_native", "NA") != "NA"
        try:
            native = float(row["Log10_CPI_native"] if refined else row["Log10_CPI"])
            if not math.isfinite(native):
                raise ValueError
        except ValueError as exc:
            raise ValidationError("Invalid native postnatal log10(CPI).") from exc
        estimate = Decimal(str(native))
        # Decimal.log10 always uses nearest-even, so widen by one decimal ulp.
        low = self.down.next_minus(self.down.log10(self.low))
        high = self.up.next_plus(self.up.log10(self.high))
        if (not refined and
                all((low > limit and estimate > limit) or (high < limit and estimate < limit)
                    for limit in self.limits)):
            return None
        # Only a potentially ambiguous comparison needs exact products.
        with localcontext(Context(prec=MAX_PREC, Emin=MIN_EMIN, Emax=MAX_EMAX)) as ctx:
            ctx.traps[Inexact] = True
            numerator = math.prod((w for w, _ in self.factors), start=Decimal(1))
            denominator = math.prod((f for _, f in self.factors), start=Decimal(1))
        cpi, log = _decision_values(numerator, denominator, self.limits)
        unchanged = all(log.compare(limit) == estimate.compare(limit) for limit in self.limits)
        if unchanged and not refined:
            return None
        # The existing scientific contract allows for serialization error.
        # A conflicting input must never be treated as an arithmetic refinement.
        if not math.isclose(native, float(log), abs_tol=2e-14 * sites, rel_tol=5e-14):
            raise ValidationError("Postnatal CPI differs from the original frequency factors.")
        published_cpi = format(cpi, "f") if 0 <= cpi.adjusted() < 20 else str(cpi)
        if refined:
            # A second pass must reproduce the published result without
            # rewriting the raw log or overwriting the native backup.
            if unchanged or row["Log10_CPI"] != str(log) or row["CPI"] != published_cpi:
                raise ValidationError("Inconsistent decimal postnatal CPI result.")
            return None
        if "Log10_CPI_native" in row:
            raise ValidationError("Missing decimal postnatal CPI refinement.")
        return published_cpi, str(log)


def publish_cpin_precision(request, summary: Path, rows, updates) -> None:
    """Preserve R's table and publish only verified changes of threshold position."""
    original = Path(request["work_dir"]) / ("native-" + summary.name)
    with original.open("xb") as backup:
        backup.write(summary.read_bytes())
    prepared = summary.with_name(".cpin-summary.tsv")
    with prepared.open("x", encoding="utf-8", newline="") as stream:
        first, _ = next(iter(rows.values()))
        writer = csv.DictWriter(stream, [*first, "Log10_CPI_native"], delimiter="\t", lineterminator="\n")
        writer.writeheader()
        for name, (row, _) in rows.items():
            published = dict(row, Log10_CPI_native="NA")
            if name in updates:
                published["Log10_CPI_native"] = row["Log10_CPI"]
                published["CPI"], published["Log10_CPI"] = updates[name]
            writer.writerow(published)
    prepared.replace(summary)
