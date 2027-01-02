"""Measure Linux I/O after the trial has waited for all its children."""
import runpy
import sys
from pathlib import Path


if __name__ == "__main__":
    destination = Path(sys.argv[1])
    sys.argv = sys.argv[2:]
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise
    # Reading our own counters also works on hosts that restrict /proc/PID/io.
    # This file goes outside the trial tree, after taking the reading.
    counters = Path("/proc/self/io").read_bytes()
    destination.write_bytes(counters)
