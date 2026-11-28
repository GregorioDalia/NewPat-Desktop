"""Build an independent, deterministic reference, two panels and two indexed BAMs."""
from __future__ import annotations

from hashlib import shake_256
from pathlib import Path
import re
import shutil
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


_SAMPLES = ("SYN01", "SYN02")
_ALTERNATE = str.maketrans("ACGT", "CGTA")


def _write_reference_and_panels(directory):
    from newpat_scientific.panels import DnpRecord, SnpRecord, write_dnp_list, write_snp_list

    contigs = {}
    windows = []
    dnps, snps = [], []
    reference = directory / "reference.fa"
    with reference.open("xb") as fasta, (directory / "reference.fa.fai").open(
        "x", encoding="ascii", newline="\n"
    ) as index:
        for number in range(1, 7):
            chrom = f"chrSyn{number:02}"
            # The arbitrary label and fixed length completely define this toy contig.
            data = shake_256(chrom.encode("ascii")).digest(1024)
            sequence = "".join("ACGT"[b % 4] for b in data)
            fasta.write(f">{chrom}\n".encode("ascii"))
            offset = fasta.tell()
            fasta.write(sequence.encode("ascii") + b"\n")
            size = len(sequence)
            contigs[chrom] = size
            index.write(f"{chrom}\t{size}\t{offset}\t{size}\t{size+1}\n")

            for site, pos in enumerate((128, 384, 640, 896)):
                # Half of the SNPs share the first base of a DNP; the others
                # have their own site within the same 71-base alignment.
                snp_pos = pos if site % 2 == 0 else pos + 12
                dnp_ref = sequence[pos - 1:pos + 1]
                snp_ref = sequence[snp_pos - 1]
                dnp_alt, snp_alt = dnp_ref.translate(_ALTERNATE), snp_ref.translate(_ALTERNATE)
                dnps.append(DnpRecord(chrom, pos, pos + 1, dnp_ref, dnp_alt))
                snps.append(SnpRecord(chrom, snp_pos, snp_ref, snp_alt))

                start = pos - 35  # one-based alignment start
                bases = sequence[start - 1:start + 70]
                alternate = list(bases)
                alternate[pos - start:pos + 2 - start] = dnp_alt
                alternate[snp_pos - start] = snp_alt
                windows.append((chrom, start, bases, "".join(alternate)))

    write_dnp_list(dnps, directory / "dnp.tsv")
    write_snp_list(snps, directory / "snp.tsv")
    return contigs, windows


def _write_sam(path, contigs, windows, sample):
    """Vary genotypes and strands; put the deep DNP/SNP hotspot in SYN02 only."""
    fractions = (1, 2, 0, 4) if sample == "SYN01" else (2, 0, 4, 1)
    with path.open("x", encoding="ascii", newline="\n") as stream:
        stream.write("@HD\tVN:1.6\tSO:coordinate\n")
        for chrom, size in contigs.items():
            stream.write(f"@SQ\tSN:{chrom}\tLN:{size}\n")
        for target, (chrom, start, ref, alt) in enumerate(windows):
            depth = 64 if sample == "SYN01" else (8192 if target == 0 else 96)
            alt_quarters = fractions[target % len(fractions)]
            quality = "I" * len(ref)
            for n in range(depth):
                bases = alt if n % 4 < alt_quarters else ref
                flag = 16 if (n // 4) % 2 else 0
                stream.write(f"{sample}_{target}_{n}\t{flag}\t{chrom}\t{start}\t60\t{len(bases)}M"
                             f"\t*\t0\t0\t{bases}\t{quality}\n")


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



# Fixed truth for the generated contigs (four DNP alleles and four SNP bases each).
# Keep this independent of BAM production so corruption or a changed generator is detected.
_REFERENCE_ALLELES = {
    "chrSyn01": (("GG", "GG", "AC", "AT"), "GGAC"),
    "chrSyn02": (("GT", "TC", "TG", "AG"), "GATG"),
    "chrSyn03": (("TC", "GT", "AA", "GT"), "TAAT"),
    "chrSyn04": (("CA", "CA", "GT", "GT"), "CAGT"),
    "chrSyn05": (("CT", "TG", "TT", "AT"), "CCTC"),
    "chrSyn06": (("TG", "AT", "CA", "GT"), "TCCA"),
}


def check_synthetic_calls(sample, kind, table_path):
    """Check every simulated locus and detect missing, extra or duplicate results."""
    from newpat_scientific.errors import ValidationError
    from newpat_scientific.files import table_rows

    if sample not in _SAMPLES or kind not in ("dnp", "snp"):
        raise ValueError(f"Campione o tipo di chiamata sintetica sconosciuto: {sample}, {kind}.")
    coordinates = ("chr", "pos1", "pos2") if kind == "dnp" else ("chr", "pos")
    fields = ("REF", "ALT", "N_REF", "N_ALT", "N_Other", "total_count", "GT")
    expected = {}
    for chrom, (pairs, singles) in _REFERENCE_ALLELES.items():
        for site in range(4):
            if kind == "dnp":
                pos = (128, 384, 640, 896)[site]
                locus, ref = (chrom, str(pos), str(pos + 1)), pairs[site]
            else:
                pos = (128, 396, 640, 908)[site]
                locus, ref = (chrom, str(pos)), singles[site]
            if sample == "SYN01":
                depth, alt_count = 64, (16, 32, 0, 64)[site]
            elif chrom == "chrSyn01" and site == 0:
                depth, alt_count = 8192, 4096
            else:
                depth, alt_count = 96, (48, 0, 96, 24)[site]
            genotype = "0/0" if alt_count == 0 else ("1/1" if alt_count == depth else "0/1")
            expected[locus] = (ref, ref.translate(_ALTERNATE), str(depth - alt_count),
                               str(alt_count), "0", str(depth), genotype)

    try:
        for _, row in table_rows(Path(table_path), set(coordinates + fields), f"{sample} {kind.upper()}"):
            locus = tuple(row[field] for field in coordinates)
            wanted = expected.pop(locus, None)
            if wanted is None:
                raise ValueError(f"{sample} {kind.upper()}: locus inatteso o duplicato {locus}.")
            for field, value in zip(fields, wanted):
                if row[field] != value:
                    raise ValueError(f"{sample} {kind.upper()} {locus}: "
                                     f"{field} atteso {value}, trovato {row[field]}.")
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc
    if expected:
        raise ValueError(f"{sample} {kind.upper()}: mancano {len(expected)} loci.")


def prepare_synthetic(out_dir, *, docker_prefix, runtime_image):
    """Create a complete toy dataset and return FASTA, DNP, SNP and sample map."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", runtime_image):
        raise ValueError("Immagine runtime verificata necessaria per il benchmark.")
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    final = directory / "synthetic"
    if final.exists():
        raise FileExistsError(f"Un altro set sintetico esiste già in {final}.")
    command = [*docker_prefix, "run", "--rm", "--network=none", "--read-only", "--tmpfs", "/tmp:rw,size=256m",
               "-i", "--entrypoint", "/bin/sh", runtime_image, "-c", _CONVERT]
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        working = Path(temporary)
        ready = working / "ready"
        ready.mkdir()
        contigs, windows = _write_reference_and_panels(ready)
        for sample in _SAMPLES:
            sam = working / "synthetic.sam"
            _write_sam(sam, contigs, windows, sample)
            _convert(sam, ready / f"{sample}.bam", command, working)
            sam.unlink()
        ready.rename(final)
    return (final / "reference.fa", final / "dnp.tsv", final / "snp.tsv",
            {sample: final / f"{sample}.bam" for sample in _SAMPLES})
