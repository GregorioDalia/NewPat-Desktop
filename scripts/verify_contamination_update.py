"""Run the R contamination workflow against synthetic analytical references."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path

from newpat.errors import NewPatError, ValidationError
from newpat.validation.self_test import self_test_runner
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout


EXPECTED_SITES = {
    ("chr1", "100", "101"): (1.0, 0.0),
    ("chr1", "200", "201"): (0.0, 0.0),
    ("chr1", "300", "301"): (0.95, 0.05),
    ("chr1", "400", "401"): (0.05, 0.05),
    # The denominator includes Other: 11 / 111 <= 0.1 retains this site.
    ("chr1", "700", "701"): (0.95, 0.05),
}
EXPECTED_SD = math.sqrt(0.00075)


def read_tsv(path: Path, required: set[str]) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not required.issubset(reader.fieldnames or []):
            raise ValidationError(f"Colonne mancanti nel risultato: {path.name}")
        return list(reader)


def check_number(value: str | None, expected: float, label: str) -> None:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{label}: valore non numerico {value!r}") from exc
    if not math.isfinite(number) or not math.isclose(
        number, expected, rel_tol=0, abs_tol=1e-12
    ):
        raise ValidationError(f"{label}: ottenuto {value}, atteso {expected}")


def check_outputs(run_dir: Path) -> None:
    output = run_dir / "output"
    summary = read_tsv(
        output / "contamination_summary.txt",
        {"individuo", "informative_sites", "mean_contamination", "sd_contamination"},
    )
    if len(summary) != 3 or {row["individuo"] for row in summary} != {
        "NoRatio", "WithRatio", "NoSites"
    }:
        raise ValidationError("Il riepilogo deve contenere esattamente i tre campioni di test.")
    by_sample = {row["individuo"]: row for row in summary}
    for sample in ("NoRatio", "WithRatio"):
        for column, expected in (
            ("informative_sites", 5),
            ("mean_contamination", 0.03),
            ("sd_contamination", EXPECTED_SD),
        ):
            check_number(by_sample[sample][column], expected, f"{sample}: {column}")
        sites = read_tsv(
            output / f"contamination_{sample}.txt",
            {"chr", "pos1", "pos2", "ratio_REF_ALT", "contamination"},
        )
        coordinates = [(row["chr"], row["pos1"], row["pos2"]) for row in sites]
        if len(sites) != 5 or set(coordinates) != set(EXPECTED_SITES):
            raise ValidationError(f"{sample}: siti mantenuti diversi da quelli attesi.")
        for row, coordinate in zip(sites, coordinates):
            ratio, contamination = EXPECTED_SITES[coordinate]
            label = f"{sample}: {coordinate}"
            check_number(row["ratio_REF_ALT"], ratio, f"{label} ratio")
            check_number(row["contamination"], contamination, f"{label} contamination")

    empty = by_sample["NoSites"]
    check_number(empty["informative_sites"], 0, "NoSites: informative_sites")
    for column in ("mean_contamination", "sd_contamination"):
        if empty[column] != "NA":
            raise ValidationError(f"NoSites: {column} deve essere NA.")
    empty_sites = read_tsv(
        output / "contamination_NoSites.txt", {"chr", "pos1", "pos2", "contamination"}
    )
    if empty_sites:
        raise ValidationError("NoSites: atteso file per sito con sola intestazione.")


def check_bundled_run(run_dir: Path, layout: ProjectLayout, *, workflow: str = "contamination") -> None:
    """Check the real client selected only the bundled engine and scoped mounts."""
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    config = json.loads((run_dir / "work/engine-compose.json").read_text(encoding="utf-8"))
    service = config["services"]["scientific"]
    if set(config["services"]) != {"scientific"}:
        raise ValidationError("Atteso soltanto il servizio scientifico isolato.")
    if service.get("read_only") is not True or service.get("network_mode") != "none":
        raise ValidationError("Il motore deve avere filesystem in sola lettura e rete disabilitata.")
    mappings = {item["container_path"] for item in record["input_mounts"]}
    run_target = str(layout.container_path(run_dir))
    scratch = [v for v in service["volumes"] if v.get("target") == "/scratch"]
    if scratch != [{"type": "volume", "target": "/scratch", "read_only": False}]:
        raise ValidationError("Atteso un solo volume scratch anonimo, senza sorgente host.")
    volumes = [v for v in service["volumes"] if v.get("target") != "/scratch"]
    if len(volumes) != len(mappings) + 1 or {v["target"] for v in volumes} != mappings | {run_target}:
        raise ValidationError("Mount inattesi: consentiti soltanto input selezionati e singolo run.")
    for volume in volumes:
        if volume.get("type") != "bind" or volume.get("bind", {}).get("create_host_path") is not False:
            raise ValidationError("Il mount non deve creare automaticamente cartelle host.")
        if volume.get("read_only", False) != (volume["target"] != run_target):
            raise ValidationError("Permessi dei mount non coerenti con input/output.")
    runtime = record["runtime"]
    engine = runtime.get("engine", {})
    interfaces = {"dnp-call": "dnp-call-v2", "snp-call": "snp-call-v3",
                  "contamination": "contamination-v2", "cpi": "cpi-v5", "cpin": "cpin-v3", "fetal-sex": "fetal-sex-v4"}
    if (record["status"] != "succeeded" or record["source"].get("role") != "client"
            or record.get("workflow") != workflow
            or engine.get("workflow_interfaces", {}) != interfaces
            or engine.get("preparation", {}).get("interface") != "workflow-preparation-v1"
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", runtime.get("image_id", ""))):
        raise ValidationError("Identità dell'immagine o provenienza del motore mancanti.")
    hashes = engine["preparation"].get("file_sha256", {})
    required = {"engine/main.py", *(f"lib/newpat_scientific/{name}.py" for name in (
        "__init__", "errors", "panels", "files", "contamination", "snp", "snp_summary", "snp_parallel", "dnp", "cpi",
        "catalog", "plan", "executor", "outputs", "presentation", "performance", "cpi_staging", "reference_index",
        "cpi_frequencies", "cpin_precision", "dnp_frequency_usage",
        "scratch", "overlap", "dnp_pileup", "progress", "parallel", "cpin", "fetal_sex", "settings",
    )), "lib/newpat_scientific/presentation.R", "lib/newpat_scientific/progress.R",
        "lib/newpat_scientific/dnp_blocks.R", "lib/newpat_scientific/parallel.R", "lib/newpat_scientific/plots.R",
        "lib/newpat_scientific/settings.R", "lib/newpat_scientific/read_identity.R", "lib/newpat_scientific/settings_data.json",
        *(f"lib/newpat_scientific/catalog_data/{name}.json" for name in (
        "dnp-call", "snp-call", "contamination", "cpi", "cpin", "fetal-sex",
    ))}
    if "headerless-chr-pos-ref-alt" in engine.get("scientific_validation", {}).get("snp_panel_formats", []):
        required.add("lib/newpat_scientific/chromosomes.py")
    if engine.get("dnp_index_reader") == "dnp-block-index-v1":
        required.add("lib/newpat_scientific/dnp_index.c")
    if engine.get("alignment_indexes") == "verified-bai-v1":
        required.add("lib/newpat_scientific/bai.py")
    if engine.get("bam_pair_screen") == "checked-bai-v1":
        required.add("lib/newpat_scientific/checked_bai.c")
    if engine.get("manual_locus_review") == "table-step-v1":
        required.add("lib/newpat_scientific/locus_review.py")
    if engine.get("caller_coordination") == "caller-coordination-v1":
        required.add("lib/newpat_scientific/coordination.py")
    if engine.get("desktop_scheduling") == "step-budget-v1":
        required.add("lib/newpat_scientific/desktop_scheduling.py")
    if engine.get("experimental_index_reuse") == "session-bai-v1":
        required.add("lib/newpat_scientific/index_reuse.py")
    if engine.get("experimental_caller_overlap") == "fixed-grant-caller-overlap-v1":
        required.add("lib/newpat_scientific/caller_budget.py")
    if set(hashes) != required or any(not re.fullmatch(r"[0-9a-f]{64}", digest) for digest in hashes.values()):
        raise ValidationError("Hash del codice di preparazione incompleti o non validi.")
    commands = record["commands"]
    if len(commands) != 1:
        raise ValidationError(f"Attesa un'unica invocazione completa del motore {workflow}.")
    argv = commands[0]["argv"]
    compose_paths = [argv[index + 1].replace("\\", "/")
                     for index, value in enumerate(argv[:-1]) if value == "-f"]
    if (len(compose_paths) != 1 or not compose_paths[0].endswith("/engine-compose.json")
            or "/opt/newpat/engine/main.py" not in argv or "execute" not in argv
            or argv[argv.index("execute") + 1:argv.index("execute") + 2] != [workflow]):
        raise ValidationError("La CLI non sta usando esclusivamente il motore incorporato.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", help="nome opzionale di una nuova esecuzione")
    args = parser.parse_args()
    layout = ProjectLayout.discover()
    try:
        if layout.project_dir != Path(__file__).resolve().parents[1]:
            raise ValidationError(
                "Usare la venv di questa repository e verificare NEWPAT_PROJECT_DIR."
            )
        fixture = layout.project_dir / "tests" / "fixtures" / "contamination"
        inputs = [
            fixture / "samples" / name
            for name in ("NoRatio.tsv", "WithRatio.TXT", "NoSites.txt")
        ]
        originals = {path: path.read_bytes() for path in inputs}
        run_dir = Workflows(layout, self_test_runner(layout)).contamination(
            inputs=inputs, panel=fixture / "DNP_list.txt", run_name=args.run_name
        )
        print(f"Risultati del test: {run_dir}", flush=True)
        for path in inputs:
            if path.read_bytes() != originals[path]:
                raise ValidationError(f"Input originale modificato: {path.name}")
        check_outputs(run_dir)
        check_bundled_run(run_dir, layout)
    except (NewPatError, OSError) as exc:
        print(f"Verifica Contamination fallita: {exc}", file=sys.stderr)
        return 1
    print("Verifica Contamination superata: riepilogo e valori per sito attesi.")
    print("Con/senza ratio: 5 siti, media 0.03 (3%), SD sqrt(0.00075).")
    print("Campione senza siti informativi: conteggio 0, media e SD NA.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
