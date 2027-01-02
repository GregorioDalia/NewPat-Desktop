"""One private SHA-256 trial over the original compressed BAM bytes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from newpat_scientific.scratch import _screen_report, file_identity


def run(root, output, mode):
    tool = Path(os.environ["PERF26_TOOLS"]) / "hash-index"
    bam = root / "sample_0001.bam"
    stamp = file_identity(bam)
    if any(output.iterdir()):
        raise FileExistsError("Expected a fresh output directory")
    with tempfile.TemporaryDirectory(dir=output) as temp:
        stage = Path(temp)
        bai, screen = stage / "private.bai", stage / "screen"
        result = subprocess.check_output(
            [tool, mode, "index", "2", bai, screen, bam], text=True, timeout=180)
        digest, index_bytes, reads, probe, overlap, index_time, total_time = result.split()
        if len(bytes.fromhex(digest)) != 32 or int(index_bytes) < stamp[1]:
            raise RuntimeError("Incomplete BAM fingerprint")
        with bai.open("rb") as stream:
            index_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        evidence = dict(bam_sha256=digest, bai_sha256=index_digest, bai_bytes=bai.stat().st_size,
                        screen=_screen_report(screen)["result"])
        phases = dict(index_and_fingerprint=float(total_time), index=float(index_time))
        if mode == "ordinary":
            phases["separate_sha256"] = phases["index_and_fingerprint"] - phases["index"]
        io = dict(index_bytes=int(index_bytes), index_reads=int(reads), eof_probe_bytes=int(probe),
                  overlap_bytes=int(overlap), separate_bytes=stamp[1] if mode == "ordinary" else 0)
        report = stage / "result.json"
        report.write_text(json.dumps(dict(evidence=evidence, phases=phases, source_io=io)))
        if file_identity(bam) != stamp:
            raise RuntimeError("BAM changed during fingerprint trial")
        report.rename(output / report.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("mode", choices=("ordinary", "integrated"))
    args = parser.parse_args()
    run(args.root, args.output, args.mode)
