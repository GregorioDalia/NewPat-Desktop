"""Verify the paired samtools/HTSlib runs and their selected files on both architectures."""

import hashlib
import json
import re

from native_evidence import require, verify_report


BASELINE = "1.21+htslib-1.21"
CANDIDATE = "1.25+htslib-1.25"
MARKERS = ("dnp", "snp")
EXPECTED = {
    "timing-inputs": {"timing.bam", "reference.fa", "reference.fa.fai", "dnp.tsv", "snp.tsv"},
    "reference-inputs": {"sample_0001.bam", "reference.fa", "genome.zip", "genome.fa.gz", "dnp.tsv", "snp.tsv"},
    "alignment-inputs": {"genome.fa", "dnp.tsv", "snp.tsv",
                         *(f"sample_{i:04d}.{ext}" for i in (1, 2) for ext in ("bam", "cram"))},
    "family-inputs": {"genome.fa", "sample_0001.bam", "sample_0001.bam.bai",
                      *(marker + suffix + ".tsv" for marker in MARKERS
                        for suffix in ("", "-frequencies", "-contamination", "_father", "_child"))},
    "family": {"dnp", "snp", "sex", *(f"{m}_{step}" for m in MARKERS
                                    for step in ("contamination", "prenatal", "postnatal"))},
    **{f"timing-{m}": {"table", "pileup"} for m in MARKERS},
    **{f"{kind}-{m}-call": {"table", "pileup"} for kind in ("plain", "gzip", "zip") for m in MARKERS},
    **{name: {"dnp-1", "dnp-2", "snp_caseA-1", "snp_caseB-2", "snp-pileup-1", "snp-pileup-2"}
       for name in ("bam", "cram", "mixed")},
}


def read_fingerprints(folder):
    require({path.name for path in folder.glob("*.json")} == {case + ".json" for case in EXPECTED},
            "Incomplete samtools comparison case inventory")
    fingerprints = {}
    for case, names in EXPECTED.items():
        files = json.loads((folder / (case + ".json")).read_bytes())
        require(isinstance(files, dict) and files.keys() == names, f"Unexpected files in {case}")
        for label, item in files.items():
            require(isinstance(item, dict) and type(item.get("bytes")) is int and item["bytes"] > 0
                    and isinstance(item.get("sha256"), str) and re.fullmatch("[a-f0-9]{64}", item["sha256"]),
                    f"Malformed fingerprint in {case}/{label}")
            fingerprints[f"{case}/{label}"] = item
    return fingerprints


def check_fingerprints(left, right, context):
    """Compare two complete inventories validated by read_fingerprints."""
    changed = sorted(name for name in left if left[name] != right[name])
    require(not changed, f"Different {context} input or output bytes in " + ", ".join(changed))
    inputs = sum(len(files) for name, files in EXPECTED.items() if name.endswith("-inputs"))
    return f"{inputs} input and {len(left) - inputs} result fingerprints"


def compare_samtools(evidence, commit, candidate):
    baseline = evidence / "baseline"
    raw = (baseline / "native-r.json").read_bytes()
    verify_report(raw, commit)
    previous = json.loads(raw)
    require((previous["samtools_version"], candidate["samtools_version"]) == (BASELINE, CANDIDATE),
            "Unexpected samtools/HTSlib comparison pair")
    require(previous["r_version"] == candidate["r_version"], "R changed during samtools comparison")
    require({item["case"] for item in previous["subcases"]} == {item["case"] for item in candidate["subcases"]},
            "Different samtools oracle subcases")
    image = (evidence / "image-id").read_text().strip()
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", image) and (baseline / "image-id").read_text().strip() == image,
            "Samtools comparison requires the same image")
    binaries = [(folder / "samtools.sha256").read_text().strip() for folder in (baseline, evidence)]
    require(binaries[0] != binaries[1] and all(re.fullmatch("[a-f0-9]{64}", digest) for digest in binaries),
            "Missing or indistinguishable samtools binaries")
    left = read_fingerprints(baseline / "fingerprints")
    right = read_fingerprints(evidence / "fingerprints")
    counts = check_fingerprints(left, right, "samtools")
    summary = (f"{BASELINE} vs {CANDIDATE} in `{image}` passed the same suite. "
               f"{counts} matched exactly. Baseline report SHA-256 `{hashlib.sha256(raw).hexdigest()}`.")
    return summary, right
