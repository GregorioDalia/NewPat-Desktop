"""Verify the installed index helper against samtools and the desktop key format."""

from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile


BLOCK = 4 * 1024**2
HELPER = "newpat-index-fingerprint"
HEADER = b"@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:chr2\tLN:100000\n@SQ\tSN:chr1\tLN:100000\n"


def bam_from_sam(path, records):
    subprocess.run(["samtools", "view", "-u", "--no-PG", "-o", path, "-"],
                   input=HEADER + records, check=True, timeout=30)


def check(root):
    bam = root / "sorted.bam"
    first = b"a\t0\tchr2\t41\t60\t4M\t*\t0\t0\tACGT\tIIII\n"
    last = b"b\t0\tchr1\t70001\t60\t4M\t*\t0\t0\tTGCA\tIIII\n"
    # Uncompressed BGZF crosses the 4 MiB boundary with only a few records.
    padding = first.rstrip() + b"\tZZ:Z:" + b"A" * 60000 + b"\n"
    bam_from_sam(bam, padding * 71 + last)
    data = bam.read_bytes()
    if not BLOCK < len(data) < 2 * BLOCK:
        raise RuntimeError("Expected one full block and a partial final block")
    key = sha256(b"NewPat-BAM-v1\0" + BLOCK.to_bytes(8, "big")
                 + sha256(data[:BLOCK]).digest() + sha256(data[BLOCK:]).digest()
                 + len(data).to_bytes(8, "big")).digest()
    reference = root / "samtools.bai"
    subprocess.run(["samtools", "index", "-b", "-o", reference, bam], check=True, timeout=30)
    unsorted = root / "unsorted.bam"
    bam_from_sam(unsorted, first + b"c\t0\tchr2\t11\t60\t4M\t*\t0\t0\tACGT\tIIII\n")
    corrupt = root / "corrupt.bam"
    damaged = bytearray(data)
    damaged[-28 - 8] ^= 1  # CRC32 of the final data block before the BGZF EOF marker.
    corrupt.write_bytes(damaged)

    for invalid in (unsorted, corrupt):
        target = root / f"reference-{invalid.stem}.bai"
        result = subprocess.run(["samtools", "index", "-b", "-o", target, invalid],
                                capture_output=True, timeout=30)
        if result.returncode <= 0:
            raise RuntimeError(f"Expected samtools to reject {invalid.name}")

    for mode, flags in (("serial", []), ("threaded", ["-@", "2"])):
        index = root / (mode + ".bai")
        command = [HELPER, "index", "-b", *flags, "-o"]
        subprocess.run([*command, index, bam], check=True, timeout=30)
        if index.read_bytes() != reference.read_bytes() or index.with_suffix(".bai.sha256").read_bytes() != key:
            raise RuntimeError(f"{mode}: unexpected BAI or BAM fingerprint")
        for region, count in (("chr2:44-44", b"71"), ("chr1:70001-70001", b"1"), ("chr1:69999-70000", b"0")):
            output = subprocess.check_output(["samtools", "view", "-c", "-X", bam, index, region], timeout=30)
            if output.strip() != count:
                raise RuntimeError(f"{mode}: unexpected read count at {region}")
        for invalid in (unsorted, corrupt):
            target = root / f"{mode}-{invalid.stem}.bai"
            result = subprocess.run([*command, target, invalid], capture_output=True, timeout=30)
            if result.returncode != 1 or target.exists() or target.with_suffix(".bai.sha256").exists():
                raise RuntimeError(f"{mode}: invalid input was not rejected cleanly: {invalid.name}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
    print("NewPat index fingerprint verified in serial and threaded modes.")
