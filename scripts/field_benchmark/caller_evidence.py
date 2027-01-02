"""PERF-23 R. Check one-sample results locally. Only fixed aggregate counters leave the PC."""
import csv
from dataclasses import dataclass, field

import field_benchmark as bench
from field_benchmark import require


LEGACY = 1796
CURRENT = LEGACY | 2048  # SAM supplementary alignments
CONTROL = "filter-control"
PARAMETERS = dict(other_fraction_max=0.1, min_base_quality=13, min_mapping_quality=0,
                  max_depth=2147483647, mapping_quality_adjustment=0, baq=True,
                  redo_baq=False, count_overlaps=False, include_orphans=False)
_ZERO = dict(N_REF="0", N_ALT="0", N_Other="0", GT="NA", combined_bases="NA", combined_counts="NA",
             reads_discarded_for_indels="NA", ratio_reads_discarded_for_indels="NA")
# Native, uncovered rows. Reject residual counts, likelihoods or genotype at an excluded marker.
EMPTY = {"dnp": dict(_ZERO, total_count="NA", GL0="0", GL1="0", GL2="0"),
         "snp": dict(_ZERO, total_count="0", GL0="NA", GL1="NA", GL2="NA", ratio="NA")}
_LOCUS = {"dnp": {"chr", "pos1", "pos2", "REF", "ALT"}, "snp": {"chr", "pos", "REF", "ALT"}}
_AUDIT = {"sample", "chr", "pos1", "pos2", "position", "reason", "action"}


def filters(defaults, stage, arm, request):
    """Timed defaults have no overrides. Cross-controls change only the exclusion mask."""
    if defaults and stage != CONTROL:
        return (LEGACY if arm == "stable" else CURRENT), []
    mask = LEGACY if stage == CONTROL and arm == "candidate" else CURRENT
    args = []
    for kind in ("dnp", "snp"):
        if getattr(request, kind + "_panel"):
            args.extend(["--set", f"{kind}-call.excluded_flags={mask}"])
    return mask, args


def _rows(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t", strict=True)
        columns = reader.fieldnames or []
        require(set(columns) == fields and len(columns) == len(fields), "Colonne di risultato inattese.")
        for number, row in enumerate(reader, 2):
            require(None not in row and None not in row.values(), "Riga di risultato incompleta.")
            yield number, row


@dataclass
class Calls:
    values: dict = field(default_factory=dict)
    excluded: set = field(default_factory=set)
    partial: set = field(default_factory=set)
    missing: set = field(default_factory=set)
    repeated_positions: set = field(default_factory=set)
    missing_positions: set = field(default_factory=set)

    def counts(self):
        return dict(markers=len(self.values), excluded_markers=len(self.excluded),
                    partial_markers=len(self.partial), missing_names=len(self.missing),
                    repeated_positions=len(self.repeated_positions),
                    missing_only_positions=len(self.missing_positions - self.repeated_positions))


def _check_audit(path, artifacts, item, kind, events, calls):
    check = artifacts.get("read-identity-check") or {}
    require(type(check.get("schema_version")) is int and check["schema_version"] == 1
            and type(check.get("events")) is int and check["events"] == len(events),
            "Controllo delle identità assente o incompleto.")
    require(path.is_file() == bool(events) == ("read-identity" in artifacts), "Registro delle decisioni incoerente.")
    if events:
        for _, row in _rows(path, _AUDIT):
            event = (row["sample"], row["chr"], int(row["pos1"]), int(row["pos2"]),
                     int(row["position"]), row["reason"], row["action"])
            require(event in events, "Decisione assente, duplicata o riferita a un altro marker.")
            events.remove(event)
        require(not events, "Mancano decisioni nel registro.")
    warnings = [w for w in artifacts["quality_warnings"] if w["code"] == "output.read_identity"]
    require(len(warnings) == int(path.is_file()), "Avviso di identità incoerente.")
    if warnings:
        warning, = warnings
        require(warning["sample"] == item["sample"] and warning["marker"] == kind.upper()
                and all(type(warning[k]) is int and warning[k] == calls.counts()[k]
                        for k in ("excluded_markers", "partial_markers", "missing_names")),
                "Conteggi dell’avviso diversi dal registro.")


def read_calls(table, genotypes, audit, artifacts, item, kind, candidate):
    # versions.prepare adds the verified candidate's src directory for the isolated Windows client.
    from newpat_scientific.files import locus_key, read_identity_events

    native = item["native_name"] if kind == "dnp" else "sample_0001"
    genotype = "GT_" + native
    summary = {}
    for number, row in _rows(genotypes, _LOCUS[kind] | {genotype}):
        key = locus_key(row, genotypes, number, kind.upper())
        require(key not in summary, "Genotipo duplicato.")
        summary[key] = row
    calls = Calls()
    events = set()
    has_audit = "read-identity" in artifacts
    require(candidate or not has_audit, "Registro inatteso nella 0.9.100.")
    columns = _LOCUS[kind] | EMPTY[kind].keys()
    if has_audit:
        columns.add("read_identity")
    for number, row in _rows(table, columns):
        key = locus_key(row, table, number, kind.upper())
        require(key in summary and key[-1] == key[1] + (kind == "dnp"), "Marker mancante o duplicato.")
        expected = {k: row[k] for k in _LOCUS[kind]}
        require(summary.pop(key) == {**expected, genotype: row["GT"]}, "Genotipo diverso dalla tabella.")
        for position, reason, action in read_identity_events(row, table, number, kind.upper()):
            events.add((native, key[0], key[1], key[-1], position, reason, action))
            if reason == "missing_qname":
                calls.missing.add(key)
                calls.missing_positions.add((key[0], position))
            else:
                calls.repeated_positions.add((key[0], position))
            if action == "exclude_marker":
                require(all(row[k] == v for k, v in EMPTY[kind].items()), "Esclusione del marker incompleta.")
                calls.excluded.add(key)
            else:
                calls.partial.add(key)
        row.pop("read_identity", None)
        calls.values[key] = row
    require(calls.values and not summary, "Tabella vuota o riepilogo incompleto.")
    calls.partial -= calls.excluded
    if candidate:
        _check_audit(audit, artifacts, item, kind, events, calls)
    return calls


def _differences(kind, before, after):
    require(before.values.keys() == after.values.keys(), "Insieme di marker diverso.")
    changed = set()
    for key, row in before.values.items():
        other = after.values[key]
        if row != other:
            require(all(row[k] == other[k] for k in _LOCUS[kind]), "Coordinate o alleli diversi.")
            changed.add(key)
    return changed


def _legacy_placeholder(key, before, after, zero):
    # 0.9.100 treated four raw 0/*/*/* rows as one complete indel.
    # An empty genotype or zero read counts alone are insufficient evidence.
    chromosome, first, last = key
    old = dict(EMPTY["dnp"], reads_discarded_for_indels="1", ratio_reads_discarded_for_indels="1")
    return (all((chromosome, p) in zero for p in range(first - 1, last + 2))
            and all(before[k] == v for k, v in old.items())
            and all(after[k] == v for k, v in EMPTY["dnp"].items()))


class Evidence:
    """One local reference per caller, build and mask. Never feed an output into another launch."""

    def __init__(self):
        self.results = {}
        self.files = {}
        self.placeholders = {}

    def _check_pair(self, kind, mask):
        stable = self.results[kind, False, mask][1]
        current = self.results[kind, True, mask][1]
        # Partial groups cannot explain arbitrary numerical changes.
        for key in _differences(kind, stable, current) - current.excluded:
            if kind == "dnp" and _legacy_placeholder(
                    key, stable.values[key], current.values[key], self.placeholders.get(mask, set())):
                continue
            fields = sorted(k for k, v in stable.values[key].items() if v != current.values[key][k])
            # This detail stays in the local console and log.
            raise ValueError(f"{kind.upper()} {key} · filtro {mask} · differenza imprevista in {', '.join(fields)}.")

    def record(self, job, signature, candidate, mask, diagnostic):
        params = dict(PARAMETERS, excluded_flags=mask)
        root = job / "output/workflow"
        state = root / "workflow-state.json"
        for path in (job / "run.json", state, root / "plan.json"):
            self.files[path] = bench.digest(path)
        counts = {}
        for step in bench.read(state)["steps"]:
            kind = step["workflow"].removesuffix("-call")
            identifier = step["id"]
            settings = signature["settings"][identifier]
            require(settings == params and all(type(settings[k]) is type(v) for k, v in params.items()),
                    "Parametri effettivi diversi dal profilo previsto.")
            output = root / "steps" / identifier / "output"
            work = output.parent / "work"
            for path in (output / "scientific-settings.json", work / "effective-scientific-settings.json"):
                self.files[path] = bench.digest(path)
            artifacts = step["artifacts"]
            item, = artifacts[kind + "-tables"]
            summary = artifacts[kind + "-summary"]["genotypes"]
            audit = output / "read_identity.tsv"
            files = [item, summary]
            if "read-identity" in artifacts:
                require(root / artifacts["read-identity"]["path"] == audit, "Percorso del registro inatteso.")
                files.append(artifacts["read-identity"])
            for entry in files:
                self.files[root / entry["path"]] = bench.artifact_digest(entry)
            calls = read_calls(root / item["path"], root / summary["path"], audit, artifacts, item, kind, candidate)
            key = kind, candidate, mask
            result = tuple(bench.artifact_digest(f) for f in files), calls
            require(self.results.setdefault(key, result) == result, "Risultati diversi a versione e filtri invariati.")
            if candidate:
                counts[kind] = calls.counts()
                if "read-identity" not in artifacts:
                    self.files[audit] = None
            if candidate and diagnostic and kind == "dnp":
                path = work / "dnp-zero-depth.tsv"
                if path.is_file():
                    self.files[path] = bench.digest(path)
                    self.placeholders[mask] = {(r["chr"], int(r["position"]))
                                               for _, r in _rows(path, {"chr", "position"})}
            if (kind, not candidate, mask) in self.results:
                self._check_pair(kind, mask)
        return counts

    def compare(self, kind, defaults):
        stable = self.results[kind, False, CURRENT][1]
        candidate = self.results[kind, True, CURRENT][1]
        changes = _differences(kind, stable, candidate)
        result = dict(candidate.counts(), identity_changes=len(changes & candidate.excluded),
                      zero_depth_changes=len(changes - candidate.excluded))
        if defaults:
            original = self.results[kind, False, LEGACY][1]
            control = self.results[kind, True, LEGACY][1]
            # Both versions have been checked at BOTH masks. Compare the stable
            # build to itself to isolate 0x800, then account for CON-16 at 3844.
            mask_changes = _differences(kind, original, stable)
            legacy_changes = _differences(kind, original, control)
            result.update(filter_changes=len(mask_changes), changed_markers=len(_differences(kind, original, candidate)),
                          legacy_identity_changes=len(legacy_changes & control.excluded),
                          legacy_zero_depth_changes=len(legacy_changes - control.excluded))
        return result

    def verify(self, deadline):
        for path, digest in self.files.items():
            bench.bounded_wait(deadline, 0)
            unchanged = not path.exists() if digest is None else bench.digest(path) == digest
            require(unchanged, "Risultato modificato durante la sessione.")
