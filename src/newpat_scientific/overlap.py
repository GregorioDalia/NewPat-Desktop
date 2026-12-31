"""Region coverage for the paired-read safety check, local to one invocation.

A zero count over a set of regions also proves zero over every subset for the
same alignment stream and predicate. A positive count proves nothing about a
subset. Never transfer evidence across a private index or caller policy change.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

from newpat_scientific.errors import ValidationError
from newpat_scientific.scratch import file_identity, screen_identity


# Accept only the unambiguous three-column BED produced by the two callers.
# Unsupported/large inputs still go through the ordinary samtools check.
_MAX_BED = 1024 * 1024
_ROW = re.compile(rb"([A-Za-z0-9_.-]+)\t([0-9]{1,10})\t([0-9]{1,10})")


def _regions(data):
    regions = {}
    for line in data.removesuffix(b"\n").split(b"\n"):
        match = _ROW.fullmatch(line)
        if not match:
            return None
        chrom, a, b = match.groups()
        start, end = int(a), int(b)
        if chrom == b"." or not 0 <= start < end <= 2**31 - 1:
            return None
        regions.setdefault(chrom, []).append((start, end))
    return regions


def _covers(checked, requested):
    """Require each half-open interval to fit a checked interval on that contig."""
    for name, intervals in requested.items():
        if name not in checked:
            return False
        candidates = sorted(checked[name])
        pos = right = 0
        for start, end in sorted(intervals):
            while pos < len(candidates) and candidates[pos][0] <= start:
                right = max(right, candidates[pos][1])
                pos += 1
            if end > right:
                return False
    return True


@dataclass(frozen=True)
class OverlapCheck:
    files: tuple[Path, ...]
    stamps: tuple
    predicate: tuple
    data: bytes
    regions: dict

    @classmethod
    def prepare(cls, bam, index, bed, command):
        """Called only while holding the private alignment index for a direct BAM."""
        root = os.getenv("NEWPAT_INPUT_INDEX_DIR")
        tool = shutil.which(command[0])
        if not root or not tool or Path(index).parent != Path(root) or bam.suffix.lower() != ".bam":
            return None
        files = (bam, Path(index), Path(tool), bed)
        try:
            stamps = tuple(map(file_identity, files))
            if stamps[-1][1] > _MAX_BED:
                return None
            with bed.open("rb") as handle:
                data = handle.read(_MAX_BED + 1)
        except OSError:
            return None
        if len(data) != stamps[-1][1]:
            return None
        regions = _regions(data)
        return cls(files, stamps, tuple(command), data, regions) if regions else None

    def verify(self):
        if tuple(map(file_identity, self.files)) != self.stamps:
            raise ValidationError("Input modificato durante la verifica delle letture appaiate.")

    @property
    def _path(self):
        return self.files[1].with_suffix(".overlap")

    def _digest(self, data):
        # The BED may differ. Bind the inspected regions to the exact invocation,
        # BAM, private index, samtools binary and effective view filter instead.
        identity = (str(self.files[1]), self.stamps[:-1], self.predicate)
        return hashlib.sha256(repr(identity).encode() + b"\0" + data).hexdigest()

    def publish_zero(self, cancellation):
        """Atomically publish only a completed DNP check. Storage is optional."""
        digest = self._digest(self.data)
        try:
            with tempfile.TemporaryDirectory(dir=self._path.parent) as tmp:
                source = Path(tmp) / "checked"
                source.write_bytes(digest.encode("ascii") + b"\n" + self.data)
                cancellation.check()
                source.replace(self._path)
        except OSError:
            cancellation.check()
            return None
        return digest

    def cleared_at_index(self, alignment):
        # Only the builder can supply a whole-file zero. A reused index never
        # inherits it. DNP-to-SNP sharing still requires the ordinary BED proof.
        if (not alignment or alignment.get("action") != "generated"
                or alignment.get("format") != "BAI" or alignment.get("path") != str(self.files[1])):
            return False
        screen = alignment.get("pair_screen")
        return (isinstance(screen, dict) and screen.get("result") == "clear"
                and screen.get("binding") == screen_identity(self.files[1], self.stamps[:3]))

    def covered_by_dnp(self):
        try:
            with self._path.open("rb") as handle:
                stored = handle.read(_MAX_BED + 66)
        except OSError:
            return None
        digest, _, data = stored.partition(b"\n")
        if len(data) > _MAX_BED or digest != self._digest(data).encode("ascii"):
            return None
        checked = _regions(data)
        if checked and _covers(checked, self.regions):
            self.verify()
            return digest.decode("ascii")
        return None

    def partitions(self, workers):
        """Balance target lists without splitting a contig or duplicating a read."""
        groups = [bytearray() for _ in range(min(workers, len(self.regions)))]
        for chrom, windows in sorted(self.regions.items(), key=lambda item: -len(item[1])):
            group = min(groups, key=len)
            for start, end in windows:
                group.extend(b"%s\t%d\t%d\n" % (chrom, start, end))
        return groups
