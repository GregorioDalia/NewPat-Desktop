"""One private acquisition trial on a disposable timing fixture. Never used by the app."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from newpat_scientific import dnp_pileup as pool, panels, scratch, snp
from newpat_scientific.parallel import Cancelled, cancellation_handlers, wait_for_pool_change
from newpat_scientific.settings import defaults, samtools_options, validate_call_acquisition


CALLERS = {"dnp": ("dnp",), "snp": ("snp",), "both": ("dnp", "snp")}
LIMIT = 576 * 1024**2


def targets(root, stage, callers, lengths):
    beds = {}
    for caller in callers:
        bed = stage / f"{caller}.bed"
        if caller == "dnp":
            rows = panels.read_dnp_list(root / "dnp.tsv", contigs=lengths)
            windows = [(r.chromosome, r.pos1 - 1, r.pos2 + 1) for r in rows]
            bed.write_text("".join(f"{chrom}\t{first-1}\t{last}\n" for chrom, first, last in windows))
        else:
            rows = panels.read_snp_list(root / "snp.tsv", contigs=lengths)
            windows = [(r.chromosome, r.position - 1, r.position + 1) for r in rows]
            panels.write_snp_bed([(r.chromosome, r.position) for r in rows], bed)
        beds[caller] = (bed, panels.require_reference_windows(lengths, windows), windows)
    return beds


def command(tool, reference, caller, bed):
    workflow = caller + "-call"
    validate_call_acquisition(workflow, defaults(workflow))
    return [str(tool), "mpileup", "-l", str(bed), "-f", str(reference),
            *pool.MPILEUP_OPTIONS, *samtools_options(workflow)]


def fused(tools, bam, reference, beds, stage, cancel):
    """The first caller builds the BAI. A second caller reads a bounded pipe."""
    children = []
    env = dict(os.environ, PERF25_INDEX=str(stage / "private.bai"))
    env.pop("PERF25_PIPE", None)
    first = next(iter(beds))
    limit = ["prlimit", f"--as={LIMIT}", "--core=0", "--"]
    try:
        with ExitStack() as stack:
            descriptors = ()
            if len(beds) == 2:
                cancel.check()
                out = stack.enter_context((stage / "snp.pileup").open("xb"))
                args = command(tools / "samtools", reference, "snp", beds["snp"][0])
                reader = subprocess.Popen([*limit, *args, "-"], stdin=subprocess.PIPE, stdout=out)
                children.append((reader, time.monotonic()))
                stack.callback(reader.stdin.close)
                fd = reader.stdin.fileno()
                descriptors = (fd,)
                env["PERF25_PIPE"] = str(fd)
            cancel.check()
            out = stack.enter_context((stage / f"{first}.pileup").open("xb"))
            args = command(tools / "scan", reference, first, beds[first][0])
            writer = subprocess.Popen([*limit, *args, str(bam)], stdin=subprocess.DEVNULL, stdout=out,
                                      pass_fds=descriptors, env=env)
            children.append((writer, time.monotonic()))
        # No write end in the parent, including when a reader fails before startup.
        while True:
            cancel.check()
            active = []
            for child, _ in children:
                status = child.poll()
                if status is None:
                    active.append(child)
                elif status:
                    raise RuntimeError(f"Integrated acquisition failed ({status})")
            if not active:
                break
            wait_for_pool_change(active)
    finally:
        pool._stop_processes(children)


def oracle(tools, bam, reference, beds, stage, cancel):
    """Use a separate stock indexer and full ordered scans without a region iterator."""
    tool = tools / "samtools"
    pool._execute([tool, "index", "-b", "-o", stage / "private.bai", bam], subprocess.DEVNULL, cancel)
    for caller, (bed, _, _) in beds.items():
        with (stage / f"{caller}.pileup").open("xb") as out:
            pool._execute([*command(tool, reference, caller, bed), bam], out, cancel)
    return ["ordered"] * len(beds)


def ordinary(tools, bam, reference, beds, stage, cancel, sequences, maps):
    """Use NewPat's managed BAI and acquisition primitives after the shared input gate."""
    strategies = []
    # Keep the same command spelling as SNP. The overlap proof binds both
    # the binary identity and the exact predicate, including argv[0].
    tool = "samtools"
    # Only redirect the image-specific binary locations. The companion must
    # match the samtools digest and its report must bind to this fresh BAI.
    with (patch.object(scratch, "_CHECKED_BAI", tools / "checked-bai"),
          patch.dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"]),
          scratch.shared_input_indexes(stage)):
        for caller, (bed, selected, windows) in beds.items():
            cancel.check()
            contigs = [chrom for chrom in sequences if chrom in selected]
            regions = pool.bounded_regions(windows, sequences)
            plan = pool._budget(dict(mode="auto", workers=min(4, len(contigs)), index_thread_limit=4,
                                     worker_ceiling=4, cpu_limit=4, acquisition_pool_budget_mib=2304,
                                     memory_per_worker_mib=576))
            plan.update(planned_workers=plan["workers"], pool_rss_limit_mib=2304)
            extra = (pool._index_extra_threads(pool._index_thread_limit(plan), 1)
                     if bam.stat().st_size >= pool._SCAN_MIN_BYTES else 0)
            index = scratch.prepare_alignment_index(
                bam, sequences, lambda args: pool._execute(args, subprocess.DEVNULL, cancel)["returncode"],
                samtools=tool, cancelled=cancel.requested, extra_threads=extra, screen_pairs=len(contigs) > 1)
            if index["action"] != ("reused" if strategies else "generated"):
                raise RuntimeError("Unexpected private index lifetime")
            output = stage / f"{caller}.pileup"
            metadata = stage / f"{caller}.json"
            doc = dict(parallel=plan, processes=[], contigs=contigs, alignment_index=index, regions=regions)
            cmd = command(tool, reference, caller, bed)
            if caller == "snp":
                if len(contigs) == 1:
                    plan["reason"] = "single-chromosome"
                snp._acquire_pileup([*cmd, str(bam)], output, cancel, doc, metadata)
                strategies.append(doc["index_access"])
                continue
            sample = dict(sample_id=bam.stem, alignment_index=index)
            doc["mpileup_options"] = [*pool.MPILEUP_OPTIONS, *samtools_options("dnp-call")]
            with output.open("xb") as out:
                if len(contigs) == 1:
                    inputs, access = pool._scan_inputs([bam], [sample], bed, stage, tool, cancel, doc)
                    pool._execute([*cmd, *inputs], out, cancel)
                    if inputs != [bam]:
                        inputs[0].unlink()
                    strategies.append(access)
                    continue
                with pool.direct_alignment_indexes([bam], [index]) as indexes:
                    reason = pool._region_blocker([bam], [sample], bed, windows, contigs, tool, cancel,
                                                  doc, indexes, stage, metadata)
                    if reason:
                        pool._execute([*cmd, bam], out, cancel)
                        strategies.append("sequential-scan")
                    else:
                        pool._parallel_chromosomes(contigs, [*cmd, "-X"], stage, out, cancel, doc, metadata,
                                                   inputs=(str(bam), *indexes), regions=regions, maps=maps)
                        strategies.append("private-alignment-index")
        shutil.copyfile(index["path"], stage / "private.bai")
    return strategies


def acquire(root, tools, callers, mode, destination, *, writer=None):
    """Only publish a complete, verified group of private files inside the trial."""
    bam = root / "sample_0001.bam"
    ref = root / "reference.fa"
    fai = root / "reference.fa.fai"
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    watched = [bam, ref, fai, *(root / f"{c}.tsv" for c in callers)]

    def identities():
        return [scratch.file_identity(path) for path in watched]

    before = identities()
    with cancellation_handlers() as cancel, tempfile.TemporaryDirectory(
            prefix=".trial-", dir=destination.parent) as temp:
        stage = Path(temp) / "output"
        stage.mkdir()
        lengths = panels.reference_lengths(fai)
        scratch.verify_reference_indexes(ref, fai, cancelled=cancel.requested)
        beds = targets(root, stage, callers, lengths)
        header = stage / "header.sam"
        with header.open("xb") as out:
            pool._execute([tools / "samtools", "view", "--no-PG", "-H", bam], out, cancel)
        md5s = {}
        sequences, ordered = panels.read_bam_dictionary(header, bam, md5s=md5s)
        for _, selected, _ in beds.values():
            panels.require_bam_targets(bam, sequences, selected, lengths)
        if not ordered or not scratch.bam_uses_bai(sequences) or md5s:
            raise ValueError("Outside the synthetic BAI probe's scope")
        maps = pool._DnpMaps(writer, minimum_bytes=32 * 1024**2) if writer else None
        start = time.monotonic()
        if mode == "fused":
            fused(tools, bam, ref, beds, stage, cancel)
            strategies = ["integrated"] * len(callers)
        elif mode == "oracle":
            strategies = oracle(tools, bam, ref, beds, stage, cancel)
        else:
            strategies = ordinary(tools, bam, ref, beds, stage, cancel, sequences, maps)
        elapsed = time.monotonic() - start
        cancel.check()
        if before != identities():
            raise RuntimeError("Input changed during acquisition")
        if (stage / "private.bai").stat().st_size == 0:
            raise RuntimeError("Empty BAI")
        for caller in callers:
            with (stage / f"{caller}.pileup").open("rb") as stream:
                if os.fstat(stream.fileno()).st_size:
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        raise RuntimeError("Incomplete pileup")
        (stage / "metrics.json").write_text(json.dumps(dict(seconds=elapsed, strategies=strategies)))
        if maps is not None:
            maps.send([stage / "dnp.pileup"], sys.stdout.buffer)
        cancel.check()
        stage.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("tools", type=Path)
    parser.add_argument("callers", choices=CALLERS)
    parser.add_argument("mode", choices=("ordinary", "fused", "oracle"))
    parser.add_argument("destination", type=Path)
    parser.add_argument("--stream-index", type=Path)
    args = parser.parse_args()
    try:
        acquire(args.fixture.resolve(), args.tools.resolve(), CALLERS[args.callers], args.mode,
                args.destination.absolute(), writer=args.stream_index)
    except Cancelled as exc:
        return 128 + exc.signum
    return 0


if __name__ == "__main__":
    sys.exit(main())
