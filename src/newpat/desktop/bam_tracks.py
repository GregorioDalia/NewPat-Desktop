"""Private, session-scoped BAM and CRAM indexes for the offline viewer."""
from __future__ import annotations

import gzip
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import zlib
from uuid import uuid4

from newpat import __version__
from newpat.environment import setting
from newpat.errors import NewPatError, ValidationError
from newpat.experiments.tracking import input_stat_snapshot
from newpat.experiments.transport import DockerTransport
from newpat.processes import background_process_options


def _write_index(source, destination, cram):
    """Use the installed samtools; stdin and stdout refer to already-open files."""
    transport = DockerTransport.from_environment()
    ensure = transport.ensure_command()
    options = background_process_options()
    if ensure:
        subprocess.run(ensure, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=420 if transport.backend == "lima" else 240, **options)
    image = setting("RUNTIME_IMAGE") or f"newpat-scientific-runtime:{__version__}"
    command = ["docker", "run", "--rm", "--pull=never", "--network=none", "-i", "--entrypoint", "samtools",
               image, "index", *([] if cram else ["-c"]), "-o", "-", "-"]
    subprocess.run(transport.command(command, {}), stdin=source, stdout=destination, stderr=subprocess.DEVNULL,
                   check=True, **options)


class BamTrackIndexes:
    def __init__(self):
        self._directory = None
        self._entries = {}
        self._lock = threading.Lock()
        self._closed = False

    def close(self):
        with self._lock:
            self._closed = True
            self._entries.clear()
            if self._directory:
                self._directory.cleanup()
                self._directory = None

    def prepare(self, path, identity, language, *, cram=False):
        """Return a full-file CRAI or CSI, or None for a bounded whole-BAM read."""
        try:
            with self._lock, path.open("rb") as source:
                if self._closed:
                    raise ValueError("closed session")
                opened = os.fstat(source.fileno())
                if not os.path.samestat(opened, path.stat()) or input_stat_snapshot(path.stat()) != identity:
                    raise ValueError("changed input")
                key = (path, cram, tuple(identity.items()), tuple(input_stat_snapshot(opened).items()))
                if key in self._entries:
                    entry = self._entries[key]
                    if entry is None or (entry[0].is_file() and input_stat_snapshot(entry[0].stat()) == entry[1]):
                        return entry
                # IGV can decode a complete BAM in memory when compressed and
                # expanded data both fit within one standard BGZF block (64 KiB).
                compact = False
                if not cram and opened.st_size <= 65536:
                    header = source.read(18)
                    if header[:4] != b"\x1f\x8b\x08\x04" or header[12:16] != b"BC\x02\x00":
                        raise ValueError("invalid BGZF")
                    source.seek(0)
                    with gzip.GzipFile(fileobj=source) as stream:
                        compact = len(stream.read(65537)) <= 65536
                    source.seek(0)
                target = None
                try:
                    if not compact:
                        if not self._directory:
                            self._directory = tempfile.TemporaryDirectory(prefix="newpat-igv-")
                        suffix = ".crai" if cram else ".csi"
                        target = Path(self._directory.name) / (uuid4().hex + suffix)
                        with target.open("xb") as destination:
                            _write_index(source, destination, cram)
                        if not target.stat().st_size:
                            raise ValueError("missing alignment index")
                        with gzip.open(target, "rb") as stream:
                            if cram:
                                row = stream.readline(257)
                                # A CRAM without any alignments has a valid empty CRAI.
                                if row and (not row.endswith(b"\n") or len(row.split(b"\t")) != 6):
                                    raise ValueError("invalid CRAI")
                            elif stream.read(4) != b"CSI\x01":
                                raise ValueError("incomplete CSI")
                    if (input_stat_snapshot(os.fstat(source.fileno())) != input_stat_snapshot(opened)
                            or input_stat_snapshot(path.stat()) != identity):
                        raise ValueError("changed input")
                    entry = (target, input_stat_snapshot(target.stat())) if target else None
                    self._entries[key] = entry
                    return entry
                except BaseException:
                    if target:
                        target.unlink(missing_ok=True)
                    raise
        except (NewPatError, OSError, EOFError, ValueError, zlib.error, subprocess.SubprocessError) as exc:
            alignment = "CRAM" if cram else "BAM"
            message = (f"Coverage could not be verified. Check that the {alignment} is complete and coordinate-sorted "
                       "and that the installed NewPat runtime is available." if language == "en" else
                       f"Impossibile verificare la copertura. Verifica che il {alignment} sia completo e ordinato per "
                       "coordinate e che il runtime NewPat installato sia disponibile.")
            raise ValidationError(message) from exc
