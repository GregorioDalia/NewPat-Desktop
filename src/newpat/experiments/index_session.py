"""Opt-in desktop cache. Only a job's own selected BAM slots cross into its run."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
import threading

from newpat.errors import ValidationError
from newpat.experiments.tracking import run_owned_path
from newpat_scientific.index_reuse import MAX_ENTRY_BYTES, MIN_BAM_BYTES, slot_name, valid_entry


_MAX_BYTES = 64 * 1024**2
_MAX_SLOTS = 32


class IndexSession:
    """One bounded, in-memory store per desktop session, never shared across users."""

    def __init__(self):
        self._entries = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()
        self._closed = False

    def close(self):
        with self._lock:
            self._closed = True
            self._entries.clear()
            self._size = 0

    def _put(self, key, data):
        with self._lock:
            if self._closed:
                return
            self._size -= len(self._entries.pop(key, b""))
            self._entries[key] = data
            self._size += len(data)
            while self._size > _MAX_BYTES:
                self._size -= len(self._entries.popitem(last=False)[1])

    def prepare(self, layout, record, image, stack, warn):
        """Exchange only selected opaque slots through the run's existing writable bind."""
        with self._lock:
            if self._closed:
                return None
        sources = {item["path"] for item in record.data["inputs"]
                   if item["size_bytes"] >= MIN_BAM_BYTES}
        slots = {}
        for mount in record.data["input_mounts"]:
            host, alias = mount["host_path"], mount["container_path"]
            if (mount["read_only"] and host in sources and Path(host).suffix.lower() == ".bam"
                    and alias.lower().endswith(".bam")):
                slots[slot_name(alias)] = (layout.data_dir, image, host)
                if len(slots) == _MAX_SLOTS:
                    break
        if not slots:
            return None
        try:
            work = run_owned_path(record.run_dir, "work")
            nonce = secrets.token_hex(16)
            directory = Path(tempfile.mkdtemp(prefix=".newpat-index-transfer-", dir=work))
            transfer = _Transfer(self, record.run_dir, directory, slots, nonce)
            stack.callback(transfer.cleanup, warn)
            transfer.identity = directory.stat(follow_symlinks=False)
            tickets = []
            for name, key in slots.items():
                with self._lock:
                    data = self._entries.get(key)
                    if data is not None:
                        self._entries.move_to_end(key)
                if data is not None:
                    with (directory / name).open("xb") as target:
                        target.write(data)
                    tickets.append(hashlib.sha256(data).hexdigest())
            transfer.environment = {
                "NEWPAT_INDEX_CACHE_NONCE": transfer.nonce,
                "NEWPAT_INDEX_CACHE_DIR": str(layout.container_path(directory)),
                "NEWPAT_INDEX_CACHE_TICKETS": ",".join(tickets),
                "NEWPAT_INDEX_CACHE_SLOTS": ",".join(slots),
            }
            return transfer
        except (OSError, ValueError, ValidationError):
            return None  # The engine will build its usual private indexes.


class _Transfer:
    def __init__(self, session, run, directory, slots, nonce):
        self.session = session
        self.run = run
        self.directory = directory
        self.slots = slots
        self.nonce = nonce
        self._observed = {}
        self.identity = None

    def observe(self, line):
        """Trust only a ticket received from the live engine for a slot in this job."""
        if not line.startswith("NewPat index ticket "):
            return False
        ticket = re.fullmatch(r"NewPat index ticket ([0-9a-f]{32}) ([0-9a-f]{64}\.npbai) ([0-9a-f]{64})",
                              line.rstrip("\r\n"))
        if not ticket or ticket[1] != self.nonce or ticket[2] not in self.slots:
            return False
        self._observed[ticket[2]] = ticket[3]
        return True

    def _check_directory(self):
        current = run_owned_path(self.run, "work/" + self.directory.name)
        if self.identity is None or not os.path.samestat(current.stat(follow_symlinks=False), self.identity):
            raise ValueError("Replaced index transfer directory")

    def capture(self):
        for name, digest in self._observed.items():
            try:
                self._check_directory()
                path = self.directory / name
                original = path.lstat()
                if (not stat.S_ISREG(original.st_mode) or original.st_nlink != 1
                        or original.st_size > MAX_ENTRY_BYTES):
                    continue
                flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0))
                with os.fdopen(os.open(path, flags), "rb") as stream:
                    if not os.path.samestat(os.fstat(stream.fileno()), original):
                        continue
                    data = stream.read(MAX_ENTRY_BYTES + 1)
                if (len(data) == original.st_size and hashlib.sha256(data).hexdigest() == digest
                        and valid_entry(data)):
                    self.session._put(self.slots[name], data)
            except (OSError, ValueError):
                continue

    def cleanup(self, warn):
        try:
            self._check_directory()
            shutil.rmtree(self.directory)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            warn(type(exc).__name__)
