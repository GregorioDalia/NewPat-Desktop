"""Read-only, paginated checks of the selected DNP population frequencies."""
from __future__ import annotations

import csv
from decimal import Decimal, DecimalException, Inexact, localcontext
import hashlib
from pathlib import Path

from newpat.errors import ValidationError
from newpat.experiments.tracking import input_stat_snapshot
from newpat_scientific.files import POPFREQ_COLUMNS, require_population_frequencies, table_rows


_PAGE_SIZE = 50
_TOLERANCE = Decimal("0.000001")


def _selected_table(draft, language):
    # The user can review an input before filling in family roles or accepting
    # a provisional preset. Never accept a separate path from the review action.
    try:
        modules = draft["branches"]["DNP"]
        raw = draft["resources"]["DNP"]["popfreq"]
        if (isinstance(modules, list) and any(m in ("cpi", "cpin") for m in modules)
                and isinstance(raw, str) and raw.strip() and not any(ord(c) < 32 for c in raw)
                and Path(raw.strip()).is_absolute()):
            path = Path(raw.strip()).resolve()
            if path.is_file():
                return path
    except (KeyError, TypeError, OSError, RuntimeError, ValueError):
        pass
    raise ValidationError("Select a DNP population frequency table for prenatal or postnatal CPI."
                          if language == "en" else
                          "Scegli una tabella di frequenze DNP per il CPI prenatale o postnatale.")


def _scan(path, language, mode, offset):
    # Keep the same input checks as the analysis. Its tolerance-based warnings
    # alone cannot identify rows affected by rounding of the source frequencies.
    require_population_frequencies(path, "DNP", language=language)
    counts = dict(all=0, different=0, above=0, outside=0)
    rows = []
    context = "Invalid population frequencies" if language == "en" else "Frequenze di popolazione non compatibili"
    with localcontext() as ctx:
        # Keep every decimal place, including scientific notation. Bound work
        # on extreme exponents and fail visibly rather than rounding a result.
        ctx.traps[Inexact] = True
        for line, row in table_rows(path, POPFREQ_COLUMNS, context, language=language):
            ref, alt = row["Ref_f.pop"], row["Alt_f.pop"]
            try:
                a, b = Decimal(ref.replace(",", ".")), Decimal(alt.replace(",", "."))
                places = -min(a.as_tuple().exponent, b.as_tuple().exponent)
                ctx.prec = max(28, min(places + 1, csv.field_size_limit() + 1))
                total = a + b
                delta = total - 1
            except DecimalException as exc:
                raise ValidationError(f"{path.name}: row {line}, cannot represent the exact difference."
                                      if language == "en" else
                                      f"{path.name}: riga {line}, impossibile rappresentare lo scarto esatto.") from exc
            flags = {"all": True, "different": delta != 0, "above": delta > 0, "outside": abs(delta) > _TOLERANCE}
            if flags[mode] and offset <= counts[mode] < offset + _PAGE_SIZE:
                rows.append({"line": line, "chr": row["chr"], "pos1": row["pos1"], "pos2": row["pos2"],
                             "ref": ref, "alt": alt, "sum": format(total, "f"),
                             "delta": format(delta, "+f") if delta else "0",
                             "direction": "above" if delta > 0 else "below" if delta < 0 else "equal"})
            for key, matched in flags.items():
                counts[key] += matched
    return {"name": path.name, "counts": counts, "rows": rows, "mode": mode, "offset": offset, "limit": _PAGE_SIZE}


def review_frequencies(draft, *, language, offset=0, mode="different", source_sha256=None):
    """Report exact decimal discrepancies, keeping one source across page/filter changes."""
    if type(offset) is not int or offset < 0 or mode not in ("all", "different", "above", "outside"):
        raise ValidationError("Invalid frequency review page." if language == "en" else
                              "Pagina di verifica delle frequenze non valida.")
    path = _selected_table(draft, language)
    try:
        initial = input_stat_snapshot(path.stat())
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if source_sha256 is None or digest == source_sha256:
            page = _scan(path, language, mode, offset)
            if initial == input_stat_snapshot(path.stat()):
                return {**page, "source_sha256": digest}
    except OSError as exc:
        raise ValidationError(f"Cannot read the DNP frequencies in {path.name}." if language == "en" else
                              f"Impossibile leggere le frequenze DNP in {path.name}.") from exc
    raise ValidationError("The frequency table changed. Reopen the review." if language == "en" else
                          "La tabella delle frequenze è cambiata. Riapri la verifica.")
