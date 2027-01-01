"""Offline defaults for autosomal calling and the two regional marker lists.

The selected files go through the ordinary input validators and read-only mounts.
A panel cutoff is a property of the supplied list, not a read threshold.
"""
from __future__ import annotations

import csv
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from newpat.errors import InputValidationError, ValidationError
from newpat_scientific.chromosomes import prefix_alias
from newpat_scientific.files import input_text, locus_key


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


def _saved_path_builds(paths):
    # The application can have moved since the experiment was created.
    packaged = {Path(row["path"]).parts[-5:]: row["build"] for row in marker_catalog()}
    for raw in paths:
        if isinstance(raw, str) and raw:
            path = Path(raw.replace("\\", "/"))
            build = packaged.get(path.parts[-5:]) or _filename_build(path)
            if build:
                yield build


def _saved_object(value):
    return value if isinstance(value, dict) else {}


def historical_table_panel_build(draft, parameters=None):
    """Previous lists are a hint, not proof of the assembly of imported counts."""
    if draft.get("caller") != "tables":
        return None
    detected = _saved_object(parameters).get("detected_panel_assembly") or draft.get("detected_panel_assembly")
    if isinstance(detected, str) and detected in _BUILDS:
        return detected
    # Archives without a saved detection can still identify the active lists
    # by their recorded names. Do not read files that may have changed.
    inputs = {}
    for marker in ("DNP", "SNP"):
        prefix = marker.lower() + "_"
        files = _saved_object(_saved_object(draft.get("resources")).get(marker))
        modules = _saved_object(draft.get("branches")).get(marker)
        inputs[prefix + "analyses"] = modules if isinstance(modules, list) else []
        for field in ("cpin_panel", "contamination_panel", "popfreq"):
            inputs[prefix + field] = files.get(field)
        cutoffs = files.get("cpi_cutoffs")
        if isinstance(cutoffs, list):
            inputs[prefix + "cpi_cutoffs"] = [(None, _saved_object(row).get("path")) for row in cutoffs]
    builds = set(_saved_path_builds(path for _, _, path in _selections(inputs, "tables")))
    if builds:
        return builds.pop() if len(builds) == 1 else None
    previous = _saved_object(draft.get("calling_source")).get("previous_panel_assembly")
    return previous if isinstance(previous, str) and previous in _BUILDS else None


def historical_calling_build(draft, language, parameters=None):
    """Recover only saved evidence. Never re-open paths from an older calling run."""

    reference = _saved_object(draft.get("reference_genome"))
    # A missing snapshot must not erase the receipted assembly. A conflicting
    # snapshot must not relabel the counts. Older experiments have only the draft.
    evidence = [reference.get("build")]
    for source in (draft, _saved_object(parameters)):
        evidence.append(source.get("custom_panel_assembly"))
        if source.get("caller") != "tables":
            evidence.append(source.get("detected_panel_assembly"))
    builds = {value for value in evidence if isinstance(value, str) and value in _BUILDS}
    resources = _saved_object(draft.get("resources"))
    paths = [_saved_object(resources.get(marker)).get("panel") for marker in ("DNP", "SNP")
             if draft.get("caller") in (marker.lower(), "both")]
    fetal = _saved_object(draft.get("fetal_sex"))
    if fetal.get("source") == "bam":
        panels = _saved_object(fetal.get("panels"))
        paths.extend(_saved_object(panels.get(role)).get("path") for role in ("x", "y"))
    builds.update(_saved_path_builds(paths))
    if len(builds) > 1:
        raise ValidationError("The original calling experiment records conflicting assemblies." if language == "en"
                              else "L’esperimento di calling originale indica assembly incompatibili.")
    return next(iter(builds), None)


def marker_digest(path, language):
    """Fingerprint a selected panel or frequency table without retaining its bytes."""
    try:
        if path.is_file():
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        pass
    if path.is_relative_to(_ROOT):
        raise ValidationError(f"The bundled file {path.name} is missing or has changed." if language == "en" else
                              f"Il file predefinito {path.name} manca o è stato modificato.")
    raise InputValidationError("input_unavailable",
                               f"Input unavailable. Check the file {path.name}." if language == "en" else
                               f"Input non disponibile. Controlla il file {path.name}.", filename=path.name)


def _coordinates(path, marker, *, limit=None, calling=False):
    """Project coordinates only. Format, alleles and duplicate conflicts are checked by the plan."""
    sites = set()
    keys = ("chr", "pos") if marker == "SNP" else ("chr", "pos1", "pos2")
    columns = range(len(keys))
    legacy = None
    with input_text(path) as stream:
        lines = (line for line in stream if line.strip())
        # DNPcall allows arbitrary whitespace, including tabs mixed with spaces.
        rows = ((line.split() for line in lines) if calling and marker == "DNP" else
                csv.reader(lines, delimiter="\t", strict=True))
        for number, row in enumerate(rows, 1):
            if len(row) == 1:
                row = row[0].split()
            if number == 1:
                names = [re.sub(r"[^a-z0-9]", "", field.lower()) for field in row]
                if all(key in names for key in keys):
                    columns = [names.index(key) for key in keys]
                    continue
                if marker == "SNP" and len(row) == 3:
                    if set(names) == {"pos", "ref", "alt"}:
                        legacy = names.index("pos")
                        continue
                    if ":" in row[0]:
                        legacy = 0
            if legacy is not None:
                chrom, pos = row[legacy].rsplit(":", 1)
                fields = {"chr": chrom, "pos": pos}
            else:
                fields = {key: row[index] for key, index in zip(keys, columns, strict=True)}
            chrom, *positions = locus_key(fields, path, number, marker)
            sites.add((prefix_alias(chrom), *positions))
            if limit is not None and len(sites) > limit:
                return None
    return frozenset(sites)


@lru_cache(maxsize=24)
def _preset_coordinates(path, marker, digest):
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        return None
    return _coordinates(path, marker)


def _coordinate_build(path, marker, catalog, digest, key):
    """Recognize only a complete, assembly-specific catalog list, never a subset."""
    copies = {row["build"] for row in catalog if row["marker"] == marker and row["sha256"] == digest}
    if copies:
        return copies.pop() if len(copies) == 1 else None
    candidates = [row for row in catalog if row["marker"] == marker and "loci" in row]
    if not candidates:
        return None
    try:
        # Bound by distinct sites, not lines. Identical duplicates and aliases
        # accepted by the ordinary validators do not change a list's assembly.
        sites = _coordinates(path, marker, limit=max(row["loci"] for row in candidates),
                             calling=key in {"panel", "x", "y"})
        if not sites:
            return None
        matches = {row["build"] for row in candidates if len(sites) == row["loci"] and
                   _preset_coordinates(Path(row["path"]), marker, row["sha256"]) == sites}
    except (OSError, ValidationError, ValueError, IndexError):
        # The ordinary input validator reports missing or malformed files.
        return None
    return matches.pop() if len(matches) == 1 else None


def check_marker_selection(inputs, reference, acknowledgement, language, *, custom_assembly=None, caller=None,
                           digests=None):
    """Compare explicit user declarations with recognizable lists and the selected FASTA."""
    en = language == "en"
    if custom_assembly is not None and (not isinstance(custom_assembly, str) or custom_assembly not in _BUILDS):
        raise ValidationError("Invalid custom list assembly." if en else "Assembly delle liste personalizzate non valido.")
    builds = {custom_assembly} if custom_assembly else set()
    catalog = {Path(row["path"]): row for row in marker_catalog()}
    panel_cutoffs = {}
    frequency_cutoffs = {}
    inspected = set()
    fingerprints = {}
    for marker, key, path in _selections(inputs, caller):
        if path is None:
            continue
        if path not in fingerprints:
            fingerprints[path] = marker_digest(path, language)
        if not path.is_relative_to(_ROOT):
            if marker in ("DNP", "SNP") and (marker, path) not in inspected:
                inspected.add((marker, path))
                content_build = _coordinate_build(path, marker, catalog.values(), fingerprints[path], key)
                builds.update(filter(None, (_filename_build(path), content_build)))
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
        if fingerprints[path] != row["sha256"]:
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
    if digests is not None:
        digests.update(fingerprints)
    if not builds:
        return None
    if len(builds) > 1:
        raise ValidationError("Use the same assembly for all marker lists and population frequencies." if en else
                              "Usa lo stesso assembly per tutte le liste e le frequenze di popolazione.")
    build = builds.pop()
    if reference and reference["build"] not in ("custom", build):
        expected = _BUILDS[build]
        raise ValidationError(
            f"Reference assembly mismatch. Select the {expected} FASTA for these lists or change the lists."
            if en else f"L’assembly del riferimento è incompatibile. Per queste liste seleziona il FASTA {expected} o cambia le liste.")
    return build
