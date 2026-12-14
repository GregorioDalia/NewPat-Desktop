"""Offline defaults for autosomal calling and the two regional marker lists.

The selected files go through the ordinary input validators and read-only mounts.
A panel cutoff is a property of the supplied list, not a read threshold.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from newpat.errors import ValidationError
from newpat_scientific.chromosomes import prefix_alias
from newpat_scientific.files import input_text
from newpat_scientific.panels import read_position_panel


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


def _selections(inputs, caller):
    # Old drafts can retain paths for inactive branches. Only the files used
    # by this experiment supply evidence about its assembly.
    for marker in ("DNP", "SNP"):
        prefix = marker.lower() + "_"
        modules = inputs.get(prefix + "analyses", ())
        if caller in (None, marker.lower(), "both"):
            yield marker, "panel", inputs.get(prefix + "panel")
        for module in ("contamination", "cpin"):
            if caller is None or module in modules:
                key = module + "_panel"
                yield marker, key, inputs.get(prefix + key)
        if caller is None or "cpi" in modules or "cpin" in modules:
            yield marker, "popfreq", inputs.get(prefix + "popfreq")
        if caller is None or "cpi" in modules:
            for _, path in inputs.get(prefix + "cpi_cutoffs") or ():
                yield marker, "cpi_cutoffs", path
    if regional := inputs.get("fetal_panels"):
        for role in ("x", "y"):
            choice = regional.get(role)
            if choice:
                yield choice["marker"], role, choice["path"]


_BUILD_TOKEN = re.compile(r"(?<![a-z0-9])(grch37|grch38|hg19|hg38)(?![a-z0-9])", re.I)


def _filename_build(path):
    # A name such as hg19_to_hg38.tsv is ambiguous. Ignore directories and
    # numbers embedded in marker IDs, and never infer from "chr" prefixes.
    tokens = {"grch37" if token.lower() in {"grch37", "hg19"} else "grch38"
              for token in _BUILD_TOKEN.findall(path.name)}
    return tokens.pop() if len(tokens) == 1 else None


def _coordinates(path, marker):
    records = read_position_panel(path, marker)
    if marker == "SNP":
        return frozenset((prefix_alias(r.chromosome), r.position) for r in records)
    return frozenset((prefix_alias(r.chromosome), r.pos1, r.pos2) for r in records)


@lru_cache(maxsize=24)
def _preset_coordinates(path, marker, digest):
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        return None
    return _coordinates(path, marker)


def _coordinate_build(path, marker, catalog):
    """Recognize only a complete, assembly-specific catalog list, never a subset."""
    candidates = [row for row in catalog if row["marker"] == marker and "loci" in row]
    if not candidates or not path.is_file():
        return None
    limit = max(row["loci"] for row in candidates) + 1  # optional header
    try:
        # Keep the additional work bounded even for whole-genome lists.
        count = 0
        with input_text(path) as stream:
            for line in stream:
                if line.strip():
                    count += 1
                    if count > limit:
                        return None
        candidates = [row for row in candidates if row["loci"] in (count, count - 1)]
        if not candidates:
            return None
        sites = _coordinates(path, marker)
        matches = {row["build"] for row in candidates if len(sites) == row["loci"] and
                   _preset_coordinates(Path(row["path"]), marker, row["sha256"]) == sites}
    except (OSError, ValidationError):
        # The ordinary input validator reports missing or malformed files.
        return None
    return matches.pop() if len(matches) == 1 else None


def check_marker_selection(inputs, reference, acknowledgement, language, *, custom_assembly=None, caller=None):
    """Compare explicit user declarations with recognizable lists and the selected FASTA."""
    en = language == "en"
    if custom_assembly is not None and (not isinstance(custom_assembly, str) or custom_assembly not in _BUILDS):
        raise ValidationError("Invalid custom list assembly." if en else "Assembly delle liste personalizzate non valido.")
    builds = {custom_assembly} if custom_assembly else set()
    catalog = {Path(row["path"]): row for row in marker_catalog()}
    panel_cutoffs = {}
    frequency_cutoffs = {}
    inspected = set()
    for marker, key, path in _selections(inputs, caller):
        if path is None:
            continue
        if not path.is_relative_to(_ROOT):
            if key != "popfreq" and marker in ("DNP", "SNP") and (marker, path) not in inspected:
                inspected.add((marker, path))
                builds.update(filter(None, (_filename_build(path), _coordinate_build(path, marker, catalog.values()))))
                if len(builds) > 1:
                    raise ValidationError(
                        f"Assembly conflict for {path.name}. Check its filename, coordinates and declared assembly."
                        if en else f"Assembly incompatibili per {path.name}. Controlla il nome del file, le coordinate e l’assembly dichiarato.")
            continue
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
    if not builds:
        return None
    if len(builds) > 1:
        raise ValidationError("Use the same assembly for all marker lists and bundled frequencies." if en else
                              "Usa lo stesso assembly per tutte le liste e le frequenze predefinite.")
    build = builds.pop()
    if reference and reference["build"] not in ("custom", build):
        expected = _BUILDS[build]
        raise ValidationError(
            f"Reference assembly mismatch. Select the {expected} FASTA for these lists or change the lists."
            if en else f"L’assembly del riferimento è incompatibile. Per queste liste seleziona il FASTA {expected} o cambia le liste.")
    return build
