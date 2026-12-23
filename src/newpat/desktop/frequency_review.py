"""Read-only, paginated checks of the selected DNP population frequencies."""
from __future__ import annotations

import hashlib
from pathlib import Path

from newpat.errors import ValidationError
from newpat.experiments.tracking import input_stat_snapshot
from newpat_scientific.files import population_frequency_rows


_PAGE_SIZE = 50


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
    counts = dict(all=0, different=0, above=0, outside=0)
    rows = []
    for entry in population_frequency_rows(path, "DNP", language=language):
        row, delta = entry.fields, entry.delta
        flags = {"all": True, "different": delta != 0, "above": delta > 0,
                 "outside": entry.outside_tolerance}
        if flags[mode] and offset <= counts[mode] < offset + _PAGE_SIZE:
            rows.append({"line": entry.number, "chr": row["chr"], "pos1": row["pos1"], "pos2": row["pos2"],
                         "ref": row["Ref_f.pop"], "alt": row["Alt_f.pop"], "sum": format(entry.total, "f"),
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
