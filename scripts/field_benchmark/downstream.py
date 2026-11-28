"""One short installed-workflow check using only artificial count tables."""
from __future__ import annotations

from datetime import datetime
import json
import math


RUN_NAME = "synthetic-family"
MODULES = ("contamination", "cpi", "cpin", "fetal-sex")


def prepare_arguments(app, directory):
    from newpat.desktop.examples import save_example_data

    directory.mkdir()
    trio = save_example_data(app, directory, "it")
    # Counts chosen independently of the family. The expected ratios are
    # X/A = 2/6, Y/A = 12/6 and Y/X = 12/2 (result M under defaults).
    dnp = directory / "synthetic_maternal_dnp.txt"
    dnp.write_text(
        "chr\tpos1\tpos2\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
        "chr1\t2\t3\tAC\tGT\t94\t6\t0\t100\n"
        "chrX\t2\t3\tAC\tGT\t98\t2\t0\t100\n",
        encoding="ascii",
    )
    y = directory / "synthetic_maternal_y.txt"
    y.write_text(
        "chr\tpos\tREF\tALT\tN_REF\tN_ALT\tN_Other\ttotal_count\n"
        "chrY\t2\tA\tG\t12\t0\t0\t12\n",
        encoding="ascii",
    )
    args = ["workflow", "analyze", "--caller", "tables", "--dnp-analyses", "contamination,cpi,cpin",
            "--dnp-popfreq", trio / "frequencies/dnp.tsv", "--dnp-contamination-panel", trio / "panels/dnp-full.tsv",
            "--pair", "pair", "mother", "father", "--trio", "trio", "mother", "father", "child",
            "--fetal-sex", "synthMaternal", dnp, y, "--run-name", RUN_NAME]
    for sample in ("mother", "father", "child"):
        args += ["--dnp-table", sample, trio / "counts/dnp" / (sample + ".txt")]
    return args


def check_results(root, state):
    from installed_workflows import check_positive_curves, number, require, table

    steps = {step["workflow"]: step for step in state["steps"]}
    step_seconds = {}
    for name, step in steps.items():
        elapsed = datetime.fromisoformat(step["finished_utc"]) - datetime.fromisoformat(step["started_utc"])
        step_seconds[name] = round(elapsed.total_seconds(), 3)

    def summary(module, delimiter="\t"):
        return table(root / steps[module]["artifacts"]["summary"]["path"], delimiter)

    rows = summary("contamination")
    profiles = {row["individuo"]: row for row in rows}
    artifacts = steps["contamination"]["artifacts"]["contamination-tables"]
    names = {item["sample"]: item["native_name"] for item in artifacts}
    require(set(names) == {"dnp_mother", "dnp_father", "dnp_child"} and
            len(rows) == len(profiles) == 3 and set(profiles) == set(names.values()),
            "Contamination: campioni sintetici mancanti o scambiati.")
    mother = profiles[names["dnp_mother"]]
    number(mother["informative_sites"], 3, "Siti informativi materni")
    number(mother["mean_contamination"], .04, "Contaminazione materna")
    for sample in ("dnp_father", "dnp_child"):
        other = profiles[names[sample]]
        number(other["informative_sites"], 0, "Siti informativi di " + sample)
        require(other["mean_contamination"] == "NA", "Contaminazione inattesa in " + sample)

    prenatal, = summary("cpi", ",")
    for key, expected in (("N_sites_mother", 3), ("N_sites_father", 3),
                          ("Median_fetal_fraction_percent", 8), ("CPI_medianFF", .903)):
        number(prenatal[key], expected, "CPI prenatale " + key)
    prenatal_dir = root / "steps" / steps["cpi"]["id"] / "output"
    check_positive_curves(prenatal_dir / "curves", cutoffs=False)
    postnatal, = summary("cpin")
    for key, expected in (("N_sites", 3), ("N_hom_het", 3), ("Matching_sites", 3),
                          ("Mismatching_sites", 0), ("CPI", 8), ("Log10_CPI", math.log10(8))):
        number(postnatal[key], expected, "CPI postnatale " + key)
    sex, = summary("fetal-sex")
    require(sex["Fetal_sex"] == "M", "Esito inatteso per il caso sintetico del sesso fetale.")
    for key, expected in (("Fetal_reads_A", 6), ("Fetal_reads_X", 2), ("Reads_Y", 12),
                          ("Ratio_A", 1/3), ("Ratio_B", 2), ("Ratio_C", 6)):
        number(sex[key], expected, key)
    return {
        "step_seconds": step_seconds,
        "maternal_contamination_percent": round(100 * float(mother["mean_contamination"]), 6),
        "prenatal_fetal_fraction_percent": float(prenatal["Median_fetal_fraction_percent"]),
        "postnatal_cpi": float(postnatal["CPI"]),
        "fetal_sex": sex["Fetal_sex"],
    }


def run_downstream(install, session, *, execute_wave, check_client_identity):
    from installed_suite import verify_run
    from installed_workflows import check_plan

    arguments = prepare_arguments(install.app, session / "family-inputs")
    cmd = [*install.cli, "--data-dir", session / "data", "--runs-dir", session / "runs",
           "--performance-diagnostics", "--execution-mode", "auto", *arguments]
    completed, elapsed = execute_wave(install, session, [(RUN_NAME, cmd)])
    if completed[RUN_NAME][0]:
        raise RuntimeError(f"Workflow famiglia sintetica fallito. Consultare {RUN_NAME}.log.")
    run = session / "runs" / RUN_NAME
    try:
        verify_run(run, install.image)
        check_client_identity(json.loads((run / "run.json").read_bytes()), install)
        root, _, state = check_plan(run, MODULES)
        result = check_results(root, state)
    except AssertionError as exc:
        raise ValueError(f"Risultato inatteso nella famiglia sintetica: {exc}") from exc
    return {"name": RUN_NAME, "status": "PASS", "wall_seconds": elapsed, **result}
