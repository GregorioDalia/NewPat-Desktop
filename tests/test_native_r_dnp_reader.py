"""Cross-check the packaged block reader against the original R implementation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from newpat_scientific import dnp_pileup


class NativeDnpReader(unittest.TestCase):
    def test_scanner_equivalence_and_fallback(self):
        source = Path(dnp_pileup.__file__).parent
        with tempfile.TemporaryDirectory() as tmp:
            library = Path("/usr/local/lib/newpat/dnp_index.so")
            if not os.getenv("NEWPAT_NATIVE_TEST_PAYLOAD_ROOT"):
                if not (sys.platform == "linux" and shutil.which("cc") and shutil.which("Rscript")):
                    self.skipTest("Native reader requires Linux, cc and R")
                include = Path(subprocess.check_output(
                    ["Rscript", "--vanilla", "-e", 'cat(R.home("include"))'], text=True))
                if not (include / "R.h").exists():
                    self.skipTest("R development headers unavailable")
                library = Path(tmp) / "dnp_index.so"
                subprocess.run(["cc", "-std=c11", "-O2", "-fPIC", "-shared", "-I", include,
                                source / "dnp_index.c", "-o", library], check=True)
            self.assertTrue(library.is_file())
            subprocess.run(["Rscript", "--vanilla", "-", source / "dnp_blocks.R", library],
                           input=CHECKS, cwd=tmp, text=True, check=True, timeout=90)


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
stopifnot(expected$repeated_qname_rows == 2L)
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
