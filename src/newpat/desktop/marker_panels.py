"""Offline defaults for autosomal calling and the two regional marker lists.

The selected files go through the ordinary input validators and read-only mounts.
A panel cutoff is a property of the supplied list, not a read threshold.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from newpat.errors import ValidationError


_ROOT = Path(__file__).resolve().with_name("panel_data")
_BUILDS = {"grch37": "GRCh37", "grch38": "GRCh38"}


def marker_catalog() -> list[dict]:
    """Expose absolute local paths only for the bundled marker resources."""
    rows = json.loads((_ROOT / "catalog.json").read_bytes())
    for row in rows:
        cutoff = "_" + row["cutoff"] if row["cutoff"] else ""
        name = f"{row['marker']}_{row['role']}{cutoff}.txt"
        row["path"] = str(_ROOT / _BUILDS[row["build"]] / name)
    return rows


def _selections(inputs):
    for marker in ("DNP", "SNP"):
        prefix = marker.lower() + "_"
        for key in ("panel", "contamination_panel", "cpin_panel", "popfreq"):
            yield marker, key, inputs.get(prefix + key)
        for _, path in inputs.get(prefix + "cpi_cutoffs") or ():
            yield marker, "cpi_cutoffs", path
    if regional := inputs.get("fetal_panels"):
        for role in ("x", "y"):
            choice = regional.get(role)
            if choice:
                yield choice["marker"], role, choice["path"]


def check_marker_selection(inputs, reference, acknowledgement, language):
    """Check selected presets independently of GUI state, including restored drafts."""
    en = language == "en"
    selected = [(marker, key, path) for marker, key, path in _selections(inputs)
                if path is not None and path.is_relative_to(_ROOT)]
    if not selected:
        return None
    catalog = {Path(row["path"]): row for row in marker_catalog()}
    builds = set()
    panel_cutoffs = {}
    frequency_cutoffs = {}
    for marker, key, path in selected:
        row = catalog.get(path)
        role = {"x": "x", "y": "y", "popfreq": "frequencies"}.get(key, "autosomes")
        if not row or row["marker"] != marker or row["role"] != role:
            raise ValidationError(f"Check the selected {marker} file: {path.name}." if en else
                                  f"Verifica il file selezionato per {marker}: {path.name}.")
        try:
            valid = hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"]
        except OSError:
            valid = False
        if not valid:
            raise ValidationError(f"The bundled file {path.name} is missing or has changed." if en else
                                  f"Il file predefinito {path.name} manca o è stato modificato.")
        builds.add(row["build"])
        if key in {"panel", "cpin_panel", "cpi_cutoffs"}:
            panel_cutoffs.setdefault(marker, set()).add(row["cutoff"])
        elif key == "popfreq":
            frequency_cutoffs[marker] = row["cutoff"]
        if row.get("frequency_warnings") and acknowledgement != row["sha256"]:
            raise ValidationError(
                "Check the DNP frequency warning in Analysis and confirm your choice or supply another table."
                if en else "Controlla l’avviso sulle frequenze DNP in Analisi e conferma la scelta o fornisci un’altra tabella.")
    for marker, cutoff in frequency_cutoffs.items():
        if panel_cutoffs.get(marker, set()) - {cutoff}:
            raise ValidationError(f"Choose {marker} frequencies matching the autosomal panel cutoff." if en else
                                  f"Scegli le frequenze {marker} del cutoff del pannello autosomico.")
    build = next(iter(builds))
    if len(builds) > 1 or (reference and reference["build"] not in ("custom", build)):
        raise ValidationError("Use the same assembly for all bundled panels, frequencies and the reference." if en else
                              "Usa la stessa assembly per tutti i pannelli predefiniti, le frequenze e il riferimento.")
    return build
