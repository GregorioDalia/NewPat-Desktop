"""Optional handoff of a verified private BAI between desktop jobs.

The client supplies tickets from its own session memory. Files in the current
job's transfer directory are not an authority. In particular a checksum stored
beside an index is insufficient to admit it. No input sidecar is opened here.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

from newpat_scientific.errors import ValidationError

MAX_ENTRY_BYTES = 8 * 1024**2
MIN_BAM_BYTES = 16 * 1024**2
_BLOCK = 4 * 1024**2
_MAGIC = b"NPBAI1\0"
_HEADER = len(_MAGIC) + 32


def slot_name(source):
    """The input alias routes bytes within one job. It never authenticates them."""
    return sha256(str(source).encode("utf-8", "surrogatepass")).hexdigest() + ".npbai"


def valid_entry(data):
    return (_HEADER + 36 <= len(data) <= MAX_ENTRY_BYTES and data.startswith(_MAGIC)
            and data.startswith(b"BAI\x01", _HEADER)
            and sha256(memoryview(data)[:-32]).digest() == data[-32:])


def _check(cancelled):
    if cancelled and cancelled():
        raise KeyboardInterrupt


def _blocks(stream, cancelled):
    while True:
        _check(cancelled)
        block = stream.read(_BLOCK)
        if not block:
            break
        yield block


def fingerprint(source, extra_threads, cancelled):
    """Ordered fixed-block SHA-256 tree, including exact byte length.

    Use only the already granted indexing slots. Hashing and samtools never
    overlap. The main thread reads at most one block ahead of the hash workers.
    """
    digest = sha256(b"NewPat-BAM-v1\0" + _BLOCK.to_bytes(8, "big"))
    workers = min(5, extra_threads + 1) if extra_threads >= 2 else 1
    if os.getenv("NEWPAT_EXECUTION_MODE") == "serial" or os.getenv("NEWPAT_PARALLEL_CHILD") == "1":
        workers = 1
    with source.open("rb") as stream:
        initial = os.fstat(stream.fileno())
        size = initial.st_size
        if workers == 1:
            for block in _blocks(stream, cancelled):
                digest.update(sha256(block).digest())
        else:
            pending = deque()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for block in _blocks(stream, cancelled):
                    pending.append(pool.submit(sha256, block))
                    if len(pending) >= workers + 1:
                        digest.update(pending.popleft().result().digest())
                for job in pending:
                    digest.update(job.result().digest())
        _check(cancelled)
        final = os.fstat(stream.fileno())
        if (stream.tell() != size or not os.path.samestat(final, source.stat())
                or any(getattr(initial, field) != getattr(final, field)
                       for field in ("st_mtime_ns", "st_ctime_ns", "st_size"))):
            raise ValidationError(f"{source.name}: file BAM cambiato durante la verifica.")
    digest.update(size.to_bytes(8, "big"))
    return digest.digest()


def transfer_slot(source):
    directory = os.getenv("NEWPAT_INDEX_CACHE_DIR")
    if os.name != "posix" or not directory or "NEWPAT_INDEX_CACHE_TICKETS" not in os.environ:
        return None
    root = Path(directory)
    name = slot_name(source)
    slots = os.getenv("NEWPAT_INDEX_CACHE_SLOTS")
    if slots is not None and name not in slots.split(",")[:32]:
        return None
    try:
        if (not root.is_absolute() or root.is_symlink() or not root.is_dir()
                or source.stat().st_size < MIN_BAM_BYTES):
            return None
    except OSError:
        return None
    return root / name


def cold_builder(slot, samtools):
    """Use only the companion shipped beside samtools, and only on a cold slot."""
    if not os.getenv("NEWPAT_INDEX_CACHE_NONCE") or Path(samtools).name != "samtools":
        return None
    if os.getenv("NEWPAT_INDEX_CACHE_TICKETS") and os.path.lexists(slot):
        return None  # Always check a candidate against the entire BAM first.
    executable = shutil.which(samtools)
    if executable:
        helper = Path(executable).with_name("newpat-index-fingerprint")
        if helper.is_absolute() and helper.is_file() and os.access(helper, os.X_OK):
            return str(helper)
    return None


def built_fingerprint(destination):
    """Only accept a complete digest from this build's private temporary directory."""
    path = destination.with_name(destination.name + ".sha256")
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 32:
            with path.open("rb") as stream:
                data = stream.read(33)
            if len(data) == 32:
                return data
    except OSError:
        pass
    return None  # Keep the new private index, skip the optional handoff.


def restore(slot, key, destination):
    """Authenticate the very bytes being copied to invocation-local scratch."""
    tickets = os.getenv("NEWPAT_INDEX_CACHE_TICKETS", "")
    if not tickets:
        return False
    try:
        with os.fdopen(os.open(slot, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_ENTRY_BYTES:
                return False
            data = stream.read(MAX_ENTRY_BYTES + 1)
    except OSError:
        return False
    if (not valid_entry(data) or data[len(_MAGIC):_HEADER] != key
            or sha256(data).hexdigest() not in tickets.split(",")[:32]):
        return False
    with destination.open("xb") as stream:
        stream.write(memoryview(data)[_HEADER:-32])
    return True


def publish(slot, key, index):
    """Best-effort atomic handoff, only after the private build and input checks."""
    try:
        if index.stat().st_size > MAX_ENTRY_BYTES - _HEADER - 32:
            return False
        with index.open("rb") as stream:
            payload = stream.read(MAX_ENTRY_BYTES - _HEADER - 32 + 1)
        if not payload.startswith(b"BAI\x01") or len(payload) > MAX_ENTRY_BYTES - _HEADER - 32:
            return False
        header = _MAGIC + key
        checksum = sha256(header)
        checksum.update(payload)
        trailer = checksum.digest()
        with tempfile.TemporaryDirectory(dir=slot.parent) as tmp:
            candidate = Path(tmp) / "index"
            with candidate.open("xb") as out:
                out.write(header)
                out.write(payload)
                out.write(trailer)
            candidate.replace(slot)
        if os.getenv("NEWPAT_INDEX_CACHE_NONCE"):
            # Only the engine can write the anonymous, invocation-local scratch.
            # Bind the ticket to bytes we produced, never to the exchange file.
            checksum.update(trailer)
            scratch = Path(os.environ["NEWPAT_INPUT_INDEX_DIR"])
            (scratch / (slot.name + ".ticket")).write_text(checksum.hexdigest(), encoding="ascii")
        return True
    except OSError:
        return False


def emit_tickets(scratch):
    """Report freshly generated entries via the engine stream, outside the transfer."""
    nonce = os.environ.get("NEWPAT_INDEX_CACHE_NONCE", "")
    if len(nonce) != 32 or any(c not in "0123456789abcdef" for c in nonce):
        return
    try:
        for ticket in scratch.glob("*.npbai.ticket"):
            digest = ticket.read_text(encoding="ascii")
            print(f"NewPat index ticket {nonce} {ticket.stem} {digest}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # Failure to report a reusable index cannot change the run outcome.
