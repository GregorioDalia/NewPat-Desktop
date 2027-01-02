# PERF-25 integrated BAM scan experiment

This Linux development experiment runs only on disposable copies of the
synthetic timing data. It has no application entry point. Do not install
the private binaries, put them on the normal PATH or use the probe for
analysis. It deliberately covers one local BGZF BAM with coordinate order,
a BAI-compatible dictionary without M5, a plain indexed reference and the
default caller settings. It does not implement other input modes.

## Reproduce from the repository root

Use a native Linux scientific test environment with Python 3.12 (including
`python3` on PATH), pytest, psutil 7.2.2, Rscript with the NewPat packages
and R headers, GNU make, a C compiler, GNU ld, `prlimit`, `sha256sum` and
Linux process memory reporting. Set `SAMTOOLS_SRC` to an already configured
and built samtools 1.25 release tree with its bundled static HTSlib 1.25.
Run in a clean shell without inherited NewPat overrides. Use a checkout
and build directory without spaces. The build reuses the release objects
and links extra binaries in the temporary directory.

```bash
set -eu
: "${SAMTOOLS_SRC:?set the path to the configured samtools 1.25 tree}"
export PYTHONPATH="$PWD/src"
export PATH="$SAMTOOLS_SRC:$PATH"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
work=$(mktemp -d)
export PERF25_TOOLS="$work/bin"
make -C "$SAMTOOLS_SRC" -f Makefile -f "$PWD/scripts/perf25/probe.mk" \
    PERF25_OUT="$PERF25_TOOLS" perf25
python3 scripts/perf25/fixture.py "$work/dense"
python3 scripts/perf25/fixture.py "$work/sparse" --sparse
cmp "$work/dense/sample_0001.bam" "$work/sparse/sample_0001.bam"
python3 -m pytest -q scripts/perf25
python3 scripts/perf25/compare.py "$work/dense" "$PERF25_TOOLS" \
    --pairs 4 > "$work/dense.jsonl"
python3 scripts/perf25/compare.py "$work/sparse" "$PERF25_TOOLS" \
    --pairs 4 --callers both > "$work/sparse.jsonl"
printf 'Disposable inputs, binaries and measurements in %s\n' "$work"
```

All qualification files can be discarded after review. The comparator
deletes trial directories, including indexes, pileups and range logs, after
each comparison. The pytest cases use their own temporary directories.
The input generator refuses to replace an existing directory. It preserves
the timing fixture's calls, adds unique name prefixes derived from 144
pseudorandom bytes per record (seed 25), then appends one mapped record
past the final target and one unplaced record. The sparse variant keeps the
first three loci per panel. The native table test omits the name padding.

## What runs

- Each comparison starts with stock `samtools index -b` and independent
  ordered `mpileup -l` calls. Every subsequent arm must match the SHA-256
  of that full BAI and every pileup. DNP map size, row count and number of
  rows with repeated names must match too.
- The ordinary arm calls NewPat's private index manager and acquisition
  functions with a fixed grant after input checks. Only the tool locations
  are redirected to the local build. The engine can use chromosome tasks,
  the bounded target selection or an ordered scan. The combined arm runs
  DNP then SNP in one private index scope. The second request must reuse
  exactly that run's BAI.
- The integrated binary intercepts HTSlib calls in a dedicated link of
  samtools. It indexes original virtual offsets before pileup filtering.
  Each consumer retains its own BED and settings. In the combined arm
  the first process also serializes all records to a bounded pipe in BAM
  format at compression level zero. SNP reads the pipe. This entails
  extra serialization, parsing and waiting for the slower consumer.
  The supervisor discards the group on failure. No application fallback
  or activation rule is introduced.
- `test_tables.py` compares the unpadded integrated outputs to ordinary
  native serial calls. It injects the DNP pileup at the single-sample
  acquisition boundary and uses the SNP pileup import. Both callers use
  the existing scientific code. The comparison covers pileups, final
  tables, genotype summaries, expected counts and archived table hashes.
  Plot rendering and resource reports are outside the byte comparison.

## Reading the JSON lines

Pair zero uses a separate instrumented build. GNU ld wraps `read` in the
static link, and the recorder keeps only positive ranges read from the
original local BAM inode. The sum of the lengths is `source_bytes`.
The interval union must cover the input exactly. Subtracting its length
gives `reread_bytes`, including read-ahead, header checks and EOF seeks.
This excludes bytes sent through the pipe, temporary files, reads of
other inputs and physical storage or cache traffic. This diagnostic is
specific to the tested HTSlib local file backend.

Pairs one and three start integrated, pairs two and four start ordinary.
Each arm uses the uninstrumented build. Times are seconds. `acquisition`
starts after the common input checks and ends after the private BAI and
pileups. `through_map` is the R interval from starting the DNP helper to
a usable row map. It includes both callers in the combined arm. `wall`
includes command startup and shutdown. `cpu` is user plus system time
reported for the completed child tree. `peak_pss_mib` is the largest
sampled sum of process PSS, with a 20 ms wait between polls. Short peaks
can be missed. Digest comparison and final scientific calculations are
outside these clocks. No cache eviction or installed-machine inference
is implied. See the PERF-25 section of `docs/PERFORMANCE.md` for results.
