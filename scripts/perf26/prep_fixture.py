"""Generate an uncompressed FASTA and M5-tagged BAM for the preparation experiment."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def fixture(source, destination, *, repeats=2048):
    """Expand each of the four timing contigs without modifying its original prefix."""
    destination.mkdir()
    reference = destination / "reference.fa"
    sections = (source / "reference.fa").read_bytes().split(b">")
    if len(sections) != 5 or sections[0]:
        raise ValueError("Expected the four-contig timing FASTA")
    with reference.open("xb") as handle:
        for i, section in enumerate(sections[1:], 1):
            name, sequence = section.split(b"\n", 1)
            if name != f"chrTiming{i:02}".encode() or len(sequence) != 64 * 65:
                raise ValueError("Unexpected timing contig")
            handle.write(b">" + name + b"\n")
            handle.write(sequence * repeats)
    subprocess.run(["samtools", "faidx", reference], check=True)

    # A stable URI avoids embedding machine-specific paths in the synthetic BAM.
    dictionary = subprocess.check_output(["samtools", "dict", "-H", "-u", "synthetic.fa", reference])
    with tempfile.TemporaryDirectory(dir=destination) as folder:
        header = Path(folder) / "header.sam"
        header.write_bytes(b"@HD\tVN:1.6\tSO:coordinate\n" + dictionary)
        with (destination / "sample_0001.bam").open("xb") as stream:
            subprocess.run(["samtools", "reheader", "-P", header, source / "sample_0001.bam"],
                           check=True, stdout=stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="PERF-25 dense fixture")
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    fixture(args.source, args.destination)
