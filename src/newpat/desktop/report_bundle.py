"""Resolve the selected results and recheck their sources before committing a PDF."""
import hashlib
import re
import secrets
from threading import Lock

from newpat.errors import ValidationError
from .analysis_report import IdentityReportTables, ReportTableBudget, _build_selected_report, _cases
from .result_files import scoped_path


def selected_ids(params, english):
    ids = params.get("case_ids")
    if "case_ids" not in params and "case_id" in params:
        ids = [params["case_id"]]
    if (not isinstance(ids, list) or not ids or
            any(not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{64}", identifier)
                for identifier in ids) or len(set(ids)) != len(ids)):
        raise ValidationError("Select one or more distinct results." if english else
                              "Seleziona uno o più risultati distinti.")
    return ids


def _resolve(store, run_id, ids):
    wanted = set(ids)
    matches = {}
    notes = []
    snapshot = store.report_snapshot(run_id)
    record, _ = snapshot
    for row in _cases(store, run_id, notes=notes, snapshot=snapshot):
        identifier = row[0]["id"]
        if identifier in wanted:
            matches[identifier] = row
            if len(matches) == len(wanted):
                break
    if len(matches) != len(ids):
        message = ("The selection changed. Reopen the list of results." if store.language == "en" else
                   "La selezione è cambiata. Riapri l’elenco dei risultati.")
        raise ValidationError(" ".join([message, *notes]))
    return record, matches


def build_bundle(store, run_id, ids, kind, *, prepared=None):
    record, matches = _resolve(store, run_id, ids)
    table_digests = {} if prepared is not None and not record["integrity_required"] else None

    identity_tables = IdentityReportTables()

    def models(detailed):
        postnatal_sites = ReportTableBudget()
        frequency_tables = ReportTableBudget(frequency_tables=True)
        return [_build_selected_report(store, run_id, matches[identifier], record, detailed=detailed,
                                       postnatal_sites=postnatal_sites, frequency_tables=frequency_tables,
                                       table_digests=table_digests, identity_tables=identity_tables)
                for identifier in ids]

    results = models(kind != "summary")
    bundle = {key: results[0][key] for key in ("language", "run_id", "run_name", "date", "version")}
    bundle["results"] = results
    if kind == "combined":
        bundle["summary_results"] = models(False)
    if table_digests is not None:
        bundle["verification"] = prepared.remember(run_id, kind, ids, table_digests)
    return bundle


class PreparedReports:
    """Keep legacy selections on this desktop, including for large binary uploads."""

    def __init__(self):
        self._lock = Lock()
        self._pending = {}

    def remember(self, run_id, kind, ids, table_digests):
        token = secrets.token_hex(16)
        with self._lock:
            # A closed chooser or cancelled native dialog may never send the PDF.
            if len(self._pending) >= 16:
                self._pending.pop(next(iter(self._pending)))
            self._pending[run_id, kind, token] = tuple(ids), table_digests
        return token

    def verify(self, store, params):
        run_id = params["run_id"]
        token = params.get("verification")
        if token is None:
            record = store.get_run(run_id)
            for warning in record["warnings"]:
                if warning.get("code") == "archive.integrity":
                    raise ValidationError(warning["message"])
            if record["integrity_required"]:
                return  # The local receipt already covers all outputs.

        message = ("The report files changed or the selection expired. Reopen the results." if store.language == "en" else
                   "I file del rapporto sono cambiati o la selezione è scaduta. Riapri i risultati.")
        if token is not None:
            with self._lock:
                pending = self._pending.pop((run_id, params["kind"], token), None) if isinstance(token, str) else None
            if pending is None:
                raise ValidationError(message)
            ids, table_digests = pending
            if (params["selection"] != (ids[0] if len(ids) == 1 else "combined")
                    or "case_ids" in params and params["case_ids"] != list(ids)):
                raise ValidationError(message)
        else:
            # Older single-case callers carry the full case ID in the header.
            ids = [params["selection"]] if params["selection"] != "combined" else selected_ids(params, store.language == "en")
            table_digests = {}
        # IDs bind rows to their summary digest, settings and interpretation. Only
        # the additional detail tables read for this PDF need a separate check.
        current, _ = _resolve(store, run_id, ids)
        if current["integrity_required"]:
            raise ValidationError(message)
        run = store._run(run_id)
        for relative, expected in table_digests.items():
            try:
                with scoped_path(run, relative, file=True).open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
            except (OSError, ValueError) as exc:
                raise ValidationError(message) from exc
            if actual != expected:
                raise ValidationError(message)
