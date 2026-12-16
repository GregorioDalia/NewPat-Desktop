"""Readable exports, separate from canonical scientific artifacts.

Identifiers used by scientific contracts never change. Display labels are data,
not R source, shell arguments, or output paths. R renders an additional copy of
each plot from the original plot object; Python copies tables, changing only
explicit identifier columns/headers. Numeric values and native files are intact.
"""

from __future__ import annotations

from collections.abc import Callable
import csv
import hashlib
import html
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import quote

from newpat_scientific.errors import PlanExecutionError, ValidationError


_MODULE_LABELS = {"dnp-call": "DNPcall", "snp-call": "SNPcall", "contamination": "Contamination",
                  "cpi": "CPI prenatale", "cpin": "CPI postnatale", "fetal-sex": "Sesso fetale"}


def _label(value: object, *, basename: bool) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 2048
            or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value)
            or (basename and (any(char in "/\\" for char in value) or value in {".", ".."}))):
        raise ValidationError("Etichetta campione non valida: usare un nome leggibile senza caratteri di controllo.")
    return value


def normalize_presentation(value: object, sample_ids: set[str], pair_ids: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict) or set(value) != {"samples", "pairs"}:
        raise ValidationError("Presentazione non valida: attesi samples e pairs.")
    samples, pairs = value["samples"], value["pairs"]
    if (not isinstance(samples, dict) or set(samples) != sample_ids
            or not isinstance(pairs, dict) or not set(pairs).issubset(pair_ids)):
        raise ValidationError("Le etichette devono corrispondere esattamente ai campioni e alle coppie selezionati.")
    return {"samples": {key: _label(label, basename=True) for key, label in samples.items()},
            "pairs": {key: _label(label, basename=False) for key, label in pairs.items()}}


def validate_request_presentation(request: dict) -> dict | None:
    if "presentation" not in request:
        return None
    try:
        workflow = request["workflow"]
        if workflow == "dnp-call":
            sample_ids = {sample["sample_id"] for sample in request["samples"]}
        elif workflow == "fetal-sex":
            from newpat_scientific.fetal_sex import input_roles
            sample_ids = set(input_roles(request))
        elif workflow == "snp-call":
            sample_ids = {"sample_0001"}
        else:
            sample_ids = {Path(sample["name"]).stem for sample in request["samples"]}
        pair_ids = ({":".join(part.strip() for part in pair.split(":"))
                     for pair in request["pairs" if workflow == "cpi" else "trios"].split(",")} if workflow in {"cpi", "cpin"} else set())
        return normalize_presentation(request["presentation"], sample_ids, pair_ids)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValidationError("Descrizione dei campioni non valida per la presentazione.") from exc


def _unique_labels(labels: dict[str, str]) -> dict[str, str]:
    # Case/normalization equivalents are disambiguated even on case-sensitive hosts.
    counts: dict[str, int] = {}
    for label in labels.values():
        folded = unicodedata.normalize("NFC", label).casefold()
        counts[folded] = counts.get(folded, 0) + 1
    output = {}
    used = set()
    for identity in sorted(labels):
        label = labels[identity]
        key = unicodedata.normalize("NFC", label).casefold()
        resolved = f"{label} [{identity}]" if counts[key] > 1 else label
        while unicodedata.normalize("NFC", resolved).casefold() in used:
            resolved += f" [{identity}]"
        used.add(unicodedata.normalize("NFC", resolved).casefold())
        output[identity] = resolved
    return output


def _filename(label: str, identity: str) -> str:
    # Restrict portable filenames, preserve Unicode in labels and in the map.
    stem = unicodedata.normalize("NFC", label)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .") or "sample"
    while len(stem.encode("utf-8")) > 135:
        stem = stem[:-1]
    token = re.sub(r"[^A-Za-z0-9_-]", "_", identity)[:40] or "sample"
    # Hash prevents collisions caused by sanitization/truncation, including pair IDs.
    fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]
    return f"{stem}__{token}_{fingerprint}"


def _pair_map(request: dict, samples: dict[str, str], pairs: dict[str, str]) -> dict[str, str]:
    labels = {}
    workflow = request["workflow"]
    if workflow not in {"cpi", "cpin"}:
        return labels
    roles = ("mother", "father") if workflow == "cpi" else ("mother", "father", "child")
    marker = request.get("marker_type", "DNP")
    for family in request["pairs" if workflow == "cpi" else "trios"].split(","):
        values = [part.strip() for part in family.split(":")]
        identity = ":".join(values)
        native = "-".join(role.title() + value for role, value in zip(roles, values, strict=True)) + f"_{marker}s"
        description = " | ".join(f"{role.title()}: {samples[request[role + '_prefix'] + value]}"
                                 for role, value in zip(roles, values, strict=True))
        labels[native] = pairs.get(identity, description)
    return _unique_labels(labels)


def step_presentation(plan: dict, step: dict, request: dict, bindings: list[dict] = ()) -> dict | None:
    """Translate registry identities into this step's native, immutable aliases."""
    value = plan.get("presentation")
    if value is None:
        return None
    labels = value["samples"]
    selected = {}
    pair_labels = {}
    workflow = step["workflow"]
    if workflow == "dnp-call":
        selected = {sample["sample_id"]: labels[identity]
                    for sample, identity in zip(request["samples"], step["inputs"]["samples"], strict=True)}
    elif workflow == "snp-call":
        selected = {"sample_0001": labels[step["inputs"]["sample"]]}
    elif workflow == "fetal-sex":
        region = step["inputs"]
        first = next(iter(region.values()))
        if isinstance(first, dict):
            selected = {role: labels[first["sample"]] for role in ("autosomes", "x", "y")}
        elif step["parameters"].get("project_regions") and "dnp" in region:
            selected = {"autosomes": labels[region["dnp"]], "x": labels[region["dnp"]], "y": labels[region["y"]]}
        else:
            selected = {role: labels[identity] for role, identity in region.items()}
    elif workflow == "contamination":
        selected = {f"table_{number:04d}": labels[reference["sample"]]
                    for number, reference in enumerate(step["inputs"]["samples"], 1)}
    else:
        roles = ("mother", "father") if workflow == "cpi" else ("mother", "father", "child")
        for binding in bindings:
            description = []
            for role, native in zip(roles, binding["native_selection"].split(":"), strict=True):
                name = labels[binding[role]["sample"]]
                selected[role.title() + native] = name
                description.append(f"{role.title()}: {name}")
            identity = binding["pair" if workflow == "cpi" else "trio"]
            pair_labels[binding["native_selection"]] = value["pairs"].get(identity, identity + " — " + " | ".join(description))
    return {"samples": selected, "pairs": pair_labels}


def prepare_presentation(request: dict, script: Path, arguments: list[str]) -> list[str]:
    """Prepare a data-only rendering map and return the R presentation entrypoint."""
    value = validate_request_presentation(request)
    if value is None:
        return ["Rscript", str(script), *arguments]
    output, work = Path(request["out_dir"]), Path(request["work_dir"])
    directory = output / "presentation"
    directory.mkdir(exist_ok=False)
    workflow = request["workflow"]
    samples = _unique_labels(value["samples"])
    pairs = _pair_map(request, samples, value["pairs"])
    replacements = {**samples, **pairs}
    # Only the callers generate GT_<id> headers. Elsewhere GT_A can itself be a sample ID.
    if workflow in {"snp-call", "dnp-call"}:
        replacements.update({f"GT_{key}": f"GT_{label}" for key, label in samples.items()})
    plots = {}
    tables = {}

    def export(source: str, target: str, *, sample: str | None = None, kind: str = "table", optional=False) -> None:
        record = {"source": source, "target": target, "sample": sample}
        if optional:
            record["optional"] = True
        (plots if kind == "plot" else tables)[source] = record

    if workflow == "dnp-call":
        for identity, label in samples.items():
            stem = _filename(label, identity)
            export(f"individual_outputs/full_output_{identity}.txt", f"{stem}_DNP.txt", sample=identity)
            for suffix in ("N_genotypes", "Ref_read_count", "Alt_read_count", "Other_read_count"):
                export(f"plots/{identity}/{identity}_{suffix}.pdf", f"{stem}_{suffix}.pdf", sample=identity, kind="plot")
        export("summary/output_AllGenotypes.txt", "DNP_AllGenotypes.txt")
        export("summary/Unassigned_genotypes.pdf", "DNP_Unassigned_genotypes.pdf", kind="plot")
        if len(samples) > 1:
            export("summary/DNPs_covered_UpSet_plot.pdf", "DNPs_covered_UpSet_plot.pdf", kind="plot")
    elif workflow == "snp-call":
        identity = "sample_0001"
        stem = _filename(samples[identity], identity)
        export("SNPcall_output.txt", f"{stem}_SNP.txt", sample=identity)
        for suffix in ("N_genotypes", "Ref_read_count", "Alt_read_count", "Other_read_count"):
            export(f"plots/{identity}/{identity}_{suffix}.pdf", f"{stem}_{suffix}.pdf", sample=identity, kind="plot")
        export("summary/SNPcall_AllGenotypes.txt", "SNP_AllGenotypes.txt")
        export("summary/Unassigned_genotypes.pdf", "SNP_Unassigned_genotypes.pdf", sample=identity, kind="plot")
        export("summary/resources.tsv", "SNP_resources.tsv")
    elif workflow == "contamination":
        export("contamination_summary.txt", "Contamination_summary.txt")
        for identity, label in samples.items():
            export(f"contamination_{identity}.txt", f"{_filename(label, identity)}_Contamination.txt", sample=identity)
    elif workflow == "fetal-sex":
        from newpat_scientific.fetal_sex import SUMMARY, SITE_TABLES
        for name in (SUMMARY, *SITE_TABLES.values()):
            export(name, name)
    elif workflow == "cpin":
        export("Summary_Postnatal_CPI.txt", "Summary_Postnatal_CPI.txt")
        for identity, label in pairs.items():
            export(f"{identity}_sites.txt", f"{_filename(label, identity)}_sites.txt")
    else:
        # The original summary retains its exact numbers and row order.
        export("Summary_FetalFraction_CPI.csv", "Summary_FetalFraction_CPI.csv")
        for name in ("CPI_excluded_X.tsv", "CPI_excluded_non_autosomal.tsv"):
            export(name, name, optional=True)
        panels = len(request.get("cutoffs", [])) if request["cutoff_mode"] == "named" else 1
        for identity, label in pairs.items():
            for index in range(1, panels + 1):
                panel = f"_panel_{index}" if panels > 1 else ""
                for suffix in ("_CPI_iterations.csv", "_HOM_child_sites.txt", "_HET_child_sites.txt"):
                    export(f"{identity}{panel}{suffix}", f"{_filename(label, identity)}{panel}{suffix}",
                           optional=suffix == "_HET_child_sites.txt")
            export(f"plots/{identity}_CPIplot.pdf", f"{_filename(label, identity)}_CPI.pdf", kind="plot")
        export("plots/All_CPIplots.pdf", "All_CPIplots.pdf", kind="plot")
    config = {
        "schema_version": 1, "workflow": workflow, "script": str(script.resolve()),
        "output": str(output.resolve()), "directory": str(directory.resolve()),
        "samples": samples, "original_samples": value["samples"], "pairs": pairs,
        "replacements": replacements, "plots": plots, "tables": tables,
    }
    config_path = work / "presentation-config.json"
    with config_path.open("x", encoding="utf-8") as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    for identity, label in samples.items():
        print(f"NewPat campione {identity}: {label}", flush=True)
    if workflow == "fetal-sex":
        # All outputs are tables. Python makes the readable copies after the native script exits.
        return ["Rscript", str(script), *arguments]
    return ["Rscript", str(Path(__file__).with_suffix(".R")), *arguments]


def _individual_headers(headers: list[str]) -> list[str]:
    """Reserve Sample for this export, even when reimporting a previous copy."""
    used = {name.casefold() for name in headers}
    result = ["Sample"]
    for name in headers:
        if name.casefold() == "sample":
            candidate = f"Input_{name}"
            suffix = 2
            while candidate.casefold() in used:
                candidate = f"Input_{name}_{suffix}"
                suffix += 1
            used.add(candidate.casefold())
            name = candidate
        result.append(name)
    return result


def _copy_table(source: Path, target: Path, replacements: dict[str, str], *, sample: str | None = None) -> None:
    delimiter = "," if source.suffix == ".csv" else "\t"
    with source.open(encoding="utf-8-sig", newline="") as source_stream:
        reader = csv.reader(source_stream, delimiter=delimiter, strict=True)
        headers = next(reader, None)
        if headers is None:
            raise PlanExecutionError("presentation.table", f"Tabella senza intestazione: {source.name}")
        if sample is not None:
            # Individual tables carry the identity in the export record. All
            # source columns are data, even when they resemble internal IDs.
            identity_columns = []
            output_headers = _individual_headers(headers)
            sample_prefix = [_spreadsheet_label(sample)]
        else:
            identity_columns = [index for index, header in enumerate(headers)
                                if header in {"Pair", "Trio", "individuo", "sample"}]
            output_headers = [_spreadsheet_label(replacements.get(header, header)) if header.startswith("GT_") else header
                              for header in headers]
            sample_prefix = []
        destination = target.open("x", encoding="utf-8", newline="")
        try:
            with destination:
                writer = csv.writer(destination, delimiter=delimiter, lineterminator="\n")
                writer.writerow(output_headers)
                for row in reader:
                    if len(row) != len(headers):
                        raise PlanExecutionError("presentation.table", f"Tabella non rettangolare: {source.name}")
                    for index in identity_columns:
                        if row[index] in replacements:
                            row[index] = _spreadsheet_label(replacements[row[index]])
                    writer.writerow(sample_prefix + row)
        except BaseException:
            # An invalid late row or interrupted copy must not leave an apparent export.
            target.unlink(missing_ok=True)
            raise


def _spreadsheet_label(value: str) -> str:
    """Keep a sample label as text when a TSV/CSV is opened in a spreadsheet."""
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _open_result(path: Path, root: Path):
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise PlanExecutionError("presentation.output", f"Esportazione assente o fuori destinazione: {path.name}")
    return path.open("rb")


def _file_record(path: Path, root: Path, **metadata) -> dict:
    with _open_result(path, root) as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return {"path": path.relative_to(root).as_posix(), "sha256": digest, **metadata}


def finish_presentation(request: dict, root: Path) -> dict | None:
    """Validate every expected readable copy after canonical output validation."""
    if "presentation" not in request:
        return None
    work, output = Path(request["work_dir"]), Path(request["out_dir"])
    config = json.loads((work / "presentation-config.json").read_text(encoding="utf-8"))
    directory = output / "presentation"
    files = []
    for source, entry in config["tables"].items():
        native, readable = output / source, directory / entry["target"]
        if entry.get("optional") and not native.exists():
            continue
        _file_record(native, root)
        _copy_table(native, readable, config["replacements"],
                    sample=config["samples"][entry["sample"]] if entry["sample"] else None)
        files.append(_file_record(readable, root, kind="table", source=native.relative_to(root).as_posix(), sample=entry["sample"]))
    for source, entry in config["plots"].items():
        native, readable = output / source, directory / entry["target"]
        _file_record(native, root)
        record = _file_record(readable, root, kind="plot", source=native.relative_to(root).as_posix(), sample=entry["sample"])
        with readable.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise PlanExecutionError("presentation.plot", f"PDF non valido: {readable.name}")
        files.append(record)
    map_path = directory / "sample-map.tsv"
    with map_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["internal_id", "original_name", "display_name"])
        writer.writerows((identity, _spreadsheet_label(config["original_samples"][identity]), _spreadsheet_label(label))
                        for identity, label in config["samples"].items())
    links = "".join(f'<li><a href="{quote(Path(item["path"]).name)}">{html.escape(Path(item["path"]).name)}</a></li>'
                    for item in files)
    mappings = "".join(f"<tr><td>{html.escape(identity)}</td><td>{html.escape(label)}</td></tr>"
                       for identity, label in config["samples"].items())
    index = directory / "index.html"
    index.write_text(_html_page("Risultati NewPat", f"<h1>{_MODULE_LABELS[request['workflow']]}</h1>"
                     "<p>Queste copie riportano i nomi originali dei campioni. I valori scientifici sono invariati. "
                     "Le tabelle individuali aggiungono la colonna Sample per identificare il campione. "
                     "I risultati canonici e gli identificativi interni restano disponibili nella cartella superiore.</p>"
                     "<p>Nei file CSV/TSV i nomi che un foglio di calcolo potrebbe interpretare come formule "
                     "hanno un apostrofo iniziale di protezione. Qui e nella tabella di corrispondenza il nome resta completo.</p>"
                     f"<table><tr><th>Identificativo interno</th><th>Campione</th></tr>{mappings}</table>"
                     '<p><a href="sample-map.tsv">Tabella di corrispondenza</a></p>'
                     f"{_interpretation_notes(request['workflow'])}<h2>Risultati</h2><ul>{links}</ul>"), encoding="utf-8")
    report = {"schema_version": 1, "interface": "readable-results-v1", "status": "complete",
              "index": _file_record(index, root), "sample_map": _file_record(map_path, root), "files": files}
    (work / "presentation-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _interpretation_notes(workflow: str) -> str:
    """Explain units and missing data without inventing scientific estimates."""
    common = ("<h2>Come leggere i risultati</h2><p>NA indica un valore non disponibile o un genotipo non assegnato; "
              "non equivale a zero. I conteggi e le stime sono riportati come prodotti dal modulo scientifico.</p>")
    descriptions = {
        "snp-call": (
            "<p>SNPcall 2.0: N_REF, N_ALT e N_Other contano le osservazioni conservate; total_count è la loro somma. "
            "ratio è N_REF / (N_REF + N_ALT), quindi è la frazione di riferimento. GL0, GL1 e GL2 sono "
            "log-verosimiglianze naturali dei genotipi 0/0, 0/1 e 1/1: non sono probabilità né punteggi Phred. "
            "GT è il genotipo assegnato dal modello; quando la frazione Other raggiunge la soglia configurata resta NA.</p>"
            "<p>reads_discarded_for_indels e la relativa ratio descrivono gli indel alla base centrale prima del filtro "
            "sull'intera finestra: non contano tutte le letture eliminate nei fianchi. Gli istogrammi includono una classe "
            "separata per zero; gli estremi delle classi positive sono inclusi. Il grafico UpSet confronta i loci con "
            "GT assegnato, non la sola presenza di copertura.</p>"
            "<p>resources.tsv riporta tempo di elaborazione del campione e RSS osservata all'inizio e alla fine "
            "(MiB); queste osservazioni non misurano il picco di memoria. Per il tempo complessivo e la memoria "
            "del contenitore consultare la diagnostica dell'esecuzione.</p>"),
        "dnp-call": (
            "<p>N_REF, N_ALT e N_Other sono i conteggi delle osservazioni conservate; ratio è la frazione di riferimento "
            "N_REF / (N_REF + N_ALT). GL0, GL1 e GL2 sono log-verosimiglianze naturali. "
            "Gli istogrammi includono zero in una classe separata e usano intervalli positivi con entrambi gli estremi "
            "inclusi. Il grafico UpSet confronta i loci con genotipo assegnato, non la sola copertura. "
            "Il grafico dei genotipi non assegnati è suddiviso in pagine per mantenere leggibili tutti i loci.</p>"),
        "cpi": (
            "<p>Median_fetal_fraction_raw è una frazione; Median_fetal_fraction_percent è la stessa misura in percentuale. "
            "logCPI riporta il log10(CPI) a ogni soglia. Log10_CPI_medianFF conserva il risultato prima "
            "dell’arrotondamento alla soglia mediana. CPI_medianFF lo riporta a tre decimali. I grafici distinguono log10(CPI) dai conteggi dei siti matching/mismatching. "
            "I confronti senza siti informativi mantengono NA e sono indicati come privi di dati.</p>"),
        "cpin": (
            "<p>Il riepilogo riporta un unico CPI per trio, calcolato come prodotto degli indici dei siti "
            "inclusi. Log10_CPI esprime lo stesso risultato in scala logaritmica. N_sites indica quanti siti "
            "contribuiscono al calcolo. Se vale zero, entrambi i risultati sono NA.</p>"
            "<p>La tabella del trio riporta tutti i siti. Status indica il motivo di ogni esclusione. "
            "Per i siti inclusi, Paternity_status distingue match, mismatch e assenza di un allele paterno "
            "obbligato quando madre e figlio sono entrambi eterozigoti.</p>"),
        "contamination": (
            "<p>Nelle tabelle individuali Sample identifica il campione analizzato. Le eventuali colonne "
            "omonime del file di ingresso mantengono i valori originali della tabella canonica e sono indicate "
            "con il prefisso Input_ e, se necessario, un suffisso numerico.</p>"
            "<p>Le stime di contaminazione sono frazioni: 0,025 corrisponde al 2,5%. La tabella di riepilogo separa "
            "i campioni e riporta anche il numero di loci usati. Un campione senza loci informativi mantiene "
            "le stime NA; non deve essere interpretato come contaminazione nulla.</p>"),
    }
    return common + descriptions.get(workflow, "")


def _html_page(title: str, body: str) -> str:
    return ('<!doctype html><html lang="it"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>body{{font:16px system-ui,sans-serif;max-width:1000px;'
            'margin:3rem auto;padding:0 1rem;line-height:1.5}}td,th{padding:.4rem .8rem;text-align:left;'
            'border-bottom:1px solid #ddd}a{overflow-wrap:anywhere}</style>' + body + '</html>')


def finish_plan_presentation(plan: dict, state: dict, root: Path, *,
                             before_publish: Callable[[], None] | None = None) -> dict | None:
    if "presentation" not in plan:
        return None
    directory = root / "presentation"
    directory.mkdir(exist_ok=False)
    entries = []
    for step in state["steps"]:
        presentation = step.get("artifacts", {}).get("presentation")
        if presentation is not None:
            target = presentation["index"]["path"]
            entries.append(f'<li>{html.escape(step["id"])}: <a href="../{quote(target, safe="/")}">'
                           f'{_MODULE_LABELS[step["workflow"]]} — risultati</a></li>')
        else:
            entries.append(f'<li>{html.escape(step["id"])}: {html.escape(step["status"])}</li>')
    summaries = []
    for group in state.get("snp_summary", []):
        links = []
        for label, item in [("Genotipi di tutti i campioni", group["genotypes"]),
                            ("Risorse per campione", group["resources"]),
                            ("Nomi dei campioni", group["sample_labels"]),
                            *[(Path(item["path"]).name, item) for item in group["plots"]]]:
            # The SNP summary already recorded the digest. Check that the file
            # can still be opened before linking it from the index.
            with _open_result(root / item["path"], root):
                links.append(f'<li><a href="../{quote(item["path"], safe="/")}">{html.escape(label)}</a></li>')
        summaries.append(f'<h3>{html.escape(group["id"])} — {len(group["samples"])} campioni</h3>'
                         f'<ul>{"".join(links)}</ul>')
    summary_html = ("<h2>Confronto SNPcall 2.0 tra campioni</h2>"
                    "<p>Ogni gruppo usa lo stesso pannello e riferimento. Le tabelle dei genotipi mantengono "
                    "gli identificativi interni; la tabella dei nomi consente di risalire ai campioni originali. "
                    "UpSet confronta i loci con genotipo assegnato, non la sola copertura.</p>" + "".join(summaries)
                    if summaries else "")
    if before_publish is not None:
        before_publish()
    index = directory / "index.html"
    index.write_text(_html_page("Workflow NewPat", "<h1>Risultati del workflow</h1>"
                     f'<p>Stato: {html.escape(state["status"])}</p><ul>{"".join(entries)}</ul>{summary_html}'), encoding="utf-8")
    return {"schema_version": 1, "index": _file_record(index, root)}
