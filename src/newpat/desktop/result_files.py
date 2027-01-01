"""Bounded archive reads and step-scoped identities for recorded artifacts."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat

CPI_CURVE_NAME = re.compile(r"(?:_curve|_panel_[1-9][0-9]*)\.tsv\Z")
_MAX_JSON = 32 * 1024 * 1024


def is_prenatal_curve(descriptor: dict) -> bool:
    """Historical postnatal threshold files remain ordinary archived tables."""
    return (descriptor.get("module") == "cpi" and descriptor["kind"] == "table"
            and descriptor["canonical"] and bool(CPI_CURVE_NAME.search(descriptor["name"])))


def is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def scoped_path(root: Path, relative: str, *, file=False) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative:
        raise ValueError("Identificativo del risultato non valido.")
    parts = PurePosixPath(relative)
    if parts.is_absolute() or PureWindowsPath(relative).is_absolute() or ".." in parts.parts:
        raise ValueError("Il percorso del risultato deve appartenere all’esperimento.")
    current = root
    for component in parts.parts:
        current /= component
        if is_link(current):
            raise ValueError("I collegamenti esterni non sono consultabili come risultati.")
    if not current.resolve().is_relative_to(root):
        raise ValueError("Risultato esterno alla cartella dell’esperimento.")
    if file and (not current.exists() or not stat.S_ISREG(current.stat().st_mode)):
        raise ValueError("Il file del risultato non è disponibile.")
    return current


def read_result_json(path: Path, max_bytes=_MAX_JSON, *, parse_float=float, expected_sha256=None) -> dict:
    if path.stat().st_size > max_bytes:
        raise ValueError("Il documento dei risultati supera il limite di lettura.")
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("Il documento dei risultati supera il limite di lettura.")
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Il documento dei risultati è cambiato dopo la verifica dell’esperimento.")
    try:
        value = json.loads(raw.decode("utf-8-sig"), parse_float=parse_float)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("Il documento dei risultati non è leggibile.") from exc
    if not isinstance(value, dict):
        raise ValueError("Il documento dei risultati deve contenere un oggetto.")
    return value


def public_label(value):
    # An imported archive can use a host path as a display name. Only its filename
    # belongs on a portable report. Preserve names and the GUI's family separator.
    parts = []
    for label in str(value).split(" / "):
        windows = PureWindowsPath(label)
        # A family such as M:F or a panel such as A:Test is not a drive path.
        if (windows.drive and "/" in label) or "\\" in label:
            label = windows.name
        elif PurePosixPath(label).is_absolute() or label.startswith(("~/", "../", "./")):
            label = PurePosixPath(label).name
        parts.append(label)
    return " / ".join(parts)


def case_digest(run_id, group, source, entry, subject=None, reviews=None):
    """Use one selection identity in the result selector and both PDF formats."""
    summary = entry["summary"]
    row = entry.get("row", {})
    marker = group["marker"] or row.get("Marker_type") or ""
    step_id = source.get("step_id") or entry.get("step_id")
    if "caller_label" in entry:
        # The localized region label changes with the language. Bind the raw role.
        subject = [entry.get("sample_label") or source["name"], entry.get("region")]
    identity = [run_id, group["module"], marker, step_id, source["id"], entry.get("row_number"),
                entry.get("family_id"), entry.get("sample_id"), subject, row, summary.get("guide_band"),
                [(m["key"], m["value"]) for m in summary["metrics"]]]
    if entry.get("family_context"):
        identity.append(entry["family_context"])
    if "row" in entry and source.get("recorded_sha256") is not None:
        identity.append(source["recorded_sha256"])
    if summary.get("guide_note"):
        identity.append("unverified_cpi_guides")
    if reviews:
        identity.append(reviews)
    if audit := group.get("read_identity", {}).get(step_id):
        # Both PDF formats bind the producer's decision table at selection time.
        identity.append((audit["id"], audit.get("recorded_sha256")))
    if "dnp_frequency_usage" in entry:
        # Bind both PDF formats to the same per-family, per-panel evidence.
        identity.append(entry["dnp_frequency_usage"])
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def family_label(family, samples):
    if not family:
        return None
    ids = [family.get(role) for role in ("mother", "father", "child") if family.get(role)]
    return " / ".join(samples.get(s, {}).get("label", s) for s in ids) or family["id"]


def family_lookup(families, field):
    """Match the first recorded family within a step, even when aliases repeat in other steps."""
    lookup = {}
    for family in families:
        key = family[field]
        if isinstance(key, str):
            lookup.setdefault((family["step_id"], key), family)
    return lookup


def sample_aliases(index):
    aliases = {}
    for record in index.values():
        native, sample = record.get("native_name"), record.get("sample_id")
        if isinstance(native, str) and sample:
            aliases.setdefault((record.get("step_id"), native), sample)
    return aliases


PRIVATE_OUTPUT_DIRECTORIES = frozenset({"work", "inputs", "parallel", "__pycache__", "result-integrity", ".git"})


def index_artifacts(context, *, expected_outputs=None, families_only=False):
    """Keep family bindings independent of file browsing when restoring a draft."""
    index, families = {}, []
    seen_families = set()
    step_by_id = {s["id"]: s for s in context["steps"]}
    samples = {s["id"]: s for s in context["samples"]}
    parameters = context["parameters"]

    def actual_sample(sample, role=None):
        if not isinstance(sample, str):
            return None
        # Standalone CPI stores suffixes, even if a different sample's full ID
        # equals that suffix. Workflow bindings already contain complete IDs.
        if role and standalone is not None:
            prefix = parameters.get(role + "_prefix", role.title())
            if isinstance(prefix, str) and prefix + sample in samples:
                return prefix + sample
        return sample

    def visit(value, prefix, inherited, depth=0, field=None):
        if depth > 30:
            return
        if isinstance(value, list):
            for item in value:
                visit(item, prefix, inherited, depth + 1)
            return
        if not isinstance(value, dict):
            return
        info = dict(inherited)
        if isinstance(value.get("id"), str) and value["id"] in step_by_id and "workflow" in value:
            info.update(step_by_id[value["id"]])
            info["step_id"] = info.pop("id")
        if isinstance(value.get("sample"), str):
            info["sample_id"] = actual_sample(value["sample"])
        for key in ("native_name", "analysis", "cutoff"):
            if key in value:
                info[key] = value[key]
        family_key = "pair" if "native_pair" in value else "trio" if "native_trio" in value else None
        if family_key:
            info.update(family_id=value.get(family_key), native_family=value.get("native_" + family_key))
            family = {"id": info["family_id"], "native_id": info["native_family"],
                      "module": info.get("module"), "marker": info.get("marker"), "step_id": info.get("step_id")}
            for role in ("mother", "father", "child"):
                ref = value.get(role)
                if isinstance(ref, dict):
                    family[role] = actual_sample(ref.get("sample"), role)
            # Family fields are inserted in a fixed order. Deduplicate full records,
            # preserving the original order and distinct role assignments.
            if isinstance(family["id"], (list, dict)) or isinstance(family["native_id"], (list, dict)):
                if family not in families:
                    families.append(family)
            else:
                key = tuple(family.items())
                if key not in seen_families:
                    seen_families.add(key)
                    families.append(family)
        path = value.get("path")
        if not families_only and isinstance(path, str):
            relative = prefix + path
            # Keep the recorded names before resolving the current files.
            # A missing or linked subtree must not silently shrink a ZIP.
            if expected_outputs is not None and "sha256" in value and relative.startswith("output/"):
                parts = PurePosixPath(relative).parts
                if (not any(part.casefold() in PRIVATE_OUTPUT_DIRECTORIES for part in parts[:-1])
                        and not parts[-1].casefold().startswith("receipts.sqlite3")):
                    expected_outputs.add(relative)
            try:
                scoped_path(context["run"], relative)
            except ValueError:
                pass
            else:
                # Do not use presentation copies to overwrite canonical identity.
                if "/presentation/" not in relative:
                    record = {k: v for k, v in info.items() if k in {"module", "marker", "step_id", "sample_id", "family_id", "native_family", "native_name", "analysis", "cutoff"}}
                    support = value.get("prenatal_support")
                    if isinstance(support, dict):
                        threshold = support.get("median_fetal_reads")
                        if type(threshold) is int and threshold >= 0:
                            record["median_fetal_reads"] = threshold
                        used = support.get("paternal_used_at_median")
                        if type(used) is int and used >= 0:
                            record["paternal_used_at_median"] = used
                    if "sha256" in value:
                        # A malformed fingerprint is distinct from an old record without one.
                        record["recorded_sha256"] = value["sha256"] if isinstance(value["sha256"], str) else ""
                    if field == "read-identity":
                        record["is_read_identity"] = True
                    if field == "dnp_frequency_usage":
                        record[field] = {k: value[k] for k in ("count", "count_at_median") if k in value}
                    index[relative] = {**index.get(relative, {}), **record}
        for key, item in value.items():
            if key not in {"source", "request", "command", "script_sha256"}:
                visit(item, prefix, info, depth + 1, key)

    for document, prefix, standalone in context["documents"]:
        inherited = {} if standalone is None else {"module": standalone["module"], "marker": standalone["marker"], "step_id": standalone["id"]}
        visit(document, prefix, inherited)
    return index, families
