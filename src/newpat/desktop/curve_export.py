"""Export a single recorded prenatal CPI curve with the desktop renderer, without desktop RPC."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re

from newpat.errors import ValidationError
from .result_fields import MODULE_LABELS, translation
from .result_files import is_prenatal_curve

_WEB = Path(__file__).with_name("web")
_REQUIRED = {"Iteration", "log_CPI", "NotMismatch", "Mismatch"}
_CONTEXT = {"CPI", "InfSites_mother", "InfSites_father", "HET_with_frequency", "HET_numeric_limit"} | {
    f"{field}_{category}_child" for category in ("HET", "HOM")
    for field in ("N_sites", "Matching", "Mismatching", "Log10_CPI")
}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def exportable_curve(store, run_id, file_id):
    """Validate the archived file both before the save dialog and before writing."""
    file = store.file_info(run_id, file_id)
    if not is_prenatal_curve(file):
        raise ValidationError(translation((
            "L’esportazione HTML è disponibile solo per le curve del CPI prenatale.",
            "HTML export is available only for prenatal CPI curves."), store.language))
    return file


def _plot_data(table, record, language):
    # No family or sample names, filenames, custom panel labels, paths, or
    # free-text columns are needed by the chart. Retain the original decimals.
    file = table["file"]
    allowed = _REQUIRED | _CONTEXT
    columns = [c for c in table["columns"] if c["key"] in allowed]
    keys = [c["key"] for c in columns]
    if not table["rows"] or not _REQUIRED.issubset(keys):
        raise ValidationError(translation((
            "Servono una curva CPI e i due conteggi di siti per esportare il grafico.",
            "The chart requires a CPI curve and both site counts."), language))
    rows = []
    for row in table["rows"]:
        values = {key: row[key] for key in keys}
        if any(v not in {"", "NA", "NaN", "Inf", "-Inf", "+Inf"} and not _NUMBER.fullmatch(v)
               for v in values.values()):
            raise ValidationError(translation((
                "La curva CPI contiene valori non numerici. Verifica la tabella originale.",
                "The CPI curve contains non-numeric entries. Check the original table."), language))
        rows.append(values)
    metadata = {"id": "chart"}
    median = file.get("median_fetal_reads")
    if type(median) is int and file.get("recorded_sha256"):
        metadata["median_fetal_reads"] = median
    return {"table": {"file": metadata, "columns": columns, "rows": rows},
            "legacy": not record["integrity_required"]}


def curve_html(store, run_id, file_id):
    """Validate the selected step and read the complete curve against its recorded digest."""
    record = store.get_run(run_id)
    for warning in record["warnings"]:
        if warning.get("code") == "archive.integrity":
            raise ValidationError(warning["message"])
    file = exportable_curve(store, run_id, file_id)
    if not any(step["id"] == file.get("step_id") and step["status"] == "succeeded"
               and step["module"] == file.get("module") for step in record["steps"]):
        raise ValidationError(translation((
            "Seleziona un’analisi CPI completata.", "Choose a completed CPI analysis."), store.language))
    table = store.report_table(run_id, file, limit=None, curve=True, require_digest=record["integrity_required"])
    data = _plot_data(table, record, store.language)
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    title = translation(MODULE_LABELS[file["module"]], store.language)
    if file.get("marker") in ("DNP", "SNP"):
        title += " · " + file["marker"]
    # Only the bundled, static viewer is executable. The chart data is inert JSON.
    script = "\n".join((_WEB / name).read_text(encoding="utf-8")
                       for name in ("i18n.js", "result-curves.js", "curve-export.js"))
    sha256 = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
    css = (_WEB / "style.css").read_text(encoding="utf-8")
    fallback = translation(("Abilita JavaScript per esplorare il grafico.",
                            "Enable JavaScript to explore the chart."), store.language)
    return f"""<!doctype html>
<html lang="{store.language}">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{sha256}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NewPat · {title}</title>
<style>{css}
#main{{max-width:1120px}}
</style>
</head>
<body>
<main id="main">
<header class="page-heading"><div><div class="eyebrow">NewPat</div><h1>{title}</h1></div></header>
<noscript>{fallback}</noscript>
<section class="panel panel-body" id="viewer"></section>
<p id="sharing" class="help section-gap"></p>
</main>
<script type="application/json" id="curve-data">{payload}</script>
<script>{script}</script>
</body></html>
"""
