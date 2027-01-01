"""Compare results from the same scientific oracle suite on native AMD64 and ARM64."""

import argparse
import json
import math
from pathlib import Path
import subprocess

from native_evidence import NativeEvidenceError, verify_report
from compare_samtools import check_fingerprints, compare_samtools


def caller_result(evidence):
    record = json.loads((evidence / "caller-overlap.json").read_bytes())
    if (not isinstance(record, dict) or type(record.get("schema_version")) is not int
            or record["schema_version"] != 1 or record.get("index_actions") != ["generated", "reused"]):
        raise NativeEvidenceError("Missing or invalid single-experiment index evidence")
    admitted, seconds = record.get("admitted"), record.get("overlap_seconds")
    reason = record.get("reason")
    if (type(admitted) is not bool or type(seconds) not in (int, float) or not math.isfinite(seconds)
            or seconds < 0 or admitted != (seconds > 0) or admitted != (reason == "admitted")):
        raise NativeEvidenceError("Inconsistent caller admission and observed overlap")
    if admitted:
        return True, "overlap observed"
    if reason not in ("insufficient-fixed-capacity", "caller-minimum-exceeds-share", "snp-estimate-exceeds-share",
                      "runtime-worker-ceiling", "runtime-capacity-or-dnp-estimate-unavailable"):
        raise NativeEvidenceError("Unexpected caller fallback for the qualification fixture")
    return False, f"ordinary plan ({reason})"


def compare_reports(directory, commit, *, caller_overlap=False, samtools=False):
    reports = []
    caller_results = []
    comparisons = []
    fingerprints = []
    for arch, machine in (("amd64", "x86_64"), ("arm64", "aarch64")):
        evidence = directory / f"scientific-oracles-{arch}"
        if (evidence / "source-commit").read_text().strip() != commit:
            raise NativeEvidenceError(f"The {arch} report belongs to a different checkout")
        architecture = (evidence / "architecture.txt").read_text().splitlines()
        if architecture != [f"runner={machine}", f"image=linux/{arch}", f"R={machine}"]:
            raise NativeEvidenceError(f"The {arch} evidence does not identify a matching native environment")
        raw = (evidence / "native-r.json").read_bytes()
        verify_report(raw, commit)
        reports.append(json.loads(raw))
        if samtools:
            detail, files = compare_samtools(evidence, commit, reports[-1])
            comparisons.append(f"{arch} {detail}")
            fingerprints.append(files)
        if caller_overlap:
            admitted, detail = caller_result(evidence)
            caller_results.append((admitted, f"{arch} {detail}"))

    baseline, candidate = reports
    for version in ("r_version", "samtools_version"):
        if baseline[version] != candidate[version]:
            raise NativeEvidenceError(f"Native tool versions differ for {version}")
    cases = [{row["case"] for row in report["subcases"]} for report in reports]
    if cases[0] != cases[1]:
        raise NativeEvidenceError("The architectures exercised different scientific oracle subcases")
    summary = (f"Both native images passed {baseline['tests_run']} tests with the same "
            f"{len(cases[0])} subcases at `{commit}`. "
            f"{baseline['r_version']}, samtools {baseline['samtools_version']}.")
    if caller_results:
        if not any(admitted for admitted, _ in caller_results):
            raise NativeEvidenceError("Neither native runner exercised concurrent callers")
        summary += " Single-experiment callers — " + ", ".join(detail for _, detail in caller_results) + "."
    if samtools:
        counts = check_fingerprints(*fingerprints, context="AMD64 and ARM64")
        comparisons.append(f"AMD64 and ARM64 agreed on {counts} across both samtools versions.")
    return "\n\n".join([summary, *comparisons])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory with both architecture-specific evidence artifacts")
    parser.add_argument("--caller-overlap", action="store_true", help="Require scheduling evidence from both images")
    parser.add_argument("--samtools", action="store_true", help="Require paired native samtools reports on each runner")
    args = parser.parse_args()
    print(compare_reports(args.directory, subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                          caller_overlap=args.caller_overlap, samtools=args.samtools))
