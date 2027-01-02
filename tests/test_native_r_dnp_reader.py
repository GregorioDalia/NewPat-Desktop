"""Cross-check the packaged block reader against the original R implementation."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from newpat_scientific import dnp_pileup


class NativeDnpReader(unittest.TestCase):
    def setUp(self):
        self.source = Path(dnp_pileup.__file__).parent
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="DNP map ")))
        library = Path("/usr/local/lib/newpat/dnp_index.so")
        if not os.getenv("NEWPAT_NATIVE_TEST_PAYLOAD_ROOT"):
            if not (sys.platform == "linux" and shutil.which("cc") and shutil.which("Rscript")):
                self.skipTest("Native reader requires Linux, cc and R")
            include = Path(subprocess.check_output(
                ["Rscript", "--vanilla", "-e", 'cat(R.home("include"))'], text=True))
            if not (include / "R.h").exists():
                self.skipTest("R development headers unavailable")
            library = self.root / "dnp_index.so"
            subprocess.run(["cc", "-std=c11", "-O2", "-fPIC", "-shared", "-I", include,
                            self.source / "dnp_index.c", "-o", library], check=True)
            subprocess.run(["cc", "-std=c11", "-O2", "-fPIC", "-shared", "-DNEWPAT_DNP_WRITER",
                            self.source / "dnp_index.c", "-o", library.with_name("dnp_writer.so")], check=True)
        self.library = library
        self.writer = library.with_name("dnp_writer.so")
        self.assertTrue(library.is_file() and self.writer.is_file())

    def run_checks(self, code):
        subprocess.run(["Rscript", "--vanilla", "-", self.source / "dnp_blocks.R", self.library],
                       input=code, cwd=self.root, text=True, check=True, timeout=90)

    def test_scanner_equivalence_and_fallback(self):
        self.run_checks(CHECKS)

    def test_pipe_matches_both_readers_and_checks_identity(self):
        (self.root / "send maps.py").write_text(
            f"import sys\nsys.path.insert(0, {str(self.source.parent)!r})\n" + PROVIDER, encoding="utf-8")
        self.run_checks(TRANSFER)

    def test_boundaries_and_limits(self):
        row = b"01\t10\tA\t2\t..\tII\tzero,zero\n"
        for split in range(1, len(row) + 1):
            maps = dnp_pileup._DnpMaps(self.writer)
            with tempfile.TemporaryFile() as output:
                with maps.track(output) as index:
                    index.WINDOW = len(row) + split
                    index.write(output, row + row[:split])
                    index.write(output, row[split:] + row)
                self.assertEqual(index.records, f"01\t10\tA\t{len(row)}\t1\n".encode() * 3)
                output.seek(0)
                self.assertEqual(output.read(), row * 3)
        for data, budget in ((row * 2, 14), (row + b"X" * 50 + b"\n", 500),
                             (row + row.replace(b"zero,zero", b"x,,q"), 500)):
            maps = dnp_pileup._DnpMaps(self.writer)
            maps.remaining = budget
            with tempfile.TemporaryFile() as output:
                with maps.track(output) as index:
                    index.WINDOW = len(row) + 1
                    index.write(output, data)
                self.assertFalse(index.records)
                output.seek(0)
                self.assertEqual(output.read(), data)

    def test_threshold_uses_the_complete_sample_and_does_not_spend_the_other_budget(self):
        row = b"1\t1\tG\t1\t.\tI\tx\n"
        maps = dnp_pileup._DnpMaps(self.writer, minimum_bytes=len(row) * 2)
        for count in (1, 2):
            tasks = []
            for n in range(count):
                path = self.root / str(n)
                path.write_bytes(row)
                tasks.append((None, path, {}))
            with tempfile.TemporaryFile() as output:
                dnp_pileup._assemble_fragments(tasks, output, dnp_pileup.Cancellation(), {}, maps=maps)
        self.assertEqual([e.records.count(b"\n") for e in maps.entries], [0, 2])
        self.assertEqual(maps.remaining, 8 * 1024**2 - len(maps.entries[1].records))

    def test_truncated_fragment_and_replaced_output_cannot_publish_map(self):
        first, second = self.root / "first", self.root / "second"
        row = b"X\t11\tA\t1\t.\tI\tread\n"
        first.write_bytes(row[:-1])
        second.write_bytes(row)
        maps = dnp_pileup._DnpMaps(self.writer)
        with tempfile.TemporaryFile() as output, self.assertRaisesRegex(dnp_pileup.PileupError, "Truncated"):
            dnp_pileup._assemble_fragments([(None, first, {}), (None, second, {})], output,
                                           dnp_pileup.Cancellation(), {}, maps=maps)
        self.assertFalse(maps.entries)
        self.assertEqual(second.read_bytes(), row)
        with first.open("wb") as output, maps.track(output) as index:
            index.write(output, row)
        os.replace(second, first)
        with self.assertRaisesRegex(dnp_pileup.PileupError, "changed"):
            maps.send([first], io.BytesIO())


CHECKS = r"""
args <- commandArgs(TRUE)
source(args[1L])
newpat_dnp_index_library <- args[2L]
path <- "sample.pileup"
write <- function(text) writeBin(charToRaw(text), path)
normalize <- function(index) {
  index$reader <- index$elapsed_seconds <- NULL
  index
}
compare <- function(reader, samples = 1L) {
  expected <- newpat_dnp_index_lines(path, samples)
  actual <- newpat_dnp_index(path, samples)
  stopifnot(identical(reader, actual$reader), identical(normalize(expected), normalize(actual)))
  actual
}
rows <- paste(c("01", "1", "X", "01"), c("00010", "11", "2147483647", "12"), "A",
              3, "...", "III", c("01,1,001", "001,NA,01", "ab,a,ab", "ABC,ABC,ABC"), sep="\t")
text <- paste0(paste(rows, collapse="\n"), "\n")
write(text)
expected <- compare("lines")
stopifnot(expected$repeated_qname_rows == 2L, identical(expected$repeated_qname_row_ids, 3:4))
dll <- dyn.load(args[2L])
scanner <- getNativeSymbolInfo("newpat_scan_rows", dll)
for (window in (max(nchar(rows)) + 1L):nchar(text)) {
  actual <- newpat_dnp_index_blocks(path, file.size(path), scanner, window)
  stopifnot(identical(normalize(actual), normalize(expected)))
}
stopifnot(is.null(newpat_dnp_index_blocks(path, file.size(path), scanner, 8L)))
stopifnot(inherits(try(.Call(scanner, raw(4L * 1024L^2L + 1L)), silent=TRUE), "try-error"))
error <- tryCatch(newpat_dnp_index_blocks(path, file.size(path) + 1, scanner), error=conditionMessage)
stopifnot(identical(error, "Short read in DNP pileup"))
dyn.unload(args[2L])

# Cross a real 4 MiB boundary. Reuse across positions is not a duplicate.
prefix <- paste0("chr2\t10\tA\t1\t.\tI\t", strrep("x", 240L), "\n")
large <- strrep(prefix, 17001L)
write(paste0(large, text))
actual <- compare("blocks")
stopifnot(actual$repeated_qname_rows == 2L, actual$bytes == file.size(path))
con <- file(path, "rb")
selected <- newpat_dnp_read(actual, c(actual$rows, 1L, 17002L), con)
close(con)
stopifnot(identical(selected$V7, c("ABC,ABC,ABC", strrep("x", 240L), "01,1,001")))

# Unsupported input after complete windows must restart at byte zero.
# The final observation is part of the window even without a terminating LF.
for (tail in c(sub("\n$", "", text), gsub("\n", "\r\n", text))) {
  write(paste0(large, tail))
  index <- compare("lines")
  stopifnot(index$repeated_qname_rows == 2L, index$bytes == file.size(path))
  con <- file(path, "rb")
  last <- newpat_dnp_read(index, index$rows, con)
  close(con)
  stopifnot(identical(last$V7, "ABC,ABC,ABC"), last$V4 == 3L)
}
write(paste0(large, "1\t1\tG\t1\t.\tI\ta,,a\n"))
invisible(compare("lines"))
write(strrep(sub("\n$", "\t1\t.\tI\tA\n", prefix), 4100L))
invisible(compare("lines", 2L))
write(paste0("X\t11\tA\t1\t.\tI\t", strrep("q", 4L * 1024L^2L), "\n"))
invisible(compare("lines"))
for (bad in c("1\t1\tA\t1\t.\tI\t", "1\t0\tA\t1\t.\tI\ta\n", "1\t2147483648\tA\t1\t.\tI\ta\n",
              "1\t1.5\tA\t1\t.\tI\ta\n", "1\t1\tA\t1\t.\tI\n", "1\t1\tA\t1\t.\tI\ta\textra\n")) {
  write(paste0(strrep(prefix, 4100L), bad))
  message_of <- function(f) tryCatch({f(path, 1L); NULL}, error=conditionMessage)
  error <- message_of(newpat_dnp_index_lines)
  stopifnot(!is.null(error), identical(message_of(newpat_dnp_index), error))
}
"""


PROVIDER = r"""
from pathlib import Path
from newpat_scientific import dnp_pileup as dnp

mode = sys.argv[1]
if mode != 'real':
    print('DNP1\t1\t0\t-' if mode != 'order' else 'DNP1\t2\t0\t-')
    if mode != 'truncated':
        print('END\t1', end='' if mode == 'partial' else '\n')
    if mode == 'extra':
        print('extra')
    sys.exit(7 if mode == 'failed' else 0)

maps = dnp._DnpMaps(Path(sys.argv[-1]))
row = b'01\t0003\tA\t1\t.\tI\t' + b'z' * 240 + b'\n'
duplicate = b'X\t2147483647\tG\t3\t..,\tIII\tab,a,ab\n'
paths = []
for number, parts in enumerate(([row * 17001, b'', duplicate], [b''], [row, duplicate.replace(b'\n', b'\r\n')],
                                [duplicate, row]), 1):
    tasks = []
    for i, data in enumerate(parts):
        part = Path(f'fragment-{i}')
        part.write_bytes(data)
        tasks.append((None, part, {}))
    path = Path(f'sample-{number}')
    with Path('partial').open('xb') as output:
        dnp._assemble_fragments(tasks, output, dnp.Cancellation(), {}, maps=maps)
    Path('partial').replace(path)
    assert path.read_bytes() == b''.join(parts)
    paths.append(path)
assert all(b'ab,a,ab' not in e.records and b'zzzz' not in e.records for e in maps.entries)
maps.send(paths, sys.stdout.buffer)
"""


TRANSFER = r"""
args <- commandArgs(TRUE)
source(args[1L])
newpat_dnp_index_library <- args[2L]
Sys.setenv(NEWPAT_DNP_STREAM_INDEX = "auto")
fetch <- function(mode, n = 1L) newpat_dnp_acquire(c(shQuote("send maps.py"), mode), n)
for (mode in c("truncated", "partial", "failed", "extra", "order"))
  stopifnot(inherits(try(fetch(mode), silent = TRUE), "try-error"))
transfers <- fetch("real", 4L)
normalize <- function(x) {
  x$reader <- x$stamp <- x$elapsed_seconds <- NULL
  x
}
for (i in seq_along(transfers)) {
  path <- paste0("sample-", i)
  index <- newpat_dnp_index(path, 1L, transfers[[i]])
  previous <- newpat_dnp_index(path, 1L)
  stopifnot(identical(index$reader, c("stream", "lines", "lines", "stream")[[i]]),
            identical(normalize(index), normalize(previous)),
            identical(normalize(index), normalize(newpat_dnp_index_lines(path, 1L))))
}
stopifnot(identical(index$repeated_qname_row_ids, 1L))
# A swap, an in-place edit with unchanged size and a truncated map all fail.
bad <- transfers[[4L]]
bad$records <- bad$records[1L]
reject <- function(map) inherits(try(newpat_dnp_index("sample-4", 1L, map), silent = TRUE), "try-error")
stopifnot(reject(bad), reject(transfers[[1L]]))
for (field in c("0", "2147483648", "1.5")) {
  bad <- transfers[[4L]]
  bad$records[[1L]] <- sub("2147483647", field, bad$records[[1L]], fixed = TRUE)
  stopifnot(reject(bad))
}
con <- file("sample-4", "r+b")
writeBin(charToRaw("Y"), con)
close(con)
stopifnot(reject(transfers[[4L]]))
writeBin(raw(), "sample-1")
stopifnot(inherits(try(newpat_dnp_index("sample-1", 1L, transfers[[1L]]), silent = TRUE), "try-error"))
"""
