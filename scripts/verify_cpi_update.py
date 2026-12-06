"""Run the real CPI workflow and check its synthetic numeric regression cases."""

from __future__ import annotations

import argparse
import csv
import math
import sys
import tempfile
from pathlib import Path

# Embedded Python excludes the script directory from its default search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from acceptance.installed_models import (
    PRENATAL_EXAMPLE_EPSILON, check_prenatal_example, copy_prenatal_fixtures, prenatal_outputs,
)
from newpat.errors import NewPatError, ValidationError
from newpat.experiments.runner import DockerComposeRunner
from newpat.experiments.workflows import Workflows
from newpat.paths import ProjectLayout
from verify_contamination_update import check_bundled_run


EXPECTED_INFORMATIVE = {
    "N_sites_mother": 3,
    "N_sites_father": 3,
    "Median_fetal_fraction_raw": 0.06,
    "Median_fetal_fraction_percent": 6,
    "Max_logCPI": 1.301,
    "Min_logCPI": 0.301,
    "Median_logCPI": 0.602,
    "Mean_logCPI": 0.735,
    "CPI_medianFF": 0.602,
}
INFORMATIVE_PAIR = "MotherInformative-FatherInformative_DNPs"
NO_SITES_PAIR = "MotherNoSites-FatherNoSites_DNPs"


def check_number(row: dict[str, str], column: str, expected: float) -> None:
    value = row.get(column)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{row['Pair']}: {column} non numerico: {value!r}") from exc
    if not math.isfinite(number) or not math.isclose(
        number, expected, rel_tol=0, abs_tol=1e-9
    ):
        raise ValidationError(
            f"{row['Pair']}: {column}={value}, atteso {expected}"
        )


def check_outputs(run_dir: Path, expected_cutoff: str) -> None:
    summary = run_dir / "output" / "Summary_FetalFraction_CPI.csv"
    with summary.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    expected_pairs = {INFORMATIVE_PAIR, NO_SITES_PAIR}
    if len(rows) != 2 or {row.get("Pair") for row in rows} != expected_pairs:
        raise ValidationError("Il CSV deve contenere esattamente le due coppie di test.")
    by_pair = {row["Pair"]: row for row in rows}
    for row in rows:
        if row.get("Cutoff") != expected_cutoff:
            raise ValidationError(f"{row['Pair']}: pannello Cutoff inatteso.")
        if row.get("Marker_type") != "DNP":
            raise ValidationError(f"{row['Pair']}: tipo di marcatore inatteso.")
        check_number(row, "Min_fetal_reads", 2)
        check_number(row, "Error_constant", 0.00008923)

    for column, expected in EXPECTED_INFORMATIVE.items():
        check_number(by_pair[INFORMATIVE_PAIR], column, expected)

    no_sites = by_pair[NO_SITES_PAIR]
    for column in ("N_sites_mother", "N_sites_father"):
        check_number(no_sites, column, 0)
    for column in EXPECTED_INFORMATIVE:
        if column not in ("N_sites_mother", "N_sites_father"):
            if no_sites.get(column) != "NA":
                raise ValidationError(
                    f"{NO_SITES_PAIR}: {column} deve essere NA, "
                    f"ottenuto {no_sites.get(column)!r}"
                )

    for name in (
        f"{INFORMATIVE_PAIR}_CPIplot.pdf",
        f"{NO_SITES_PAIR}_CPIplot.pdf",
        "All_CPIplots.pdf",
    ):
        pdf = run_dir / "output" / "plots" / name
        with pdf.open("rb") as handle:
            if handle.read(5) != b"%PDF-" or pdf.stat().st_size <= 5:
                raise ValidationError(f"PDF mancante o non valido: {pdf}")


def verify_prenatal_examples(workflow, layout, fixture, scratch, *, run_prefix=None):
    """Replay both 20-marker upstream examples through the installed client and engine."""
    copy_prenatal_fixtures(fixture, scratch)
    evidence = {}
    for marker in ("DNP", "SNP"):
        inputs = scratch / "inputs" / marker
        run = workflow.cpi(input_dir=inputs, pairs="A1:A1", mother_prefix="Mother", father_prefix="Father",
                           popfreq=inputs / "population_frequencies.txt", panel=inputs / "markers.txt",
                           err_const=PRENATAL_EXAMPLE_EPSILON[marker],
                           run_name=f"{run_prefix}-{marker.lower()}" if run_prefix else None)
        check_bundled_run(run, layout, workflow="cpi")
        check_prenatal_example(run, scratch, marker)
        evidence[marker] = {name: (run / "output" / name).read_text(encoding="utf-8")
                            for name in prenatal_outputs(marker)}
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", help="nome opzionale di una nuova esecuzione")
    args = parser.parse_args()
    layout = ProjectLayout.discover()
    script_project = Path(__file__).resolve().parents[1]
    try:
        if layout.project_dir != script_project:
            raise ValidationError(
                "Il pacchetto newpat o NEWPAT_PROJECT_DIR punta a un altro progetto. "
                "Usare la venv di questa repository e verificare l'installazione editable."
            )
        fixtures = layout.project_dir / "tests" / "fixtures" / "cpi"
        workflow = Workflows(layout, DockerComposeRunner(layout))
        run_dir = workflow.cpi(
            input_dir=fixtures / "samples",
            pairs="Informative:Informative,NoSites:NoSites",
            mother_prefix="Mother",
            father_prefix="Father",
            popfreq=fixtures / "pop_allFreq.txt",
            panel=fixtures / "DNP_list.txt",
            run_name=args.run_name,
        )
        print(f"Risultati del test: {run_dir}", flush=True)
        cutoff = str(layout.container_path(run_dir / "work" / "DNPpanel.txt"))
        check_outputs(run_dir, cutoff)
        check_bundled_run(run_dir, layout, workflow="cpi")
        with tempfile.TemporaryDirectory(prefix="prenatal-cpi-", dir=layout.data_dir) as scratch:
            verify_prenatal_examples(workflow, layout, layout.project_dir / "tests/fixtures/prenatal_cpi",
                                     Path(scratch), run_prefix=args.run_name)
    except (NewPatError, OSError) as exc:
        print(f"Verifica CPI fallita: {exc}", file=sys.stderr)
        return 1
    print("Verifica CPI superata: valori CSV attesi e tre PDF presenti.")
    print("Coppia informativa: 3 siti, frazione fetale 6%, CPI_medianFF (log10) 0.602.")
    print("Coppia senza siti informativi: conteggi 0 e stime NA.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
