"""Host prerequisite probe; packaged-image CI separately forbids native skips."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


def native_r_availability():
    executable = shutil.which("Rscript")
    if executable is None:
        return False, "R runtime is unavailable; native regressions run in scientific-image CI"
    packages = ("argparse", "optparse", "dplyr", "ggplot2", "jsonlite", "readxl", "patchwork", "stringr", "tidyr")
    expression = ("packages <- c(" + ",".join(f'"{name}"' for name in packages) + "); "
                  "missing <- packages[!vapply(packages, requireNamespace, logical(1), quietly=TRUE)]; "
                  "if (length(missing)) { cat(paste(missing, collapse=', ')); quit(status=1) }")
    try:
        result = subprocess.run([executable, "--vanilla", "-e", expression], capture_output=True,
                                text=True, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"R prerequisite probe failed: {type(exc).__name__}; scientific-image CI is mandatory"
    if result.returncode:
        detail = result.stdout.strip() or "R package loading failed"
        return False, f"Host R lacks scientific prerequisites: {detail}; native regressions run in scientific-image CI"
    return True, "Complete native R prerequisites available"


NATIVE_R_AVAILABLE, NATIVE_R_REASON = native_r_availability()


def comparison_files(case, files, *, share=False):
    """Keep exact bytes for selected synthetic fixtures between two native runs."""
    destination = os.environ.get("NEWPAT_SAMTOOLS_EVIDENCE")
    if not destination:
        return
    records = {}
    for label, path in files.items():
        if share:
            # BAM/CRAM headers can contain tool versions and temporary paths.
            # ZIP timestamps also vary. Replay the candidate bytes before analysis.
            frozen = Path(os.environ["NEWPAT_SAMTOOLS_INPUTS"]) / f"{case}-{label}"
            if os.environ["NEWPAT_SAMTOOLS_MODE"] == "capture":
                with frozen.open("xb") as target, path.open("rb") as source:
                    shutil.copyfileobj(source, target)
            elif os.environ["NEWPAT_SAMTOOLS_MODE"] == "replay":
                shutil.copyfile(frozen, path)
            else:
                raise ValueError("Invalid samtools comparison mode")
        data = path.read_bytes()
        if not data:
            raise ValueError(f"Empty comparison file in {case}/{label}")
        records[label] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    with (Path(destination) / (case + ".json")).open("x", encoding="utf-8") as handle:
        json.dump(records, handle, sort_keys=True)
