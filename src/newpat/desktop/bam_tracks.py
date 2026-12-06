"""Private, session-scoped BAM indexes for the offline viewer."""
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


def _write_csi(source, destination):
    """Use the installed samtools; stdin and stdout refer to already-open files."""
    transport = DockerTransport.from_environment()
    ensure = transport.ensure_command()
    options = background_process_options()
    if ensure:
        subprocess.run(ensure, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=420 if transport.backend == "lima" else 240, **options)
    image = setting("RUNTIME_IMAGE") or f"newpat-scientific-runtime:{__version__}"
    command = ["docker", "run", "--rm", "--pull=never", "--network=none", "-i", "--entrypoint", "samtools",
               image, "index", "-c", "-o", "-", "-"]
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

    def prepare(self, bam, identity, language):
        """Return a verified full-file CSI, or None for a bounded whole-file read."""
        try:
            with self._lock, bam.open("rb") as source:
                if self._closed:
                    raise ValueError("closed session")
                opened = os.fstat(source.fileno())
                if not os.path.samestat(opened, bam.stat()) or input_stat_snapshot(bam.stat()) != identity:
                    raise ValueError("changed input")
                key = (bam, tuple(identity.items()), tuple(input_stat_snapshot(opened).items()))
                if key in self._entries:
                    entry = self._entries[key]
                    if entry is None or (entry[0].is_file() and input_stat_snapshot(entry[0].stat()) == entry[1]):
                        return entry
                # IGV can decode a complete BAM in memory when compressed and
                # expanded data both fit within one standard BGZF block (64 KiB).
                compact = False
                if opened.st_size <= 65536:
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
                        target = Path(self._directory.name) / f"{uuid4().hex}.csi"
                        with target.open("xb") as destination:
                            _write_csi(source, destination)
                        with gzip.open(target, "rb") as stream:
                            if stream.read(4) != b"CSI\x01":
                                raise ValueError("incomplete CSI")
                    if (input_stat_snapshot(os.fstat(source.fileno())) != input_stat_snapshot(opened)
                            or input_stat_snapshot(bam.stat()) != identity):
                        raise ValueError("changed input")
                    entry = (target, input_stat_snapshot(target.stat())) if target else None
                    self._entries[key] = entry
                    return entry
                except BaseException:
                    if target:
                        target.unlink(missing_ok=True)
                    raise
        except (NewPatError, OSError, EOFError, ValueError, zlib.error, subprocess.SubprocessError) as exc:
            message = ("Coverage could not be verified. Check that the BAM is complete and coordinate-sorted "
                       "and that the installed NewPat runtime is available." if language == "en" else
                       "Impossibile verificare la copertura. Verifica che il BAM sia completo e ordinato per "
                       "coordinate e che il runtime NewPat installato sia disponibile.")
            raise ValidationError(message) from exc
