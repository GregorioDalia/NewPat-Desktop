"""Own disk-backed temporary files for one scientific invocation.

The desktop supplies an anonymous Docker volume at NEWPAT_SCRATCH_ROOT. Native
source-tree execution uses the explicitly supplied writable work directory;
large intermediates never use Python's default temporary directory or /tmp.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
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
            if os.getenv("NEWPAT_INDEX_CACHE_NONCE"):
                from newpat_scientific.index_reuse import emit_tickets
                emit_tickets(Path(directory))
        finally:
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


def _identity(path):
    stat = path.stat()
    key = (stat.st_dev, stat.st_ino) if stat.st_ino else str(path.resolve())
    return (key, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _cache_path(directory, stamp, suffix):
    name = hashlib.sha256(repr(stamp).encode()).hexdigest()
    return directory / (name + suffix)


@contextmanager
def existing_alignment_index(source):
    """Borrow a published index of the current input without waiting for or building one."""
    directory = os.getenv("NEWPAT_INPUT_INDEX_DIR")
    if not directory:
        yield None
        return
    stamp = _identity(source)
    for suffix in alignment_index_suffixes(source):
        index = _cache_path(Path(directory), stamp, suffix)
        if index.is_file():
            yield index
            if _identity(source) != stamp:
                raise ValidationError(f"{source.name}: file modificato durante la misura della copertura.")
            return
    yield None


def _cached_index(source, directory, suffix, build, cancelled, *, sidecars=()):
    def identity():
        if sidecars:
            return tuple(_identity(item) for item in (source, *sidecars))
        return _identity(source)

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
        reused = cached.exists()
        if not reused:
            with tempfile.TemporaryDirectory(dir=directory) as temporary:
                generated = Path(temporary) / ("generated" + suffix)
                build(generated)
                if not generated.is_file() or not generated.stat().st_size:
                    raise ValidationError(f"{source.name}: indice {suffix} assente o vuoto.")
                if identity() != stamp:
                    raise ValidationError(f"{source.name}: file modificato durante la preparazione di {suffix}.")
                generated.replace(cached)
        if identity() != stamp:
            raise ValidationError(f"{source.name}: file modificato durante la verifica di {suffix}.")
    return cached, reused


def verify_reference_indexes(reference, fai, gzi=None):
    """Reuse a full verification only inside this engine invocation and for unchanged files."""
    from newpat_scientific.reference_index import verify_layout

    def check():
        return verify_layout(reference, fai, gzi is not None, "it", gzi)

    directory = os.getenv("NEWPAT_INPUT_INDEX_DIR")
    if os.name != "posix" or not directory:
        check()
        return

    def build(destination):
        destination.write_text(check(), encoding="ascii")

    indexes = (fai, gzi) if gzi else (fai,)
    _cached_index(reference, Path(directory), ".verified-fasta", build, None, sidecars=indexes)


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


def prepare_alignment_index(bam, lengths, run_command, *, samtools="samtools", cancelled=None,
                            extra_threads=0):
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

    slot = key = helper = None
    restored = False
    if suffix == ".bai" and bam.suffix.lower() == ".bam" and os.getenv("NEWPAT_INDEX_CACHE_DIR"):
        from newpat_scientific import index_reuse
        slot = index_reuse.transfer_slot(bam)

    def build(destination):
        nonlocal key, restored, helper
        if slot is not None:
            helper = index_reuse.cold_builder(slot, samtools)
        if slot is not None and helper is None:
            try:
                key = index_reuse.fingerprint(bam, extra_threads, cancelled)
            except (OSError, RuntimeError):
                # The ordinary full-file build remains authoritative on read errors.
                key = None
            if key is not None:
                restored = index_reuse.restore(slot, key, destination)
            if restored:
                if cancelled and cancelled():
                    raise KeyboardInterrupt
                return
        if cancelled and cancelled():
            raise KeyboardInterrupt
        if run_command([helper or samtools, "index", *options, "-o", str(destination), str(bam)]):
            raise ValidationError(f"{bam.name}: impossibile creare l'indice {suffix}. "
                                  "Verificare integrità e ordinamento per coordinate.")

        if helper is not None:
            key = index_reuse.built_fingerprint(destination)

    path, reused = _cached_index(bam, Path(directory), suffix, build, cancelled)
    record = {"format": suffix[1:].upper(), "action": "reused" if reused else "generated",
              "source": str(bam), "path": str(path), "bytes": path.stat().st_size}
    if helper is not None:
        record.update(fingerprint="during-index" if key is not None else "unavailable", cache="not-stored")
    if restored:
        record.update(action="restored", cache="hit")
    elif key is not None:
        if cancelled and cancelled():
            raise KeyboardInterrupt
        record["cache"] = "miss" if index_reuse.publish(slot, key, path) else "not-stored"
    return record
