"""Own disk-backed temporary files for one scientific invocation.

The desktop supplies an anonymous Docker volume at NEWPAT_SCRATCH_ROOT. Native
source-tree execution uses the explicitly supplied writable work directory;
large intermediates never use Python's default temporary directory or /tmp.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
import re
import shutil
from pathlib import Path
import tempfile
import time
from typing import Iterator

from newpat_scientific.errors import ValidationError
from newpat_scientific.files import alignment_index_suffixes


@contextmanager
def dnp_environment(workflow: str, work_dir: Path) -> Iterator[Path | None]:
    """Provide a fresh scratch directory and verified sibling helper to DNP R.

    Engine plans run steps sequentially in one process. Environment values are
    scoped to this invocation and restored on success, failure or cancellation.
    Docker removes the enclosing anonymous volume after retaining diagnostics.
    """
    if workflow != "dnp-call":
        yield None
        return
    configured = os.environ.get("NEWPAT_SCRATCH_ROOT")
    root = Path(configured) if configured else Path(work_dir)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValidationError("DNP scratch requires an existing absolute writable disk directory.")
    root = root.resolve()
    # No RAM-backed fallback: failure to create scratch is an execution error.
    with tempfile.TemporaryDirectory(prefix="newpat-dnp-", dir=root, ignore_cleanup_errors=True) as temporary:
        directory = Path(temporary)
        values = {
            "NEWPAT_DNP_SCRATCH": str(directory),
            "NEWPAT_DNP_PILEUP_HELPER": str(Path(__file__).resolve().with_name("dnp_pileup.py")),
        }
        previous = {name: os.environ.get(name) for name in values}
        try:
            os.environ.update(values)
            yield directory
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


@contextmanager
def shared_input_indexes(parent=None):
    """Private, invocation-scoped storage shared by the engine's caller processes."""
    key = "NEWPAT_INPUT_INDEX_DIR"
    previous = os.environ.get(key)
    disk = os.environ.get("NEWPAT_SCRATCH_ROOT") or parent
    with tempfile.TemporaryDirectory(prefix="newpat-input-indexes-", dir=disk) as directory:
        os.environ[key] = directory
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


def file_identity(path):
    stat = path.stat()
    key = (stat.st_dev, stat.st_ino) if stat.st_ino else str(path.resolve())
    return (key, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _cache_path(directory, stamp, suffix):
    name = hashlib.sha256(repr(stamp).encode()).hexdigest()
    return directory / (name + suffix)


def _external_marker(directory, source):
    return _cache_path(Path(directory), str(source.resolve()), ".external")


def import_bai(source, index, digest, sample, cancelled):
    """Snapshot the selected bytes once. No consumer sees a partially checked BAI."""
    from newpat_scientific.bai import verify_bai

    directory = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
    source_id, index_id = file_identity(source), file_identity(index)
    target = _cache_path(directory, source_id, ".bai")
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        copy = Path(tmp) / "selected.bai"
        shutil.copyfile(index, copy)
        with copy.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValidationError(f"{sample}: BAI changed after selection.")
        verify_bai(source, copy, sample, "en", cancelled=cancelled)
        if file_identity(source) != source_id or file_identity(index) != index_id:
            raise ValidationError(f"{sample}: BAM or BAI changed during verification.")
        copy.replace(target)
    _external_marker(directory, source).write_text(repr((source_id, file_identity(target))), encoding="utf-8")
    return index_id


def has_selected_bai(source):
    directory = os.environ.get("NEWPAT_INPUT_INDEX_DIR")
    return bool(directory and _external_marker(directory, source).exists())


def _external_index(directory, source, stamp):
    marker = _external_marker(directory, source)
    if not marker.exists():
        return None
    target = _cache_path(Path(directory), stamp, ".bai")
    if (not target.is_file()
            or marker.read_text(encoding="utf-8") != repr((stamp, file_identity(target)))):
        raise ValidationError(f"{source.name}: BAM or verified external BAI changed.")
    return target


@contextmanager
def existing_alignment_index(source):
    """Borrow a published index of the current input without waiting for or building one."""
    directory = os.getenv("NEWPAT_INPUT_INDEX_DIR")
    if not directory:
        yield None
        return
    stamp = file_identity(source)
    external = _external_index(directory, source, stamp)
    for suffix in alignment_index_suffixes(source):
        index = _cache_path(Path(directory), stamp, suffix)
        if index.is_file():
            yield index
            if external:
                _external_index(directory, source, stamp)
            if file_identity(source) != stamp:
                raise ValidationError(f"{source.name}: file modificato durante la misura della copertura.")
            return
    yield None


def _cached_index(source, directory, suffix, build, cancelled, *, sidecars=()):
    def identity():
        if sidecars:
            return tuple(file_identity(item) for item in (source, *sidecars))
        return file_identity(source)

    stamp = identity()
    cached = _cache_path(directory, stamp, suffix)
    with cached.with_suffix(suffix + ".lock").open("a+b") as lock:
        if os.name == "posix":
            import fcntl
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if cancelled and cancelled():
                        raise KeyboardInterrupt
                    time.sleep(0.05)
        if cancelled and cancelled():
            raise KeyboardInterrupt
        reused = cached.exists()
        if not reused:
            with tempfile.TemporaryDirectory(dir=directory) as temporary:
                generated = Path(temporary) / ("generated" + suffix)
                build(generated)
                if cancelled and cancelled():
                    raise KeyboardInterrupt
                if not generated.is_file() or not generated.stat().st_size:
                    raise ValidationError(f"{source.name}: indice {suffix} assente o vuoto.")
                if identity() != stamp:
                    raise ValidationError(f"{source.name}: file modificato durante la preparazione di {suffix}.")
                generated.replace(cached)
        if identity() != stamp:
            raise ValidationError(f"{source.name}: file modificato durante la verifica di {suffix}.")
    return cached, reused


def _prefetch_reference():
    """Only spend two reader threads on managed WSL runs with spare capacity."""
    if (os.name != "posix" or not hasattr(os, "pread") or "microsoft" not in os.uname().release.casefold()
            or os.environ.get("NEWPAT_EXECUTION_MODE", "auto") != "auto"
            or any(os.getenv(key) for key in ("NEWPAT_PARALLEL_CHILD", "NEWPAT_MAX_WORKERS",
                                              "NEWPAT_DNP_PILEUP_WORKERS", "NEWPAT_DNP_R_WORKERS"))):
        return False
    from newpat_scientific.caller_budget import _fixed_grant

    grant = _fixed_grant()
    return bool(grant and grant["worker_ceiling"] >= 3 and grant["memory_budget_mib"] >= 1024)


def verify_reference_indexes(reference, fai, gzi=None, *, cancelled=None):
    """Reuse a full verification only inside this engine invocation and for unchanged files."""
    from newpat_scientific.reference_index import verify_layout

    metrics = {}
    directory = os.getenv("NEWPAT_INPUT_INDEX_DIR")

    def check():
        prefetch = bool(directory and gzi is None and _prefetch_reference())
        return verify_layout(reference, fai, gzi is not None, "it", gzi, prefetch=prefetch, metrics=metrics,
                             cancelled=cancelled)

    start = time.monotonic()
    cpu = time.thread_time()
    if os.name != "posix" or not directory:
        check()
        reused = False
    else:
        def build(destination):
            destination.write_text(check(), encoding="ascii")

        indexes = (fai, gzi) if gzi else (fai,)
        _, reused = _cached_index(reference, Path(directory), ".verified-fasta", build, cancelled, sidecars=indexes)
    return {**metrics, "reused": reused, "elapsed_seconds": time.monotonic() - start,
            "cpu_seconds": time.thread_time() - cpu}


def verify_reference_md5(bam, expected, reference, staging, run_command, *, samtools="samtools", cancelled=None):
    """Compare available M5 tags with samtools' sequence digests of the selected FASTA."""
    if not expected:
        return
    from newpat_scientific.panels import read_bam_dictionary

    def build(destination):
        if run_command([samtools, "dict", "-o", str(destination), str(reference)]):
            raise ValidationError(f"{reference.name}: impossibile verificare gli MD5 del riferimento.")

    directory = Path(os.environ.get("NEWPAT_INPUT_INDEX_DIR", staging)) if os.name == "posix" else staging
    cached, _ = _cached_index(reference, directory, ".dict", build, cancelled)
    actual = {}
    read_bam_dictionary(cached, reference, md5s=actual)
    for chrom, md5 in expected.items():
        if actual.get(chrom) != md5:
            raise ValidationError(f"{bam.name}: MD5 (M5) di {chrom} incompatibile con {reference.name}.")


def bam_uses_bai(lengths):
    return all(length <= 2**29 for length in lengths.values())


# Only the image-built companion and its matching samtools are eligible.
# Standalone installations and the older samtools parity job retain their own indexer.
_CHECKED_BAI = Path("/usr/local/lib/newpat/checked-bai")


def _matching_tool(samtools):
    if not _CHECKED_BAI.is_file():
        return None
    tool = shutil.which(samtools)
    if not tool:
        return None
    path = Path(tool)
    try:
        stamp = file_identity(path)
        expected = _CHECKED_BAI.with_name("samtools.sha256").read_text(encoding="ascii").strip()
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == expected:
                return stamp
    except (OSError, UnicodeError):
        pass
    return None


def screen_identity(path, stamps):
    # The result travels in the step metadata to the SNP child. A different
    # run, alignment, private index or samtools cannot consume the result.
    return hashlib.sha256(repr(("checked-bai-v1", str(path), stamps)).encode()).hexdigest()


def _screen_report(path):
    try:
        with path.open("rb") as stream:
            data = stream.read(192)
    except OSError as exc:
        raise ValidationError("Resoconto BAI non disponibile.") from exc
    match = re.fullmatch(rb"checked-bai-v1 (clear|review) ([0-9]{1,19}) ([0-9]{1,19})\n"
                         rb"(?:read-counters-v1 ([0-9]{1,19}) ([0-9]{1,19})\n)?"
                         rb"(?:main-cpu-v1 ([0-9]{1,19})\n)?", data)
    if not match or (match[6] and int(match[6]) > int(match[3])):
        raise ValidationError("Resoconto incompleto durante la creazione dell’indice BAI.")
    counts = {"read_calls": int(match[4]), "read_bytes": int(match[5])} if match[4] else {}
    if match[6]:
        counts.update(main_cpu_seconds=int(match[6]) / 1e6,
                      worker_cpu_seconds=(int(match[3]) - int(match[6])) / 1e6)
    return {**counts, "result": match[1].decode("ascii"), "elapsed_seconds": int(match[2]) / 1e6,
            "cpu_seconds": int(match[3]) / 1e6}


def prepare_alignment_index(bam, lengths, run_command, *, samtools="samtools", cancelled=None,
                            extra_threads=0, screen_pairs=False):
    """Bind the full-file index to current input bytes in a fresh managed experiment."""
    directory = os.getenv("NEWPAT_INPUT_INDEX_DIR")
    if not directory:
        # Standalone low-level helpers retain their index-independent sequential input path.
        return None
    if bam.suffix.lower() == ".cram":
        suffix, options = ".crai", []
    elif not bam_uses_bai(lengths):
        suffix, options = ".csi", ["-c"]
    else:
        suffix, options = ".bai", ["-b"]
        if extra_threads:
            options.extend(["-@", str(extra_threads)])

    external = _external_index(directory, bam, file_identity(bam))
    if external:
        if suffix != ".bai":
            raise ValidationError(f"{bam.name}: external BAI is incompatible with this alignment.")
        return {"format": "BAI", "action": "external", "source": str(bam),
                "path": str(external), "bytes": external.stat().st_size}

    screen = None
    tool = (_matching_tool(samtools) if screen_pairs and suffix == ".bai"
            and bam.suffix.lower() == ".bam" and extra_threads in (2, 3, 4) else None)

    def build(destination):
        nonlocal screen
        if tool is not None:
            report = destination.with_name("screen.txt")
            command = [str(_CHECKED_BAI), "index", str(extra_threads), str(destination), str(report), str(bam)]
        else:
            command = [samtools, "index", *options, "-o", str(destination), str(bam)]
        if run_command(command):
            raise ValidationError(f"{bam.name}: impossibile creare l'indice {suffix}. "
                                  "Verificare integrità e ordinamento per coordinate.")

        if tool is not None:
            screen = _screen_report(report)

    path, reused = _cached_index(bam, Path(directory), suffix, build, cancelled)
    info = {"format": suffix[1:].upper(), "action": "reused" if reused else "generated",
            "source": str(bam), "path": str(path), "bytes": path.stat().st_size}
    if screen is not None:
        if screen["result"] == "clear":
            source = file_identity(bam)
            if path != _cache_path(Path(directory), source, suffix):
                raise ValidationError(f"{bam.name}: file modificato durante la creazione del BAI.")
            stamps = (source, file_identity(path), tool)
            screen["binding"] = screen_identity(path, stamps)
        info["pair_screen"] = screen
    return info
