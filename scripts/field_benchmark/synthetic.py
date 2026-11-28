"""Create artificial, indexed BAMs on the same coordinate system as the local panels."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from contextlib import ExitStack
import gzip
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile


# The field machines use the same samtools as NewPat, even without a host samtools.
# Only an artificial SAM enters the container, on stdin. Return two files on stdout.
_CONVERT = """
set -eu
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
samtools view --no-PG -b -o sample.bam -
samtools index sample.bam
samtools quickcheck sample.bam
tar -cf - sample.bam sample.bam.bai
"""


def _bam_dictionary(bam):
    """Read only the binary reference names and lengths; omit RG, PG and read records."""
    with gzip.open(bam, "rb") as handle:
        def integer():
            data = handle.read(4)
            if len(data) != 4:
                raise ValueError("Dizionario BAM incompleto.")
            return struct.unpack("<i", data)[0]

        if handle.read(4) != b"BAM\1":
            raise ValueError("Serve un BAM valido per il dizionario dei cromosomi.")
        text_length = integer()
        if not 0 <= text_length <= 64 * 1024**2:
            raise ValueError("Dimensione dell'intestazione BAM non valida.")
        handle.seek(text_length, 1)
        count = integer()
        if not 0 < count <= 1_000_000:
            raise ValueError("Numero di contig nel BAM non valido.")
        dictionary = {}
        for _ in range(count):
            size = integer()
            if not 1 < size <= 4096:
                raise ValueError("Nome di contig BAM non valido.")
            name = handle.read(size)
            if len(name) != size or name[-1:] != b"\0":
                raise ValueError("Nome di contig BAM troncato.")
            name = name[:-1].decode("ascii")
            length = integer()
            if not name.isprintable() or any(c.isspace() for c in name) or name in dictionary or length <= 0:
                raise ValueError("Voce del dizionario BAM non valida.")
            dictionary[name] = length
    return dictionary


def _selected(records):
    """Spread coverage across contigs and each panel, with a fixed upper bound on disk use."""
    by_contig = defaultdict(list)
    for chrom, pos, ref, alt in sorted(records):
        by_contig[chrom].append((chrom, pos, ref, alt))
    samples = []
    for loci in by_contig.values():
        count = min(12, len(loci))
        indexes = [0] if count == 1 else [i * (len(loci) - 1) // (count - 1) for i in range(count)]
        samples.append([loci[i] for i in indexes])
    return [loci[i] for i in range(12) for loci in samples if i < len(loci)][:256]


def _read_segments(reference, dictionary, dnp_panel, snp_panel):
    from newpat_scientific.panels import read_dnp_list, read_snp_list

    dnps = _selected((r.chromosome, r.pos1, r.reference.upper(), r.alternative.upper())
                     for r in read_dnp_list(dnp_panel))
    snps = _selected((r.chromosome, r.position, r.reference.upper(), r.alternative.upper())
                     for r in read_snp_list(snp_panel))

    with Path(str(reference) + ".fai").open(encoding="utf-8") as fai:
        index = {}
        for row in fai:
            name, size, offset, bases, width, *_ = row.rstrip().split("\t")
            index[name] = int(size), int(offset), int(bases), int(width)

    segments = []
    with reference.open("rb") as fasta:
        compressed = fasta.read(2) == b"\x1f\x8b"
        offsets = [(0, 0)]
        if compressed:
            # .fai offsets are uncompressed positions. .gzi maps BGZF block boundaries.
            with Path(str(reference) + ".gzi").open("rb") as gzi:
                count, = struct.unpack("<Q", gzi.read(8))
                if gzi.seek(0, 2) != 8 + 16 * count:
                    raise ValueError("Indice GZI del riferimento incoerente.")
                gzi.seek(8)
                for packed, plain in struct.iter_unpack("<QQ", gzi.read()):
                    offsets.append((plain, packed))
        for chrom, pos, ref, alt in dnps + snps:
            if chrom not in dictionary or chrom not in index:
                raise ValueError(f"Contig del pannello assente nel BAM o nel FASTA: {chrom}.")
            size, offset, bases, width = index[chrom]
            if size != dictionary[chrom] or not 0 < pos <= size - len(ref) + 1 or not (0 < bases <= width):
                raise ValueError(f"Coordinate incompatibili con il dizionario BAM/FASTA: {chrom}:{pos}.")
            # Zero-based half-open interval, 30 bases of public reference on either side.
            start = max(0, pos - 1 - 30)
            end = min(size, pos - 1 + len(ref) + 30)
            first = offset + start // bases * width + start % bases
            last = offset + (end - 1) // bases * width + (end - 1) % bases
            with ExitStack() as stack:
                stream = fasta
                if compressed:
                    plain, packed = offsets[bisect_right(offsets, (first, float("inf"))) - 1]
                    fasta.seek(packed)
                    stream = stack.enter_context(gzip.GzipFile(fileobj=fasta, mode="rb"))
                    stream.seek(first - plain)
                else:
                    stream.seek(first)
                sequence = b"".join(stream.read(last - first + 1).splitlines()).decode("ascii").upper()
            i = pos - 1 - start
            if len(sequence) != end - start or sequence[i:i + len(ref)] != ref:
                raise ValueError(f"Il riferimento e gli alleli del pannello differiscono a {chrom}:{pos}.")
            segments.append((chrom, start, sequence, sequence[:i] + alt + sequence[i + len(ref):]))
    order = {name: i for i, name in enumerate(dictionary)}
    return sorted(segments, key=lambda s: (order[s[0]], s[1], s[2], s[3]))


def _write_sam(path, dictionary, segments, number):
    """Two reproducible workloads: moderate coverage and one >8000-read hotspot."""
    with path.open("x", encoding="ascii", newline="\n") as stream:
        stream.write("@HD\tVN:1.6\tSO:coordinate\n")
        for chrom, size in dictionary.items():
            stream.write(f"@SQ\tSN:{chrom}\tLN:{size}\n")
        for target, (chrom, start, ref, alt) in enumerate(segments):
            coverage = 64 if number == 1 else (8192 if target == 0 else 192)
            for n in range(coverage):
                seq = alt if n % (4 if number == 1 else 2) == 0 else ref
                flag = 16 if (n // 2) % 2 else 0
                stream.write(f"SYN{number}_{target}_{n}\t{flag}\t{chrom}\t{start+1}\t60\t{len(seq)}M"
                             f"\t*\t0\t0\t{seq}\t{'I' * len(seq)}\n")


def _convert(sam_path, destination, command, work):
    with sam_path.open("rb") as sam, tempfile.TemporaryFile(dir=work) as archive:
        result = subprocess.run(command, stdin=sam, stdout=archive, stderr=subprocess.PIPE, timeout=600)
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace")[-1200:]
            raise RuntimeError(f"Creazione dei BAM sintetici fallita (codice {result.returncode}): {detail}")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:") as bundle:
            entries = bundle.getmembers()
            if [e.name for e in entries] != ["sample.bam", "sample.bam.bai"] or not all(
                    e.isfile() and e.size > 0 for e in entries):
                raise ValueError("Output samtools incompleto.")
            for entry, suffix in zip(entries, ("", ".bai")):
                with bundle.extractfile(entry) as src, Path(str(destination) + suffix).open("xb") as out:
                    shutil.copyfileobj(src, out)


def prepare_synthetic(out_dir, reference, dnp_panel, snp_panel, *, template_bam, docker_prefix, runtime_image):
    """Return two indexed BAM paths. Only an installation-pinned scientific image is accepted."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", runtime_image):
        raise ValueError("Immagine runtime verificata necessaria per il benchmark.")
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / "synthetic-bams"
    if final.exists():
        raise FileExistsError(f"Un altro set sintetico esiste già in {final}.")
    dictionary = _bam_dictionary(template_bam)
    segments = _read_segments(Path(reference), dictionary, Path(dnp_panel), Path(snp_panel))
    command = [*docker_prefix, "run", "--rm", "--network=none", "--read-only", "--tmpfs", "/tmp:rw,size=256m",
               "-i", "--entrypoint", "/bin/sh", runtime_image, "-c", _CONVERT]
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        working = Path(temporary)
        ready = working / "ready"
        ready.mkdir()
        for number in (1, 2):
            sam = working / "synthetic.sam"
            _write_sam(sam, dictionary, segments, number)
            _convert(sam, ready / f"SYN{number:02}.bam", command, working)
            sam.unlink()
        ready.rename(final)
    return [final / f"SYN{number:02}.bam" for number in (1, 2)]
