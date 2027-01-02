"""Prepare SNPcall inputs inside the scientific image without desktop imports."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
import unicodedata

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from newpat_scientific import dnp_pileup as pileup_pool
from newpat_scientific import progress
from newpat_scientific.parallel import Cancelled, cancellation_handlers
from newpat_scientific.scratch import (
    bam_uses_bai, existing_alignment_index, prepare_alignment_index, verify_reference_indexes, verify_reference_md5,
)
from newpat_scientific.errors import ValidationError
from newpat_scientific.presentation import validate_request_presentation
from newpat_scientific.files import alignment_index_suffixes, cram_reference_options, require_file, require_sidecar, require_snp_pileup, write_input_report
from newpat_scientific.panels import (
    read_bam_dictionary, read_snp_list, reference_lengths, require_bam_targets, require_reference_windows,
    write_snp_bed, write_snp_list,
)
from newpat_scientific.settings import defaults, normalize_settings, samtools_options, settings_from_environment, validate_call_acquisition


REQUEST_FIELDS = {
    "schema_version", "workflow", "mode", "panel", "bam", "pileup", "reference",
    "work_dir", "out_dir",
}


@dataclass(frozen=True)
class SnpPreparation:
    preparation_command: list[str] | None
    native_arguments: list[str]
    generated_pileup: Path | None
    bam: Path | None
    target_lengths: dict[str, int]
    reference_lengths: dict[str, int]

    reference: Path | None = None
    regions: dict[str, str] | None = None

    def _bam_header(self, run_command, work_dir, cancelled=None):
        if self.bam is None:
            return 0, {}, False
        with TemporaryDirectory(prefix=".bam-header-", dir=work_dir) as directory:
            header = Path(directory) / "header.sam"
            code = run_command(["samtools", "view", "--no-PG", *cram_reference_options(self.bam, self.reference),
                                "-H", "-o", str(header), str(self.bam)])
            if code:
                return code, {}, False
            md5s = {}
            sequences, sorted_header = read_bam_dictionary(header, self.bam, md5s=md5s)
            require_bam_targets(self.bam, sequences, self.target_lengths, self.reference_lengths)
            verify_reference_md5(self.bam, md5s, self.reference, Path(directory), run_command, cancelled=cancelled)
        return 0, sequences, sorted_header

    def validate_bam(self, run_command: Callable[[list[str]], int], work_dir: Path) -> int:
        return self._bam_header(run_command, work_dir)[0]

    def plan_acquisition(self, run_command: Callable[[list[str]], int], work_dir: Path, *, cancelled=None
                         ) -> tuple[int, list[str] | None]:
        """Check the header once and retain the BAM target order for indexed mpileup."""
        code, sequences, sorted_header = self._bam_header(run_command, work_dir, cancelled)
        if code or self.bam is None:
            return code, None
        contigs = [name for name in sequences if name in self.target_lengths]
        reason = None
        if os.getenv("NEWPAT_EXECUTION_MODE") == "serial":
            reason = "requested-serial"
        elif os.getenv("NEWPAT_PARALLEL_CHILD") == "1" or os.getenv("NEWPAT_MAX_WORKERS") == "1":
            reason = "shared-worker-limit"
        elif self.bam.suffix.lower() == ".cram" and os.getenv("NEWPAT_INPUT_INDEX_DIR"):
            reason = "cram-sequential"
        elif not sorted_header or len(contigs) < 2:
            reason = "non-coordinate-header" if not sorted_header else "single-chromosome"
        elif any(name == "." or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in contigs):
            reason = "ambiguous-contig"
        largest = max(self.target_lengths.values())
        budget = None
        extra_threads = 0
        if reason in (None, "single-chromosome") and _needs_index_budget(self.bam, sequences):
            # Run the existing acquisition query early, before the private build.
            # A single target chromosome limits mpileup, not BAM decompression.
            with TemporaryDirectory(prefix=".index-budget-", dir=work_dir) as directory:
                target = Path(directory) / "budget.json"
                code = run_command([*_budget_command(len(contigs), largest), str(target)])
                if code:
                    return code, None
                try:
                    budget = json.loads(target.read_text(encoding="utf-8"))
                    if not isinstance(budget, dict):
                        raise ValueError("Expected an R budget object")
                    limit = pileup_pool._index_thread_limit(pileup_pool._budget(budget))
                except (OSError, ValueError, pileup_pool.PileupError) as exc:
                    raise ValidationError("Budget R non valido per l’indicizzazione SNP.") from exc
                extra_threads = pileup_pool._index_extra_threads(limit, 1)
        index_started = time.monotonic()
        index = prepare_alignment_index(self.bam, sequences, run_command, cancelled=cancelled,
                                        extra_threads=extra_threads, screen_pairs=reason is None)
        index_seconds = time.monotonic() - index_started
        metadata = work_dir / "snp-acquisition.json"
        plan = {"strategy": "sequential-scan" if reason else "planning", "contigs": contigs,
                "index_access": "sequential-scan" if reason else None, "external_indexes_used": False,
                "largest_target_length": largest,
                "parallel": {"reason": reason or "planning", "workers": 1,
                             "observed_max_processes": None, "measurement": "direct-command-unmeasured"
                             if reason else "awaiting-supervisor"}, "processes": []}
        if budget is not None:
            plan["parallel"]["budget"] = budget
        if index:
            if index["action"] == "generated" and index["format"] == "BAI":
                index["extra_threads"] = extra_threads
            if not reason and self.bam.suffix.lower() == ".bam" and self.regions:
                plan["regions"] = self.regions
            plan["alignment_index"] = index
            plan["external_indexes_selected"] = index["action"] == "external"
            plan["alignment_index_seconds"] = index_seconds
        pileup_pool._write_json(metadata, plan)
        if reason and not (sorted_header and pileup_pool.can_select_for_scan(self.bam, index)):
            return 0, self.preparation_command
        return 0, [sys.executable, str(Path(__file__).resolve()), str(metadata), *self.preparation_command[2:]]


def _needs_index_budget(bam, sequences):
    from newpat_scientific.snp_parallel import _fixed_single_worker

    if (os.name != "posix" or not os.getenv("NEWPAT_INPUT_INDEX_DIR") or bam.suffix.lower() != ".bam"
            or not bam_uses_bai(sequences) or bam.stat().st_size < pileup_pool._SCAN_MIN_BYTES
            or _fixed_single_worker()):
        return False
    with existing_alignment_index(bam) as private:
        return private is None


# Use the same R function as the other engine phases for cgroups, affinity,
# explicit limits, nested workers and the fixed desktop capacity document.
_R_BUDGET = """
a <- commandArgs(trailingOnly=TRUE)
source(a[[1]])
p <- newpat_parallel_budget(as.integer(a[[2]]), memory_mib=as.numeric(a[[3]]))
if (length(a) == 4L) p$index_thread_limit <- newpat_parallel_budget(p$worker_ceiling)$workers
cat(jsonlite::toJSON(p, auto_unbox=TRUE, null="null"), file=if (length(a) == 4L) a[[4]] else "")
"""


def _worker_estimate(largest):
    # Allow for reference expansion and scratch/reader buffers per samtools.
    return max(256, 2 * (64 + (largest + 1048575) // 1048576))


def _budget_command(tasks, largest):
    return ["Rscript", "--vanilla", "-e", _R_BUDGET, str(Path(__file__).with_name("parallel.R")),
            str(tasks), str(_worker_estimate(largest))]


class _PoolMemoryLimit(RuntimeError):
    pass


def _check_pool_rss(processes, limit_mib):
    """Yield to the original scan if live samtools exceed the pool's allowance."""
    rss_kib = 0
    for process in processes:
        if process.poll() is not None:
            continue
        try:
            status = Path(f"/proc/{process.pid}/status").read_text()
        except FileNotFoundError:
            continue  # The process may finish between poll() and read_text().
        match = re.search(r"^VmRSS:\s+(\d+) kB$", status, re.MULTILINE)
        if match:
            rss_kib += int(match[1])
    if rss_kib > 1024 * limit_mib:
        raise _PoolMemoryLimit("samtools pool exceeded its memory allowance")


def _run_acquisition(metadata, arguments):
    document = json.loads(metadata.read_text())
    contigs = document["contigs"]
    if len(arguments) < 5 or arguments[-3] != "-o" or "-l" not in arguments[:-4]:
        raise ValidationError("Input o output mpileup non valido.")
    output = Path(arguments[-2])
    command = ["samtools", "mpileup", *arguments[:-3], arguments[-1]]
    with cancellation_handlers() as cancellation, TemporaryDirectory(
            prefix=".snp-acquisition-", dir=output.parent) as tmp:
        staging = Path(tmp)
        budget_path = staging / "budget.json"
        # Depth is deliberately unchanged. The live pool also has an RSS guard
        # because deep coverage and variable read lengths exceed static estimates.
        estimate = _worker_estimate(document["largest_target_length"])
        staged_output = staging / "pileup.txt"
        try:
            if document["strategy"] == "sequential-scan":
                # The caller already assigned one worker. Use that single slot
                # for selection and then mpileup, without another R budget query.
                plan = document["parallel"]
                plan.update(tasks=1, planned_workers=1, observed_max_processes=0,
                            measurement="supervised-samtools")
            else:
                budget = document["parallel"].get("budget")
                if budget is None:
                    with budget_path.open("xb") as handle:
                        pileup_pool._execute(_budget_command(len(contigs), document["largest_target_length"]),
                                             handle, cancellation)
                    budget = json.loads(budget_path.read_text())
                plan = pileup_pool._budget(budget)
                available = max(0, (budget.get("memory_budget_mib") or 0) - (budget.get("coordinator_rss_mib") or 0)) / 2
                plan["workers"] = min(plan["workers"], max(1, int(available // estimate)))
                plan.update(tasks=len(contigs), planned_workers=plan["workers"], pool_rss_limit_mib=available,
                            measurement="supervised-samtools")
                document["parallel"] = plan
                if plan["workers"] == 1:
                    plan["reason"] = "single-worker-budget"
            _acquire_pileup(command, staged_output, cancellation, document, metadata)
            cancellation.check()
            os.replace(staged_output, output)
            document["status"] = "completed"
        except BaseException:
            document["status"] = "cancelled" if cancellation.signum else "failed"
            raise
        finally:
            try:
                pileup_pool._write_json(metadata, document)
            except OSError as exc:
                print(f"SNP acquisition metrics unavailable: {exc}", file=sys.stderr)


def _select_target_bam(bam, bed, index, staging, command, cancellation, document, metadata):
    """Retain the bounded single-worker scan and CRAM/standalone selection paths."""
    target = staging / "target.bam"
    with progress.phase("snp-target-selection", workflow="snp-call", sample_ids=[bam.stem]):
        if document["parallel"]["workers"] == 1:
            document["staged_bytes"] = pileup_pool.select_for_scan(
                bam, index, bed, target, "samtools", cancellation, document, bam.stem)
        else:
            reference = Path(command[command.index("-f") + 1]) if "-f" in command else None
            size, csi_bytes = pileup_pool._stage_target_bam(
                bam, bed, target, "samtools", cancellation, document,
                {"stage": "scan-targets", "sample_id": bam.stem},
                reference=reference, metadata=metadata, index=index)
            document["staged_bytes"] = size + csi_bytes
    return target


def _acquire_pileup(command, staged_output, cancellation, document, metadata):
    """Keep the original BAM and its invocation-owned index paired until all reads finish."""
    bam = Path(command[-1])
    bed = Path(command[command.index("-l") + 1])
    plan = document["parallel"]
    index = document.get("alignment_index")
    parallel = plan["workers"] > 1
    direct = parallel and bam.suffix.lower() == ".bam" and index is not None
    validation = pileup_pool.direct_alignment_indexes([bam], [index]) if direct else nullcontext()
    with validation as paths:
        if parallel or pileup_pool.can_select_for_scan(bam, index):
            if direct:
                document["external_indexes_used"] = index.get("action") == "external"
                document["staged_bytes"] = 0
                fallback_reason = "regional-read-failed"
            else:
                fallback_reason = "target-index-unavailable" if parallel else "target-selection-failed"
            try:
                # Release partial shards before any retry, including on disk exhaustion.
                with TemporaryDirectory(prefix="targets-", dir=staged_output.parent) as directory:
                    staging = Path(directory)
                    if direct:
                        source = bam
                        check_options = dict(index=paths[0], bed=bed, scratch=staging, metadata=metadata,
                                             snp=True, alignment=index,
                                             monitor=lambda live: _check_pool_rss(live, plan["pool_rss_limit_mib"]))
                    else:
                        source = _select_target_bam(bam, bed, index, staging, command,
                                                    cancellation, document, metadata)
                        check_options = {}
                    scan_reason = plan["reason"]
                    if parallel:
                        scan_reason = pileup_pool.chromosome_overlap_reason(
                            source, command[2:-1], "samtools", cancellation, document, bam.stem, **check_options)
                    if not scan_reason:
                        access = "private-alignment-index" if direct else "private-target-index"
                        regional = [*command[:-1], "-X"] if direct else command[:-1]
                        inputs = [str(source), paths[0]] if direct else [str(source)]
                        document.update(index_access=access, strategy="indexed-chromosomes")
                        plan["reason"] = "indexed-chromosomes"
                        fallback_reason = "regional-read-failed"
                        with staged_output.open("xb") as handle:
                            pileup_pool._parallel_chromosomes(
                                document["contigs"], regional, staging, handle, cancellation, document, metadata,
                                monitor=lambda live: _check_pool_rss(live, plan["pool_rss_limit_mib"]),
                                inputs=inputs, regions=document.get("regions") if direct else None)
                        return
                    # Keep HTSlib's overlap bookkeeping across chromosome boundaries.
                    plan.update(reason=scan_reason, workers=1)
                    if not direct:
                        document.update(strategy="sequential-scan", index_access="private-target-scan")
                        fallback_reason = "private-target-read-failed"
                        with staged_output.open("xb") as handle:
                            pileup_pool._tracked_execute(
                                [*command[:-1], str(source)], handle, cancellation, document,
                                {"stage": "mpileup-sequential"}, metadata=metadata)
                        return
            except (_PoolMemoryLimit, pileup_pool.PileupError, OSError) as exc:
                cancellation.check()
                plan["reason"] = "memory-budget" if isinstance(exc, _PoolMemoryLimit) else fallback_reason
                document["fallback_detail"] = str(exc)
                print(f"SNP acquisition: retrying the sequential scan ({exc})", file=sys.stderr)
        plan["workers"] = 1
        document.update(strategy="sequential-scan", index_access="sequential-scan")
        pileup_pool._write_json(metadata, document)
        with staged_output.open("wb") as handle:
            pileup_pool._tracked_execute(command, handle, cancellation, document, {"stage": "mpileup-sequential"})


def _absolute_path(value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or any(
        unicodedata.category(char) == "Cc" for char in value
    ):
        raise ValidationError(f"{label}: percorso non valido.")
    path = Path(value)
    if not path.is_absolute():
        raise ValidationError(f"{label}: occorre un percorso assoluto nel container.")
    return path.resolve()


def prepare_snp(request: object, *, cancelled=None) -> SnpPreparation:
    """Validate a request before writes and describe samtools/R execution.

    SNPcall 2.0 uses three-base windows and base qualities, with uncapped depth by default.
    Regional acquisition on a managed BAM reads the original through its private
    index. Only BAM mode writes the BED and later produces a pileup.
    """
    if (not isinstance(request, dict) or not REQUEST_FIELDS <= set(request)
            or set(request) - REQUEST_FIELDS - {"presentation", "scientific_settings"}):
        raise ValidationError("Richiesta SNPcall non valida: campi mancanti o inattesi.")
    validate_request_presentation(request)
    scientific = (normalize_settings("snp-call", request["scientific_settings"])
                  if "scientific_settings" in request else settings_from_environment("snp-call"))
    if type(request["schema_version"]) is not int or request["schema_version"] != 1:
        raise ValidationError("Versione della richiesta SNPcall non supportata.")
    if request["workflow"] != "snp-call":
        raise ValidationError("Workflow della richiesta SNPcall non valido.")
    mode = request["mode"]
    if not isinstance(mode, str) or mode not in {"bam", "pileup"}:
        raise ValidationError("Modalità SNPcall non valida: scegliere bam oppure pileup.")
    if mode == "bam":
        if request["bam"] is None or request["reference"] is None or request["pileup"] is not None:
            raise ValidationError("La modalità BAM richiede BAM e riferimento, senza pileup.")
        validate_call_acquisition("snp-call", scientific)
    elif request["pileup"] is None or request["bam"] is not None or request["reference"] is not None:
        raise ValidationError("La modalità pileup richiede soltanto il pileup, senza BAM o riferimento.")

    panel = require_file(_absolute_path(request["panel"], "Lista SNP"), "Lista SNP")
    warnings = []
    sources = [panel]
    bam = reference = None
    target_lengths = {}
    lengths = {}
    if mode == "bam":
        bam = require_file(_absolute_path(request["bam"], "BAM"), "BAM")
        reference = require_file(_absolute_path(request["reference"], "FASTA"), "FASTA")
        fasta_index = require_sidecar(reference, ".fai", "Indice FASTA").resolve()
        sources.extend([bam, reference, fasta_index])
        gzi = None
        if reference.suffix.lower() in {".gz", ".bgz", ".bgzf"}:
            gzi = require_sidecar(reference, ".gzi", "Indice FASTA BGZF").resolve()
            sources.append(gzi)
        reference_check = verify_reference_indexes(reference, fasta_index, gzi, cancelled=cancelled)
        lengths = reference_lengths(fasta_index)
        contigs = lengths.keys()
        for suffix in alignment_index_suffixes(bam):
            for candidate in (Path(str(bam) + suffix), bam.with_suffix(suffix)):
                if candidate.is_file():
                    sources.append(candidate.resolve())
    else:
        pileup = require_file(_absolute_path(request["pileup"], "Pileup SNP"), "Pileup SNP")
        contigs = set()
        require_snp_pileup(pileup, contigs=contigs)
        sources.append(pileup)
    panel_rows = read_snp_list(panel, contigs=contigs, warnings=warnings)
    positions = [(row.chromosome, row.position) for row in panel_rows]
    regions = None
    if mode == "bam":
        windows = [(chromosome, position - 1, position + 1) for chromosome, position in positions]
        target_lengths = require_reference_windows(lengths, windows)
        regions = pileup_pool.bounded_regions(windows, lengths)

    work_dir = _absolute_path(request["work_dir"], "Cartella di lavoro")
    out_dir = _absolute_path(request["out_dir"], "Cartella risultati")
    if work_dir.is_relative_to(out_dir) or out_dir.is_relative_to(work_dir):
        raise ValidationError("Le cartelle di lavoro e risultati devono essere distinte e non sovrapposte.")
    for source in sources:
        if source.is_relative_to(work_dir) or source.is_relative_to(out_dir):
            raise ValidationError("Gli input non possono trovarsi nelle cartelle di lavoro o risultati.")
    for directory in (work_dir, out_dir):
        if directory.exists() and not directory.is_dir():
            raise ValidationError(f"La destinazione non è una cartella: {directory}")
    if out_dir.is_dir() and any(out_dir.iterdir()):
        raise ValidationError("La cartella risultati deve essere vuota.")
    bed_file = work_dir / "snp_regions.bed"
    generated_pileup = work_dir / "pileup.txt"
    normalized_panel = work_dir / "SNPpanel.tsv"
    for destination in (bed_file, generated_pileup, normalized_panel, work_dir / "input-validation.json",
                        work_dir / "snp-acquisition.json"):
        if destination.exists() or destination.is_symlink():
            raise ValidationError(f"Preparazione già presente: {destination}")

    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_snp_list(panel_rows, normalized_panel)
    if mode == "pileup":
        acquisition_changes = [key for key, value in scientific.items()
                               if key != "other_fraction_max" and value != defaults("snp-call")[key]]
        if acquisition_changes:
            warnings.append({"code": "input.existing_pileup_acquisition_settings", "path": str(pileup),
                             "row": None, "message": "Pileup esistente: i parametri di acquisizione "
                             "non possono modificarlo: " + ", ".join(acquisition_changes)})
    write_input_report(work_dir, "snp-call", warnings, normalized=[(panel, normalized_panel)],
                       reference_check=reference_check if mode == "bam" else None)
    command = None
    if mode == "bam":
        write_snp_bed(positions, bed_file)
        pileup = generated_pileup
        command = [
            "samtools", "mpileup", "-f", str(reference), "-l", str(bed_file),
            "--output-QNAME", *samtools_options("snp-call", scientific),
            "--no-output-ins", "--no-output-del", "--no-output-ends",
            "-o", str(pileup), str(bam),
        ]
    return SnpPreparation(command, [
        "--pileup", str(pileup), "--snplist", str(normalized_panel),
        "--out", str(out_dir / "SNPcall_output.txt"),
    ], generated_pileup if mode == "bam" else None, bam, target_lengths, lengths, reference, regions)


def observe_direct_scan(command: list[str], work_dir: Path):
    """Time the existing mpileup child without starting an extra supervisor."""
    if command[:2] != ["samtools", "mpileup"]:
        return None
    metadata = work_dir / "snp-acquisition.json"
    started_at, started = time.time(), time.monotonic()

    def finish(process, *, cancelled: bool):
        finished_at, elapsed = time.time(), time.monotonic() - started
        outcome = "cancelled" if cancelled else "succeeded" if process.returncode == 0 else "failed"
        try:
            document = json.loads(metadata.read_bytes())
            document["parallel"].update(observed_max_processes=1, measurement="direct-samtools")
            document["processes"].append({
                "stage": "mpileup-sequential", "pid": process.pid, "returncode": process.returncode,
                "started_at_unix": started_at, "finished_at_unix": finished_at,
                "elapsed_seconds": elapsed, "outcome": outcome,
            })
            document["status"] = "completed" if outcome == "succeeded" else outcome
            pileup_pool._write_json(metadata, document)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # Optional evidence must never hide cancellation or the command's exit code.
            print(f"SNP acquisition metrics unavailable: {exc}", file=sys.stderr)

    return finish


if __name__ == "__main__":
    try:
        _run_acquisition(Path(sys.argv[1]), sys.argv[2:])
    except Cancelled as exc:
        sys.exit(128 + exc.signum)
    except (OSError, ValueError, ValidationError, pileup_pool.PileupError) as exc:
        print(f"SNP acquisition: {exc}", file=sys.stderr)
        sys.exit(1)
