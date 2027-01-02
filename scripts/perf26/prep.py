"""Private Linux experiment. Overlap only engine FASTA validation and BAI creation."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from unittest.mock import patch

from newpat_scientific import dnp_pileup, panels, scratch
from newpat_scientific.parallel import cancellation_handlers
from newpat_scientific.reference_index import verify_layout


def _pair(reference, index, mode, cancel):
    """Stop the peer on failure and always join before removing its private directory."""
    if mode == "ordinary":
        return reference(), index()
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            checks = pool.submit(reference)
            build = pool.submit(index)
            for future in as_completed((checks, build)):
                future.result()
        except BaseException:
            cancel.receive(signal.SIGTERM, None)
            raise
        return checks.result(), build.result()


def prepare(root, stage, tools, mode, cancel):
    bam = root / "sample_0001.bam"
    ref = root / "reference.fa"
    fai = root / "reference.fa.fai"
    original = {p: scratch.file_identity(p) for p in (bam, ref, fai)}
    samtools = str(tools / "samtools")
    phases = {}

    def execute(command):
        return dnp_pileup._execute(command, subprocess.DEVNULL, cancel)["returncode"]

    # Use the same verifier as the CLI's direct FASTA binding. This is measured
    # inside the command, independently of the scientific engine verification.
    start = time.monotonic()
    host = verify_layout(ref, fai, False, "en", cancelled=cancel.requested)
    phases["host_fasta"] = time.monotonic() - start
    start = time.monotonic()
    header = stage / "header.sam"
    with header.open("xb") as out:
        dnp_pileup._execute([samtools, "view", "--no-PG", "-H", bam], out, cancel)
    tags = {}
    sequences, ordered = panels.read_bam_dictionary(header, bam, md5s=tags)
    panels.require_bam_targets(bam, sequences, sequences, panels.reference_lengths(fai))
    if not ordered or not scratch.bam_uses_bai(sequences) or not sequences or tags.keys() != sequences.keys():
        raise ValueError("Expected the M5-tagged, coordinate-sorted preparation fixture")
    phases["header"] = time.monotonic() - start
    start = time.monotonic()
    scratch.verify_reference_md5(bam, tags, ref, stage, execute, samtools=samtools, cancelled=cancel.requested)
    phases["m5"] = time.monotonic() - start

    def engine():
        begin = time.monotonic()
        metrics = scratch.verify_reference_indexes(ref, fai, cancelled=cancel.requested)
        finish = time.monotonic()
        if metrics["reused"] or metrics["readers"] != 1 or metrics["bytes_read"] != ref.stat().st_size:
            raise ValueError("Expected a complete, fresh single-reader FASTA verification")
        marker, = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"]).glob("*.verified-fasta")
        if marker.read_text() != host:
            raise ValueError("Different client and engine FASTA digests")
        return begin, finish

    def index():
        begin = time.monotonic()
        info = scratch.prepare_alignment_index(bam, sequences, execute, samtools=samtools,
                                               extra_threads=4, screen_pairs=True, cancelled=cancel.requested)
        finish = time.monotonic()
        if info["action"] != "generated" or info["format"] != "BAI" or "pair_screen" not in info:
            raise ValueError("Expected a fresh checked BAI")
        return begin, finish, info

    start = time.monotonic()
    (a, b), (c, d, info) = _pair(engine, index, mode, cancel)
    phases.update(pair=time.monotonic() - start, engine_fasta=b-a, bai=d-c,
                  overlap=max(0.0, min(b, d) - max(a, c)))
    cancel.check()
    with Path(info["path"]).open("rb") as stream:
        bai = hashlib.file_digest(stream, "sha256").hexdigest()
    if any(scratch.file_identity(p) != stamp for p, stamp in original.items()):
        raise ValueError("Input changed during preparation")
    evidence = dict(fasta_sha256=host, fasta_bytes=ref.stat().st_size, fasta_readers=1,
                    bai_sha256=bai, bai_bytes=info["bytes"], m5_checked=len(tags),
                    screen=info["pair_screen"]["result"])
    return dict(evidence=evidence, phases=phases)


def run(root, output, tools, mode):
    if any(output.iterdir()):
        raise FileExistsError("Expected an empty experiment directory")
    with cancellation_handlers() as cancel, tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        # Resolve the production companion locally. Its samtools binding and
        # managed per-invocation cache checks are those of the scientific engine.
        with (patch.object(scratch, "_CHECKED_BAI", tools / "checked-bai"),
              patch.dict(os.environ, NEWPAT_SCRATCH_ROOT=str(stage)), scratch.shared_input_indexes()):
            result = prepare(root, stage, tools, mode, cancel)
        report = stage / "result.json"
        report.write_text(json.dumps(result))
        cancel.check()
        report.rename(output / report.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("mode", choices=("ordinary", "parallel"))
    args = parser.parse_args()
    run(args.root, args.output, Path(os.environ["PERF26_TOOLS"]), args.mode)
