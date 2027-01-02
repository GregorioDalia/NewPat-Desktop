# PERF-26 native experiments

Run these development probes only on disposable synthetic inputs. They are
outside the application, scientific image and installer. Each run varies
one factor, retains the ordinary scientific code and writes an aggregate
JSON document only after all comparisons pass.

## Reproduce

Use the repository root in a clean Linux shell. These commands require
Python 3.12 with pytest and psutil, Linux pidfds, process PSS and I/O
accounting, Rscript with the NewPat packages, Poppler's `pdftoppm`, GNU
make and ld, a C compiler and OpenSSL development files. Set
`SAMTOOLS_SRC` to an absolute path to the configured and built samtools
1.25 release with its static HTSlib 1.25 and libdeflate. Use paths without
spaces for compilation. Set TMPDIR to a suitable local volume for test
inputs and output. The recorded series used ext4 for both.

```bash
set -eu
: "${SAMTOOLS_SRC:?provide the samtools 1.25 build directory}"
export PYTHONPATH="$PWD/src"
export PATH="$SAMTOOLS_SRC:$PATH"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
work=$(mktemp -d)
export PERF26_TOOLS="$work/tools"
make -C "$SAMTOOLS_SRC" -f Makefile -f "$PWD/scripts/perf26/hash.mk" perf26-tools
python3 -m pytest -q scripts/perf26

mkdir "$work/trials" "$work/hash-large"
python3 scripts/perf25/fixture.py "$work/snp" --small
python3 scripts/perf25/probe.py "$work/snp" "$PERF26_TOOLS" snp oracle "$work/stock"
cp "$work/stock/snp.pileup" "$work/snp/"
python3 scripts/perf25/fixture.py "$work/dense"
python3 scripts/perf26/prep_fixture.py "$work/dense" "$work/prep"
mkdir "$work/hash"
bam="$work/dense/sample_0001.bam"
cp "$bam" "$work/hash/"
samtools merge -@ 2 --no-PG -o "$work/hash-large/sample_0001.bam" \
    "$bam" "$bam" "$bam" "$bam" "$bam" "$bam" "$bam" "$bam"

for name in snp prep hash hash-large; do
    python3 scripts/perf26/compare.py "${name%%-*}" "$work/$name" "$work/trials" \
        --pairs 4 > "$work/$name.json"
done
printf 'Inputs, private tools and four reports in %s\n' "$work"
```

The stock pileup must match the unpadded SNP input from PERF-25. The
eight-copy merge increases the volume of compressed bytes for the hash
test only. It is never used for genotyping. Results can vary with the
host, toolchain, font files, cache and load. Discard the temporary tree
after review. No trial reuses indexes, pileups or reference validation
markers produced by a previous trial. The fixed SNP input is prepared
once outside the experiment.

## Factors and controls

- **SNP.** Run the original serial SNPcall R script with its own optional
  phase recorder off and on. The profiled interval covers one read and
  window-planning step, three calls per calculation phase, and two calls
  each for writing and plots. The residual includes package loading,
  bookkeeping, startup and shutdown. The tabular output, genotypes and
  expected observations are checked against the prior control. After
  timing, rasterize all pages of each of the five PDFs at 72 dpi and
  compare their pixel digests within the series.
- **Preparation.** Check the uncompressed FASTA and FAI on the client
  path, read the BAM header and verify all four M5 tags in both arms.
  Then run the engine's full FASTA check and fresh private checked BAI
  in sequence or concurrently. Keep one FASTA reader, four extra decoder
  threads and the same original files. The engine marker must match
  the client digest and an independent file hash. The measured overlap
  is the intersection of two intervals inside the pair clock.
- **Fingerprint.** Both arms link the stock checked BAI builder to the
  same diagnostic read observer, use two extra decoder threads and
  compute one full SHA-256 with OpenSSL EVP. The ordinary arm reopens the
  file for a separate sequential pass. The integrated arm hashes the
  original compressed bytes returned by the local HTSlib backend. Only
  the new suffix of the contiguous prefix is added. An early 28-byte
  EOF probe beyond the prefix is counted and deferred until the stream
  reaches it. Unexpected gaps, incomplete coverage or changed file
  identity fail the trial. A missing EOF marker on an otherwise readable
  legacy file retains the checked builder's review verdict. Computing
  a digest does not certify a BAM or authorize index reuse.

Both preparation and fingerprint reports must match a single-threaded
stock `samtools index -b` run before the first timed arm. A truncated
header is rejected at this boundary. Use the supervisor in the example
above, since the low-level threaded probes expect validated inputs.
The independent file checks use Python's `hashlib.file_digest`. Each
case verifies inputs again after its last pair and compares the complete
evidence object of every arm with its first successful control.

## Measurement boundaries

Pair zero warms each mode and is excluded from summaries. Odd pairs
run the variant first, even pairs the ordinary arm first. Keep the
reports in execution order. Calculate deltas by subtracting the ordinary
value from the variant within each numbered pair before taking a median.

- `wall` covers the child command including launch and shutdown. `cpu`
  is user plus system time of the reaped process tree. Phase fields
  are seconds and can be nested. For example, `pair` includes the engine
  FASTA and BAI intervals, and `index_and_fingerprint` includes `index`.
- `peak_pss_mib` is the maximum sampled process-tree PSS. The observer
  also samples regular files in the trial directory and includes their
  final sizes. `peak_workspace_bytes` counts logical file lengths and
  `peak_allocated_bytes` counts allocated blocks. Directory metadata,
  open unlinked files, fixed inputs and binaries are excluded. There is
  a 10 ms wait between polls. Short peaks and brief index files can be
  missed. The exact BAI length is recorded independently.
- Linux `io.rchar` and `io.wchar` count logical process I/O through
  completion of the trial script including waited-for children, pipes,
  imports, evidence checks and result writing. `read_bytes` and
  `write_bytes` are kernel storage counters subject to caching and
  delayed writes. Only `source_io` isolates the BAM reads during the
  fingerprint experiment. The live observer, input comparison, stock
  indexer and PDF raster comparisons are outside the timed child.

See `docs/PERFORMANCE.md` and `docs/validation/1.0-perf26-linux.json`
for measurements and limitations.
