"""Check the installed 1.0 on an artificial family outside the timed version pairs."""
import math
from functools import partial
from pathlib import Path
import sys

from downstream import MODULES, RUN_NAME
import field_benchmark as bench


def _number(value):
    bench.require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                  "Misura non valida nel controllo della famiglia sintetica.")
    return value


def run(app: Path, session: Path, *, deadline=None) -> dict:
    """Keep local artifacts in a fresh directory and export only fixed, numeric fields."""
    app = app.resolve(strict=True)
    session.mkdir(parents=True)
    session = session.resolve()
    (session / "data").mkdir()
    previous = sys.path.copy()
    try:
        sys.path[:0] = [str(app / "src"), str(app / "scripts/acceptance")]
        install, _, _ = bench.installation(app, session)
        bench.require(install.version.startswith("1.0."), "Il controllo sintetico richiede NewPat 1.0.")
        execute = bench.execute_wave if deadline is None else partial(bench.execute_wave, deadline=deadline)
        result = bench.run_downstream(install, session, execute_wave=execute,
                                      check_client_identity=bench.check_client_identity)
        bench.verify_installation(install)
    finally:
        sys.path[:] = previous

    bench.require_no_oom(bench.read_run_metrics(session / "runs" / RUN_NAME))
    bench.require(result["name"] == RUN_NAME and result["status"] == "PASS" and result["fetal_sex"] == "M",
                  "Controllo della famiglia sintetica incompleto.")
    return {
        "status": "PASS",
        "wall_seconds": _number(result["wall_seconds"]),
        "step_seconds": {name: _number(result["step_seconds"][name]) for name in MODULES},
        "maternal_contamination_percent": _number(result["maternal_contamination_percent"]),
        "prenatal_fetal_fraction_percent": _number(result["prenatal_fetal_fraction_percent"]),
        "postnatal_cpi": _number(result["postnatal_cpi"]),
    }
