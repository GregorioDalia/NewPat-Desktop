# Performance diagnostics

NewPat can record wall time, CPU, memory, I/O and process activity for a single analysis. To measure normal elapsed time, run without monitoring. To locate a bottleneck or investigate a failure, repeat with diagnostics enabled and keep the inputs, settings and resource allocation fixed.

## BAM decompression

The scientific image builds [libdeflate](https://github.com/ebiggers/libdeflate) from a pinned
upstream archive and links it into samtools. HTSlib still reads and checks
the BGZF blocks and indexes the records. The CPU policy, target selection
and private index lifetime are unchanged. By default each new experiment builds its
own index when needed. For a [selected BAI](RESOURCES.md#lifetime-of-private-alignment-indexes), include whole-file verification and any separate paired-read checks in the total.

When comparing builds, record the bundled codec from the component inventory
along with the samtools version. Compare fresh processes with identical BAM
bytes, panels and CPU grants. Measure both the full analysis and the index
interval included in it. A faster decoder can lower CPU work without reducing
elapsed time by the same proportion. Installed Windows and macOS results
require separate measurements.

## Measure an analysis

1. Record the application version and check the environment. In the terminal menu, use **8**.
2. Choose the analysis and a new run name. For DNPcall, select a BAM, its matching indexed reference FASTA, and a DNP panel. Include the cost of building the private alignment index and measure any temporary data written during acquisition.
3. Confirm the input, output, settings and execution mode. Run the analysis normally.
4. Start a second run with a new name. Choose the launch option with performance diagnostics, or pass the global `--performance-diagnostics` option before the analysis command.
5. Open `run-report.html` in the second run. Inspect performance diagnostics and compare the scientific tables from both runs.

```sh
newpat --performance-diagnostics dnp-call \
  --bam "/data/sample.bam" --reference "/data/genome.fa" \
  --panel "/data/DNP_list.txt" --run-name dnp-profile-01
```

The same global option works for a workflow. `newpat --performance-diagnostics wizard` proposes a diagnostic run in the guided menu, where the launch summary also offers ordinary execution. The engine must advertise `performance-diagnostics-v1`. [Packaged launchers](USER_GUIDE.md)

## Comparing serial and automatic execution

| Mode | Global options |
| --- | --- |
| Serial | `--execution-mode serial` |
| Automatic | `--execution-mode auto` |
| Automatic with up to two workers | `--execution-mode auto --max-workers 2` |

Each run records its fixed allocation at admission. Each phase selects its pool when its inputs are available, within the run's CPU, memory and worker ceilings. A coordinator is accounted for separately. Nested work cannot multiply the worker limit. DNP can acquire different chromosomes concurrently. It builds a row map for each sample during assembly or in a separate pass, then computes blocks in R. Start with the same requested limits, normally **32 MiB of raw input** and **64 loci** per block. Record both requested and effective targets. Indivisible groups can exceed them. Raw pileup bytes and resident R memory measure different things. [Resource policy](RESOURCES.md)

In the terminal menu, change parallelism and block size in the run summary. Save reusable defaults in the resources, performance and provenance preferences. On Windows, set `$newpat` to the installed CLI launcher as shown in the [user guide](USER_GUIDE.md), then run the two commands from the folder containing the inputs.

```powershell
& $newpat --execution-mode serial dnp-call --bam ".\sample.bam" --reference ".\genome.fa" --panel ".\DNP_list.txt" --run-name dnp-serial-01
& $newpat --execution-mode auto dnp-call --bam ".\sample.bam" --reference ".\genome.fa" --panel ".\DNP_list.txt" --run-name dnp-auto-01
```

Check overlapping worker events in `work/parallel/*.jsonl` for actual concurrency. For DNP acquisition inspect the observed processes in `work/dnp-pileup.json`. For SNP BAM acquisition, inspect the strategy, fallback reason and observed process count in the sample’s `work/snp-acquisition.json`. For a multi-sample workflow, follow the work directory recorded for each step and inspect the outer sample events separately.

### Separating startup, validation and completion

Time the whole engine process from launch through exit. For a sequential plan, subtract the sum of the step durations in `workflow-state.json` to measure time outside the steps. Do not use that subtraction when steps overlap. In a separate diagnostic run, use the start and end events in `phases.jsonl` to separate `plan-preflight`, per-step `preparation`, `r-execution` and `output-validation`. Preparation and output checks are already included in the step times. The interval from the final step to process exit includes any remaining summaries, publication and shutdown.

The engine still checks imported tables during preflight and again when preparing a step. Ordinary space-separated fields and short unsigned integers take a simpler parsing path. Quoting, escapes, additional whitespace characters and decimal notation retain their original parsers. Compare the same tables, warnings and rejection cases before accepting a timing.

For desktop references, measure registration, reopening the catalog, selecting the reference, each preview and starting the reviewed plan separately. Each preview and launch still requires complete reference digests. For files of at least 32 MiB the desktop can read the next 2 MiB block while hashing the current block in order. A dry run ends before the engine starts. Report it separately from the time of an installed analysis.

### Time to the first usable result

Measure each analysis separately, then repeat with the same samples in a chained plan and with saved calling tables. Keep prenatal and postnatal CPI distinct. Check family assignments, site counts, summary values and the original rows before accepting a timing. Record engine exit, archive readiness, the displayed overview and the first usable table or curve separately. State whether the timing includes the desktop runtime, virtual machine startup and rendering.

Opening or refreshing a result requests one checked archive view (`runs.open`). A complete genotype summary can also prepare bounded row positions for later pages. The first signed page still verifies its digest. Filtered pages have independent indexes. For interactive timings distinguish the first filter, navigation within it, clearing the filter and applying it again. The search waits 150 ms after the last edit to coalesce typing. Clearing the filter starts a request immediately. Include that delay in user-visible timings, separately from service latency.

When reusing archived calling tables, time draft creation, preview and submission separately. Each action checks the parent archive again and uses the same parsed inventory to select count tables within that action. The checks still cover recorded output digests, including files outside the new plan. The desktop skips preparing the result view and reads family assignments from the inventory only when the draft lacks them. A change to the parent record, GUI snapshot or inventory during selection invalidates the operation. For a comparison, use copies of the same archived experiment and verify the original files, selected tables, family roles, executed steps and result rows. Report time to the job manager separately from time to the first usable result.

### Measuring process scheduling in the engine

The R equivalence check records two synthetic comparisons under `pool_comparison` in `r-equivalence.json`. Both use the current checkout and exclude the first round from the measured trials. Timings are descriptive. A change to the expected reads, coverage or worker limits fails the check.

- `dispatch` compares a serial scan, a two-worker pool with the previous 50 ms sleep and the current two-worker pool. Each set uses all six orders of the three variants. One sparse BAM exercises chromosome tasks. Two and six copies exercise independent sample tasks. Each pileup must match a direct samtools scan byte for byte.
- `snp` alternates sequential and automatic estimation for two distinct BAMs with a fresh private index directory on every run. Six pairs include the R budget query, required indexes and optional coverage checks. The planner receives two CPUs and 3,072 MiB. The container retains its qualification limits. The fixtures have 10 and 9 reads at the target, with most reads outside it.

Compare `ms` only within a group. `peak` counts observed concurrent pileup processes. `index_overlap_ms` measures the intersection of index preparation intervals, which include setup and cleanup. Full workflow time, peak memory on the installation and performance against a released version require separate runs.

### Measuring experiment queue times

The performance verification container runs the admission benchmark from the source repository (`scripts/benchmark_admission.py`). It uses the real reservation files and admission policy with a fixed capacity of 4 CPUs and 3,905 MiB. Each client streams the bundled timing BAM through one samtools process. The count must be 128,000 and every stream must reproduce the reference SHA-256. The test checks the grants and reservation cleanup. It isolates scheduling costs from the time spent running a complete analysis.

The performance report stores the settings, input digest and observations in `queue_comparison`. Each scenario includes a warm-up pair and six measured pairs in alternating order. Both variants run the same checkout. The control reproduces the former 300 ms sleep and counts pending desktop requests without their limits. The candidate waits for a local notification or the same timeout and considers pending limits when all requests fit.

| Scenario | Submission order | First request |
| --- | --- | --- |
| `single`, `single-cap` | One client | Automatic, then capped in the second scenario |
| `ready`, `ready-cap` | Both registered before the first allocation | Automatic or capped |
| `late`, `late-cap` | Second registers after the first payload starts | Automatic or capped |
| `queued-peer-cap` | Second has no ticket at first allocation | Automatic, with a capped second request |

A cap specifies one CPU and 1,024 MiB. The two payloads share one container and use one worker each. The scheduler records each grant without applying a separate cgroup to each reader. The first client retains its grant at least until the second tries admission. This preserves the ordering even when a short payload finishes during a scheduling delay.

For each client, `submitted_ms` is the offset from group start, `admission_ms` covers the capacity check through the grant and `elapsed_ms` covers submission through release. `group_ms` ends at the last release. In the blocked late case, `handoff_ms` measures the gap from the first registration's exit to the second grant, floored at zero if cleanup returns later. `memory.max_bytes` is the largest observed total for the isolated container, including the coordinator and cache. The sampler reads the reported cgroup usage counter approximately every 5 ms, so short spikes can be missed. An unavailable counter leaves the value null. The measurements have no speed threshold.

### Paging through input loci before analysis

The desktop indexes an input table on its first review for each marker and search. It keeps up to eight views in memory, each with at most 1,024 byte offsets at complete record boundaries. Subsequent requests reuse counts and the initial SHA-256 while the file identity and change indicators match. Applying exclusions still reads and hashes the entire original. The index contains no table rows and is never written to disk.

On Linux AMD64 a 100,000-row synthetic SNP table (2,488,944 bytes, warm cache) took 369 ms for the first 100-row page, including indexing. Ten further pages at different offsets took a median 0.91 ms, compared with 409 ms at `06966c8` when each request scanned the whole table. The two readers ran in alternating order and returned identical pages, counts and file digests. These are reader timings only. Plan preparation and rendering add separate costs.

### Multi-sample DNP acquisition check

The Linux native engine was run on the same three synthetic BAMs before and after the change from one joint pileup to one pileup per sample. The reference had two 1,024-base contigs. Two BAMs supplied 30 reads each on different contigs; the third BAM had no reads. The panel contained adjacent positions 41–42 and 61–62 on each contig. Each 80-base read started at position 20 and matched the reference. The fixture used the BAM writer in `tests/test_native_r_dnp_indexes.py`.

| Run mode | Joint pileup, wall time (s) | Separate pileups, wall time (s) | Median joint → separate (s) |
| --- | --- | --- | --- |
| Serial | 4.642, 4.905, 4.537 | 4.279, 4.467, 4.106 | 4.642 → 4.279 |
| Automatic, two-worker ceiling | 5.507, 5.558, 5.967 | 4.817, 5.279, 5.519 | 5.558 → 5.279 |

Three paired runs per mode used R 4.4.2 and samtools 1.25, with the joint acquisition at commit `d83f729`. The two implementations ran in alternating order on a shared host. Timing covered the native engine, including parsing, R computation, plots and output validation. BAQ was disabled, the block limit was one locus and diagnostic pileups were retained. In these conditions both acquisition strategies used one samtools worker. Automatic mode used two R workers. The joint pileup occupied 6,096 bytes and the three sample files occupied 5,840 bytes in total. These measurements describe this small fixture. Production-scale processing and other resource settings need separate measurements.

### Reading long DNP pileup rows

The engine writes one seven-column pileup per sample, including in multi-BAM experiments. For blocks averaging at least 64 KiB per requested row, the R reader now attempts the same tab decoder used for joint pileups. It keeps the standard scanner for shorter seven-column rows, blocks over 32 MiB and unsupported input. The 64 KiB cutoff is a heuristic between the original timing sample (23 KiB per row) and the long-row test (188 KiB per row). The block planner, worker limits and scientific checks are unchanged.

The Linux x86-64 comparison timed the entire DNP-only engine process with a budget of four CPUs and 3,905 MiB. All three builds used R 4.5.0 and two R workers. Stable used samtools 1.21 and both development builds used 1.25. For the long rows, each alignment in `examples/synthetic-trio/timing/timing.bam` was repeated four times in place. Each name received a suffix from `_0` to `_3` and trailing `x` characters to reach 45 bytes. The original panel and reference yielded 128 loci, 512 pileup rows and 98,317,168 bytes. The synthetic BAM compresses well, so these runs measure a large pileup with little BAM indexing work.

| Version | Engine time by round (s) | Median (s) | Median R block phase (s) | Median peak PSS (MiB) |
| --- | --- | ---: | ---: | ---: |
| A · 0.9.100 (`9bdfcc6`) | 30.752, 30.098, 31.947 | 30.752 | 22.205 | 935 |
| B · 1.0 before (`178bb8b`) | 31.175, 30.874, 31.288 | 31.175 | 21.992 | 872 |
| C · 1.0 with the reader change | 19.882, 19.202, 19.762 | 19.762 | 10.885 | 872 |

One warm-up per version was excluded. The round orders were ABC, CAB and BCA on a shared host. PSS was sampled across the process tree about every 150 ms. In B and C, the median sum of read times across workers fell from 19.555 to 1.175 s while the corresponding compute times were 17.038 and 17.073 s. These sums overlap. The elapsed saving is the difference in engine medians, 11.413 s. All twelve runs produced identical table and genotype bytes, with 2,400 REF, 1,600 ALT and zero other reads per locus. Machine-specific results require an installed benchmark.

### Private BAM indexing before DNP acquisition

The [index allocation](RESOURCES.md#run-budget-and-workers) applies to automatic DNPcall acquisition. The engine can decompress blocks of a large BAM concurrently even if all panel loci are on one chromosome. Building a private BAI still reads the whole BAM. DNPcall and SNPcall can share it within that experiment.

The following comparison used Linux x86-64, Python 3.12.16, R 4.5.0, libdeflate 1.23 and the samtools version for each engine (1.21 for A, 1.25 for B and C). The synthetic input came from `scripts/benchmark_caller_overlap.py prepare` with `--background-reads 32000000 32000000`. The two BAMs contained 64.16 million reads in total, including 64 million outside the panels. The ordinary combined plan used both samples and all 128 loci per panel. The DNP-only plan used the first 32 loci and the first BAM (3,480,242,174 bytes). Each BAM had a valid adjacent index. CPU affinity and a 6,144 MiB planning allowance were fixed for each comparison. Each run used a new working directory on a shared host with the filesystem cache enabled.

| Plan | CPUs | Round order | A · 0.9.100 (`9bdfcc6`) | B · 1.0 (`7507cc2`) | C · 1.0 with threaded indexing | Private index time B → C |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| DNP + SNP | 8 | ABC, CAB, BCA | 35.696 s | 34.907 s | 28.411 s | 14.178 → 7.777 s |
| DNP only | 6 | BAC, CAB | 7.446 s | 21.245 s | 10.917 s | 14.738 → 4.765 s |
| DNP only | 4 | ACB, BCA | 5.577 s | 21.283 s | 13.380 s | 14.947 → 7.504 s |
| DNP only | 1 | CAB, BAC | 5.872 s | 21.029 s | 20.675 s | 14.689 → 14.446 s |

Times are medians after excluding one warm-up per version and configuration. Engine time includes startup, computation, output and internal validation. The final column measures the union of index build intervals within the engine time. All runs reproduced the expected scientific table and genotype hashes. Separate checks verified allele counts and genotypes at 512 sample/locus combinations per combined run and 32 per DNP-only run.

With eight CPUs, median engine CPU consumption rose from 61.88 to 67.02 CPU-seconds between B and C. Median peak proportional memory across the process tree was 837 and 815 MiB respectively, sampled about every 125 ms. Each of the two index processes used two decoders. SNPcall reused both private indexes. The combined plan finished sooner in all three rounds.

For the single BAM, 0.9.100 could read the target region using the supplied index. Both 1.0 builds independently verified the input by rebuilding the index, protecting against an incorrect adjacent index. Threading narrowed this gap at four and six CPUs. Both builds used the same single-threaded command with one CPU. These short series describe the tested workloads and do not establish a general speedup on installed systems.

### Two callers on distinct disk-backed alignments

The 1.0 development benchmark ran the complete DNPcall and SNPcall engine steps on two different synthetic BAMs with 1,128,000 and 432,000 reads (149.3 MiB combined). Both panels covered 128 loci on four contigs. The two samples had different expected genotypes and coverage. Timing included engine startup, both callers, plots and internal output validation. After each run, the benchmark also compared the eight output tables by SHA-256 and verified the expected alleles, counts and genotypes across 512 sample/locus results.

The ordinary combined plan finished DNPcall before starting the SNPcall steps in the same experiment. The prototype launched two independent plans concurrently with the same total CPU and memory allowance. It split CPU affinity between the plans whenever at least two CPUs were available. On one CPU both plans shared the same core. Each split plan received half of the planning allowance. The experiment used 6,144 MiB at one, two and four CPUs, then 3,072 MiB at four CPUs. All inputs, working files and outputs used ext4 on a virtual Linux disk with the cache warm. R was 4.4.2 and samtools/HTSlib were 1.25.

| CPUs | Total planning allowance | Combined plan, median (s) | Concurrent plans, median (s) | Change in median wall time |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 6,144 MiB | 33.53 | 38.44 | +14.6% |
| 2 | 6,144 MiB | 28.01 | 18.94 | -32.4% |
| 4 | 6,144 MiB | 26.35 | 19.77 | -25.0% |
| 4 | 3,072 MiB | 33.35 | 20.79 | -37.7% |

At four CPUs, running the same two independent plans sequentially took 34.83 s at 6,144 MiB and 40.10 s at 3,072 MiB. This control preserves the per-plan allocations and changes only the launch order. Each separate plan built its own pair of private alignment indexes. The combined plan built one pair and reused both indexes in SNPcall. At four CPUs the combined plan admitted two SNP sample workers with 6,144 MiB and one with 3,072 MiB. Each cell is the median of three measured runs. Percentages compare the two medians in the same row.

A separate paired comparison kept the ordinary combined plan, four CPUs and 6,144 MiB. Reusing the verified alignment indexes for the SNP memory estimates changed the median time for the two estimates together from 2.12 s to 0.48 s. Median whole-job time changed from 27.95 s to 27.51 s (-1.6%). Both versions admitted the same number of SNP sample workers and produced identical tables. The estimates were faster in all three pairs. Whole-job time improved in one pair and increased in two, so this run establishes a saving in the estimation phase only.

These timings apply to this fixture and host. Benchmark representative multi-gigabyte inputs on the target desktops before selecting an automatic policy. Individual timings, measured caller overlap and index-reuse results are available in the [aggregate benchmark results](validation/1.0-caller-overlap-linux.json).

To reproduce from the development checkout on Linux, put Python 3.12 with the NewPat dependencies, R with the scientific dependencies, samtools, `taskset` and `findmnt` on `PATH`. Use a disk-backed working directory with space for repeated runs. The following commands create new input and output directories. If `Rscript` runs inside a container, its wrapper must expose the scientific payload from `NEWPAT_BENCHMARK_SOURCE` for each process.

```sh
git worktree add --detach ../newpat-bench-base 73e9508cf537fda5659ba5fd17307b7eda942ec1
git worktree add --detach ../newpat-bench-index 40882cc7430c7f9ffe432d412a4d3c27d5fa2763
python scripts/benchmark_caller_overlap.py prepare ../newpat-bench-inputs
python scripts/benchmark_caller_overlap.py run ../newpat-bench-inputs ../newpat-bench-schedules \
  --baseline-revision ../newpat-bench-base --cpus 1 2 4 --memory-mib 6144 --rounds 3
python scripts/benchmark_caller_overlap.py run ../newpat-bench-inputs ../newpat-bench-lower-memory \
  --baseline-revision ../newpat-bench-base --cpus 4 --memory-mib 3072 --rounds 3
python scripts/benchmark_caller_overlap.py run ../newpat-bench-inputs ../newpat-bench-probes \
  --baseline-revision ../newpat-bench-base --compare-revision ../newpat-bench-index \
  --cpus 4 --memory-mib 6144 --rounds 3
```

### DNPcall and SNPcall within one experiment

The development engine at `8f9f8b1` can overlap the two callers in the same experiment. The comparison used the two synthetic BAMs described above. For each profile both modes ran the same plan on the same revision, with identical parameters and inputs. Each mode ran once to warm up, then three times in alternating order. Linux enforced the CPU affinity. The memory figures are allowances for NewPat's planner. The test used a warm ext4 filesystem, R 4.4.2 and samtools/HTSlib 1.25. Timing starts at engine launch and ends after the callers, their plots and internal validation finish.

| CPUs | Planning memory | Ordinary median | Experimental median | Change | Observed DNP/SNP overlap |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 3,072 MiB | 29.23 s | 30.07 s | +2.9% | 0 s |
| 4 | 6,144 MiB | 25.53 s | 19.50 s | −23.6% | 14.00–15.10 s |
| 2 | 6,144 MiB | 24.23 s | 20.87 s | −13.9% | 13.08–13.42 s |

With 6,144 MiB the experiment admitted both callers and finished sooner in all three pairs on each CPU profile. Each caller received two workers at four CPUs and one at two CPUs. At 3,072 MiB the estimated DNP task alone required 2,048 MiB, beyond its 1,228 MiB usable share. The engine used its ordinary schedule in every repeat. Including the admission check, this mode was slower in two of three pairs. A separate functional run restricted to one CPU used the ordinary schedule immediately and skipped the admission probes.

All modes produced the same eight scientific tables by SHA-256. The benchmark independently checked 512 sample/locus results against expected alleles, counts and genotypes in every run. Each BAM had one private index generated and reused by the other caller. All steps wrote one experiment state. [Individual timings, allocations and validation results](validation/1.0-integrated-callers-linux.json)

The ordinary scheduler remains the default. These measurements cover a 149.3 MiB synthetic workload on one Linux host. The next comparison needs multi-gigabyte BAMs on Windows and Apple Silicon, including cold-cache runs. Desktop preparation, VM startup and PDF reporting also contribute to the elapsed time seen by a researcher.

These commands reproduce the three comparisons with the Linux prerequisites above.

```sh
git worktree add --detach ../newpat-overlap-bench 8f9f8b1eed7f1999b32cc4f76d60e4c7e832354a
cd ../newpat-overlap-bench
python scripts/benchmark_caller_overlap.py prepare ../integrated-inputs
python scripts/benchmark_caller_overlap.py run ../integrated-inputs ../integrated-4cpu-3g --integrated --cpus 4 --memory-mib 3072 --rounds 3
python scripts/benchmark_caller_overlap.py run ../integrated-inputs ../integrated-4cpu-6g --integrated --cpus 4 --memory-mib 6144 --rounds 3
python scripts/benchmark_caller_overlap.py run ../integrated-inputs ../integrated-2cpu-6g --integrated --cpus 2 --memory-mib 6144 --rounds 3
```

### Single-experiment timings on two multi-gigabyte BAMs

The two synthetic BAMs total 4,459,258,252 bytes and contain 41.16 million reads. Of these, 41 million map outside the panels on one synthetic contig. This fixture exercises full-file indexing and a sparse target panel on large files. The engine analyzed 128 DNP and 128 SNP loci for each of two samples. Each revision ran both schedules on the same warm ext4 filesystem with four CPUs assigned by affinity and a 6,144 MiB planning allowance. One warm-up per mode preceded three alternating pairs.

| Engine | Ordinary median | Experimental median | Change between medians | Measured pairs with both callers active |
| --- | ---: | ---: | ---: | ---: |
| Before early index preparation | 49.79 s | 55.94 s | +12.3% | 0 of 3 |
| With early index preparation | 50.32 s | 37.17 s | −26.1% | 3 of 3 |

Previously, checking whether the SNP workload fit the memory allowance required scanning a BAM before its private index existed. The optional scan timed out in each trial and the job used the ordinary schedule. The revised engine builds the private index when coverage first needs it. DNPcall and SNPcall both reuse that index. The elapsed times include building both indexes, calling, plotting and engine validation. All three measured pairs completed sooner with overlap, by 26.0–27.0%. The eight scientific tables matched byte for byte across all 16 executions, including the warm-ups. Each execution passed 512 independent sample/locus checks. [Individual timings, verification and input fingerprints](validation/1.0-multigigabyte-callers-linux.json)

To reproduce, run the following from the development checkout with the Linux prerequisites above. Use the same input directory for both revisions and distinct output directories.

```sh
git worktree add --detach ../newpat-before-early-index 0b026f60ed444d7edd15efe5e079f265c3522bd6
python scripts/benchmark_caller_overlap.py prepare ../large-inputs --background-reads 21000000 20000000
python scripts/benchmark_caller_overlap.py run ../large-inputs ../large-before --integrated --cpus 4 --memory-mib 6144 --rounds 3 --baseline-revision ../newpat-before-early-index
python scripts/benchmark_caller_overlap.py run ../large-inputs ../large-after --integrated --cpus 4 --memory-mib 6144 --rounds 3
```

### Unequal panel sizes on the same pair of BAMs

The engine at `1acf36b` ran both schedules on the 149.3 MiB fixture described above. Four CPUs were assigned by affinity on Linux AMD64 with R 4.4.2 and samtools/HTSlib 1.25. The ext4 cache was warm. Memory is the planner allowance. Each profile included one warm-up per mode and three alternating pairs. The percentage is the median of the three within-pair changes in elapsed time. The requested time includes admission and any fallback.

| DNP / SNP loci per sample | MiB | DNP / SNP worker ceilings when admitted | Ordinary median | Requested median | Median paired change | Median admission |
|---|---:|---|---:|---:|---:|---:|
| 128 / 128 | 3,072 | Fallback in all three pairs | 30.879 s | 32.254 s | — | 2.033 s |
| 128 / 128 | 6,144 | 2 / 2 | 26.977 s | 21.940 s | −22.7% | 2.873 s |
| 32 / 128 | 6,144 | 1 / 3 | 23.396 s | 19.527 s | −16.5% | 2.670 s |
| 128 / 32 | 6,144 | 3 / 1 | 26.296 s | 20.428 s | −22.3% | 2.488 s |

At 3,072 MiB the SNP estimate exceeded its share. At 6,144 MiB the experimental schedule finished sooner in all nine measured pairs. In table order for the three admitted profiles, median step overlap was 15.660, 9.903 and 12.796 seconds. The corresponding medians for recorded samtools process and R task overlap were 0.896, 0.352 and 1.139 seconds. Other work, including startup and plotting, falls outside these worker intervals. Some ordinary runs lacked complete worker timestamps. The host did not expose a verified engine memory peak.

Within each input set all eight table digests matched across both modes, including warm-ups. Across 32 executions the benchmark checked 13,312 sample/locus results against the expected alleles, counts and genotypes. These small synthetic panels do not establish the optimal VM reserve or the default desktop schedule.

To vary the panel sizes, add `--panel-sites 32 128` or `--panel-sites 128 32` to the preparation command above, using a fresh input directory for each. Repeat the four-CPU integrated command with the corresponding input directory and a new output directory. Both panels default to 128 sites.

### Caller admission and input cache state

The same two synthetic BAMs and 128 loci per panel were measured on Linux AMD64 with four CPUs by affinity, ext4, R 4.4.2 and samtools 1.25. Memory was a planning allowance. Four warm-ups were followed by four pairs per profile with the order reversed on alternate pairs. Before each launch, `mincore` reported all 38,481 input pages resident for warm trials and zero for cold trials. Only the eight fixture files were evicted. The rest of the machine and the storage device could still have cached data.

At 3,072 MiB both arms requested overlap. The comparison is between `d8300db` and the engine tree at `092f476`. Both ran the ordinary schedule. The later engine ruled out overlap before probing SNP coverage. Median admission time fell from 2.064 to 0.512 seconds. The whole job finished sooner in three of four pairs.

At 6,144 MiB both arms used the later engine. The comparison is between ordinary and admitted schedules with two workers per caller when admitted. Each change below is computed within a pair from launch to engine exit. The last column gives the medians of the sampled maxima of proportional set size (PSS) across the engine process tree.

| MiB and input cache | Control median | Candidate median | Four changes in elapsed time | Median change | Control / candidate PSS (MiB) |
|---|---:|---:|---|---:|---:|
| 3,072 warm | 33.502 s | 33.252 s | −1.6%, −4.4%, −3.8%, +2.3% | −2.7% | 618 / 606 |
| 6,144 warm | 27.681 s | 23.494 s | +10.8%, −17.6%, −11.9%, −17.0% | −14.5% | 819 / 709 |
| 6,144 cold | 28.463 s | 21.942 s | −23.4%, −21.2%, −17.9%, −25.6% | −22.3% | 816 / 738 |

Across all 28 runs, eight table digests matched and 14,336 sample/locus checks passed. Median overlap of the caller steps was 17.739 s warm and 15.432 s cold. Recorded samtools and R work overlapped for medians of 0.812 s and 1.291 s. In these ordinary 6,144 MiB runs direct SNP scans lacked process intervals. PSS was sampled every 200 ms nominally and could miss short processes. Container and VM peaks require separate evidence. These measurements leave the default schedule unchanged.

Direct SNP scans now record the launched samtools PID, start and finish times, elapsed time and exit status in `work/snp-acquisition.json`. This includes scans in independent sample workers. The interval covers launch through the wait for process exit. A plan alone supplies no observed peak. Older runs without these events retain their original evidence.

### Measuring preparation before DNP and SNP overlap

The ordinary plan remains the default. Use `--integrated` with `scripts/benchmark_caller_overlap.py run` to compare it with a request for both callers to run together. Include a lower memory budget to exercise fallback. For each trial, check `caller_execution.decision` before reporting a speed change. A fallback measures the cost of the request when the engine retains the ordinary plan.

When admission probes run, `parallel/caller-admission/decision.json` records the maximum number of simultaneous estimates in `estimate_worker_limit`. Each entry in `snp_probes` includes the elapsed estimate time. Where an index was prepared, `index_started_seconds` and `index_seconds` locate that interval on the same monotonic clock. The interval includes locking and verification. Only intersecting intervals show that preparations actually overlapped. These intervals precede both the caller steps and the worker activity reported by the benchmark.

Use `--baseline-revision` and `--compare-revision` in a separate run to compare ordinary schedules across checkouts. The unmodified 0.9.100 engine at `9bdfcc6` predates the shared private index records. Its index actions appear as `not-recorded-0.9.100`. The table digests, counts, alleles and genotypes must still match. For the 1.0 combined plan, the verifier also checks one private index build per BAM and reuse by both callers, including after a fallback.

### Ordinary schedule on two small synthetic BAMs (B02)

The [individual engine measurements on GitHub](https://github.com/GregorioDalia/NewPat-Desktop/blob/128cff01bbe45477d787f6ace4db9d93b0063b3e/docs/validation/1.0-b02-ordinary-linux.json) compare `v0.9.100` (`9bdfcc6`) with `99064ed` on Linux x86-64, Python 3.12.16, R 4.5.0 and samtools 1.25. Two synthetic BAMs totaled 152,512,500 bytes. Each launch had four CPUs by affinity, a 6,144 MiB planning allowance and fresh temporary storage. The host retained its filesystem cache. After one warm-up per version, each panel configuration ran in six pairs, three in each order. Timings cover launch through engine exit, excluding the desktop and external verification.

| DNP / SNP loci | Stable (s) | Development (s) | Δ (s) | Δ (%) | Faster pairs | DNP Δ (s) | SNP Δ (s) | Private BAM indexes (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 128 / 128 | 16.521 | 16.875 | +0.339 | +2.05% | 1/6 | +0.916 | -0.574 | 0.621 |
| 128 / 32 | 13.742 | 14.163 | +0.166 | +1.18% | 2/6 | +0.736 | -0.477 | 0.627 |
| 32 / 128 | 13.949 | 14.108 | +0.200 | +1.44% | 1/6 | +0.694 | -0.508 | 0.623 |

Times are medians. Each change is the median of the six within-pair differences or percentages, with the stable version as the reference. In all 18 pairs the development engine spent longer on DNP and less time on SNP. The full job took longer in 14 pairs. Private BAM indexing contributes to DNP acquisition, but the two engines also use different acquisition strategies. This comparison does not isolate a single code change. Each configuration produced eight identical tables across versions and repetitions. The 36 timed runs passed 13,824 sample/locus checks. The simultaneous caller option remains experimental.

Percentage change in engine time by pair, in measurement order for each panel. Positive values mean the development version took longer.

| Pair | 128 / 128 | 128 / 32 | 32 / 128 |
| --- | ---: | ---: | ---: |
| 1 | +1.28% | -0.79% | -3.14% |
| 2 | +1.95% | -5.18% | +1.16% |
| 3 | -1.42% | +0.15% | +1.72% |
| 4 | +7.67% | +11.05% | +8.47% |
| 5 | +2.15% | +2.21% | +2.77% |
| 6 | +15.58% | +5.76% | +0.42% |

To reproduce the input bytes, run `scripts/benchmark_caller_overlap.py prepare` with samtools and HTSlib **1.21** (Debian 13), the default background reads and each pair of `--panel-sites` counts above. Check the SHA-256 digests in the linked measurements. Version 1.25 produced different compressed BAM sizes when used for generation.

Switch to samtools and HTSlib **1.25** for the timed runs. Compare clean checkouts using `run` with `--baseline-revision`, `--compare-revision`, `--cpus 4 --memory-mib 6144 --rounds 6`. The original experiment interleaved panel configurations between pairs. A separate command per panel reproduces the workloads with a different run order.

- `snp_union_seconds` and `step_union_seconds` measure time covered by at least one SNP step or at least one caller step, respectively. Overlapping intervals count once. Subtracting `step_union_seconds` from `wall_seconds` gives time outside the steps, including launch, coordination and finalization.
- `dnp_to_snp_gap_seconds` includes workload estimates and worker startup. It is available for a single plan when DNP finishes before or at the first SNP start.
- `dnp_index_build_seconds` measures the union of private alignment-index process intervals recorded during DNP acquisition. It excludes earlier admission work and the later R pileup index. Missing or incomplete build records give `null`. These builds are already included in DNP time. Each development run built one private index per BAM and reused both for SNP.

### Windows comparison with 0.9.100

Install the review ZIP in a separate location and keep both installations ready. Use [the version comparison](https://github.com/GregorioDalia/NewPat-Desktop/blob/dev/1.0-integration/scripts/field_kit/Confronto-versioni.txt) from the matching benchmark kit. The interactive `Confronta-Versioni-Windows.cmd` launcher runs a joint DNPcall and SNPcall plan on one BAM. The command line also supports individual callers, multiple samples and optional CPU and memory limits. The published baseline is bound to the exact v0.9.100 commit. The candidate must match its own kit.

The kit times each installed CLI process through exit, with ordinary automatic scheduling. Each version has a separate data and results directory. First access and warmup stay outside the balanced timed pairs. Each trial checks the image, source, settings, counts and genotypes. The candidate must account for its own private indexes, including SNP estimates. Read phase times as parts of the total. Resource differences and incomplete admission evidence suppress timing conclusions. A successful comparison can report a slowdown. The desktop, VM setup, extended process diagnostics and PDF export require separate checks.

For the unattended two-BAM Windows field study, extract the inner kit ZIP and open `Benchmark-Sapienza-Windows.cmd`. The suite preserves the original four timed pairs on the first sample. It adds two pairs apiece for the second sample, a joint plan, each caller alone on each sample, a wider SNP panel and a four-CPU limit on the first sample. Each scenario warms both installations separately. Only the 18 initial runs enable extended diagnostics. All 40 timed trials run with diagnostics off. Both modes must produce the same verified results. The kit checks the actual CLI settings for each launch. A separate synthetic family checks the candidate's four downstream modules against known outputs.

Compare deltas within each scenario. The summary includes the median absolute deviation and results by execution order. With only two pairs in each additional scenario, use those observations to select follow-up runs. Check how often SNP actually used DNP evidence. The wider panel and the SNP-only cases must never claim that coverage. A serial fallback may avoid the regional check entirely. If ordinary CLI telemetry is absent, CPU and memory consumption remain unknown.

Share only `NewPat-Benchmark.zip` from the session. It contains filtered technical measurements and the scenario summary. The kit updates the archive after each completed launch. Full local reports, logs, file identities and result hashes stay on the test PC. A new invocation always starts independent experiments.

### Time-limited two-BAM check

Use `Benchmark-Sapienza-60.cmd` or `--suite joint-60` for the two named GRCh37
field samples. Run the synthetic family first. Read both full BAMs with DNP
diagnostics once per installation, then time two ordinary joint DNP + SNP
pairs, stable first and candidate first. Compare all DNP results and settings
across both modes and the complete scientific signatures across all timed
trials. Each invocation has a fresh run directory and builds its own indexes.
The reduced warmup leaves first use of SNP inside each arm's first timed trial.
Consider both paired differences separately. Earlier full-suite times inform
planning only. They are never substituted for current trials.

The shared monotonic compute budget is 3,510 seconds, reserving 90 seconds of
the hour for stopping a running job and writing the result. Setup, filesystem
operations and cleanup can delay return. Expiry preserves the filtered ZIP
without a paired verdict. A timeout is a censored session. Include it when
reporting the number of attempted sessions. Inspect `regional_evidence`
separately from correctness and speed. A safe fallback can produce matching
outputs without exercising the change. Use `--suite full` for the broader
matrix of single-sample, panel, caller and CPU-limit regressions.

### Reviewing acquisition changes

The previous chromosome path selected reads into a new BAM and indexed it for each caller. This made a small panel appear cheap when few reads overlapped it. On a targeted sequencing dataset, even a short panel can include most reads. Recompressing those reads twice can cost more than the downstream calculation saves.

For a managed BAM with chromosome workers, DNPcall and SNPcall now query the original file with the same experiment-owned alignment index. Building this index checks the full input, including records outside the panel. A successful regional query against a stale adjacent index can silently omit an entire chromosome. A sequential scan needs no index for seeking, but skipping the full-file validation would change the comparison. The index is removed at the end of the experiment. See [resource policy](RESOURCES.md#run-budget-and-workers) for single-worker, multi-sample and CRAM behavior.

Use the following checks before accepting a change to this path.

1. State which operation the change removes, which checks must remain, and when the engine must revert to one ordered scan. Verify identical pileups, counts and genotypes against an independent scan. Include stale and broken sidecars, overlapping templates, zero coverage, depth limits and cancellation.
2. Vary both the input size and the fraction of reads that overlap the panel. Include sparse and dense panels on identical input bytes. A small synthetic fixture checks correctness. Qualify runtime on representative multi-gigabyte inputs on the target operating system.
3. Start every run with a fresh workspace and index directory. Alternate the order of the installed versions and compare paired wall times under equal grants. Record CPU, memory, temporary bytes and the number of full input passes. Explain any regression by measuring the cost of the specific check that warrants it.
4. Inspect the work actually performed. A regional BAM run must report `private-alignment-index`, zero `staged_bytes` and no `scan-targets` process. The version comparison rejects an indexed projection on this path even if the output matches or a timing happens to improve.

The kit includes `index_access`, `staged_bytes` and process counts and elapsed seconds for `target_selection`, `overlap_check` and `mpileup` in each step of `report.json`. Durations cover the union of recorded process intervals within each stage. Simultaneous chromosome workers count once. Missing timings remain null. These intervals are already part of the end-to-end time. Staged bytes describe successfully prepared selections, excluding the private original index, output fragments and any partial writes discarded after failure.

### Checking paired reads on the direct BAM path (PERF-18)

Compare the same input and filters with a nested SNP panel and with a panel extending beyond the DNP windows. In the first case, a complete zero count for DNP can establish safety for SNP. A positive DNP count cannot establish whether the offending read falls in the smaller panel. The engine must check SNP independently in that case. Change the mapping-quality threshold or flag policy to exercise the independent path even for identical windows. Repeat in a fresh experiment and verify a new index and check.

When `overlap_covered_by_dnp` is true in the SNP step, the version comparison requires a matching DNP record for the same private index. Either all panel checks must be present, successful and zero, or a completed negative whole-file check must have produced the matching panel proof. Expect zero SNP `overlap_check_processes` in this case. For a partitioned check, compare elapsed time across the union of the worker intervals. Do not sum their individual durations or subtract the saved check again from total run time.

The samtools 1.25 index command uses `sam_index_build3`, which provides no per-record callback. The `view --write-index` option indexes a newly written alignment. PERF-20 uses the underlying public HTSlib APIs for the eligible single-BAM case. Other cases retain the standard index command.

### Independent sample pileups in a shared pool (PERF-19)

A bounded selection that hits its file-size limit discards the partial output and triggers an ordered scan of the original alignments. Eligible multi-BAM DNP jobs now read whole target chromosomes or compact bounding intervals through each original file’s private index. They skip selection, retain one independent pileup per sample and preserve the original depth and paired-read checks. See [resource policy](RESOURCES.md#run-budget-and-workers) for fallback conditions. The kit checks output positions and the final successful attempt for each sample and chromosome, including supervised retries.

A Linux acquisition test compared `df6dce7` with this change on the same two synthetic BAMs. The inputs had 960,000 and 736,000 unpaired 100-base reads over eight 2.4 Mb contigs. Both versions used samtools 1.25, an eight-slot ceiling and a fresh private index per file per invocation. The old plan admitted two sample workers, the new plan eight regional workers. Each case had four pairs in alternating order after a pilot. Wall time includes index creation, acquisition and assembly. CPU time covers child processes. Each of the 24 sample output comparisons matched byte for byte.

| BED layout | Previous median (s) | Regional median (s) | Median within-pair delta (s) | Child CPU medians (s), previous / regional |
| --- | ---: | ---: | ---: | ---: |
| 400 windows in dense intervals | 12.16 | 5.60 | −7.25 | 21.57 / 25.38 |
| 16 windows in the same intervals | 1.74 | 1.65 | −0.25 | 3.36 / 3.81 |
| 88 widely separated windows | 0.94 | 1.64 | +0.70 | 2.35 / 5.27 |

In the dense case, both previous selections hit the size guard in every pair. A separate regression with two 563,574,335-byte BAMs exercised the 64 MiB limit. Both previous selections exited with −25. The regional run recorded zero selection processes and returned identical pileups. In the dispersed case, small selections succeeded and the new workers traversed more off-panel data. The median delta uses individual pair differences. The measurements cover one acquisition stage on a shared Linux host. The full Windows comparison with 0.9.100 remains a separate experiment.

The Windows archive reports `selection_failures`, `selection_sigxfsz` (Linux return code −25), and the smallest and largest file limits in bytes when observed. It excludes free-text error details. `index_build_seconds` is the union of recorded private index process intervals. `alignment_index_seconds` also covers coordination and lookup. `index_seconds` for DNP covers R indexing or decoding the row map after acquisition. These durations can overlap.

For each trial, `caller_active_seconds` is the union of DNP and SNP step intervals. `outside_callers_seconds` measures the remainder of CLI wall time. Within a DNP step, `outside_dnp_acquisition_seconds` includes R processing and all other work outside acquisition. The extended diagnostic runs can also expose preparation and output validation times. SNP preparation includes its pileup. Missing or inconsistent bounds leave derived intervals unknown. `analysis.diagnostics` summarizes resources separately by version. First access and warmup occur in a fixed order and cannot establish a speed comparison.

### Screening pairs while building the private BAI (PERF-20)

On one managed BAM, the engine can check each decoded record while HTSlib
builds the required full-file index. The screen uses the default pair flags,
exclusions and mapping-quality policy. If no eligible record anywhere in the
BAM can trigger the panel check, running the same predicate on a subset
would also give zero. A possible hit anywhere, even outside the panel,
requires the existing exact check. A positive or unavailable panel check
keeps the original ordered acquisition. Depth limits and chromosome planning
are unchanged. See [resource controls](RESOURCES.md) for eligibility.

The helper uses the same pinned HTSlib as samtools. It reads through the last
record, passes coordinates and BGZF offsets to HTSlib, and checks finalization,
serialization and close before producing a report. A failed build never
publishes a usable index. A missing BGZF EOF marker retains the separate
panel check, even when HTSlib can still index every remaining record.
Native tests compare BAI bytes, regional queries and
whole-file pileups with independent samtools invocations. They also exercise
incomplete blocks, corrupt checksums, unsorted tails, stale adjacent indexes
and on-panel and off-panel supplementary reads.
The flag test covers all 4,096 SAM flag combinations with an ordinary
template, a missing name and a missing mate reference. Each record selected
by the samtools predicate must independently request a panel check.

A local Linux acquisition experiment compared `fc4fdea` with PERF-20 using
samtools 1.25, eight slots and four decoder threads. Each case used one pilot
pair and four measured pairs alternating the order. The clock covered
acquisition planning, fresh private index creation, checks and pileup.
Reference preparation, R analysis and the desktop were outside the timer.
The eight-contig fixtures used a dense paired BAM (94,467,279 bytes, 400 BED
windows), a sparse BAM (145,256,027 bytes, 16 windows) and a large BAM
(563,574,335 bytes, 16 windows). All 30 pairs including pilots produced
identical BAI and pileup bytes. The screen replaced four checking processes
in every candidate acquisition.

| Fixture | Caller | Previous median (s) | PERF-20 median (s) | Median within-pair delta (s) |
| --- | --- | ---: | ---: | ---: |
| Dense | DNP | 3.469 | 2.937 | −0.481 |
| Dense | SNP | 3.539 | 3.022 | −0.417 |
| Sparse | DNP | 0.396 | 0.328 | −0.050 |
| Sparse | SNP | 0.492 | 0.358 | −0.140 |
| Large | DNP | 0.541 | 0.567 | −0.026 |
| Large | SNP | 0.554 | 0.467 | −0.020 |

Median paired differences and differences between medians can have opposite
signs. In the large DNP case two pairs favored each version. These short
measurements provide no reliable estimate of a Windows speedup.

Run `Benchmark-Sapienza-PERF20.cmd` or `--suite single-60` to compare the
installed candidate with 0.9.100 on the complete primary field BAM. After
the synthetic check, DNP and SNP each receive one diagnostic run per arm
and two timed pairs in opposite orders. Both scenarios share 3,510 seconds.
The final checks and shutdown may take additional time. Interpret only
complete scenarios with matching inputs, results, settings and budgets.

Inspect `screen_evidence` even after PASS. The `index_screen` field reports
the whole-file result. Only `overlap_checked_at_index` confirms it supplied
the decision. `index_scan_seconds` and `index_cpu_seconds` measure elapsed
time and process CPU during the private build. `reference_check_seconds`
and `reference_cpu_seconds` measure elapsed time and thread CPU around FASTA
layout verification. A fresh standalone trial requires
`reference_check_reused` to be false. Several decoder threads can contribute
CPU seconds concurrently. These timers are nested in the run and must not
be added to its total. Wall and CPU alone cannot identify disk, scheduling
or page-cache effects.

### Reading the mounted BAM and FASTA (PERF-21)

The installed Windows comparison on build 126 used the same BAM in four
timed candidate runs. The private BAI took 27.56–64.07 s while process CPU
varied from 12.52 to 13.77 s. The median full-command penalties were
70.44 s for DNP and 29.19 s for SNP against 0.9.100. These observations
justify testing I/O sensitivity. They do not identify a specific storage
layer as the cause.

The client checks the selected FASTA and indexes before committing a plan.
The engine must also check the bytes it actually sees after mounting. A
matching path, timestamp or size cannot certify those bytes. Both checks
remain in place. The engine can read ahead on managed WSL runs with spare
capacity. It hashes and validates the data in order on one thread. Short
reads are completed, early EOF and changed size fail validation, and no
successful marker is published on error. Compressed references still use
the serial BGZF/GZI path.

The checked indexer asks HTSlib to aggregate reads across BGZF blocks
into a 1 MiB buffer. It preserves the same decoder grant, full record
scan, conservative pair screen and virtual offsets. A sidecar supplied
by the user can be structurally valid but refer to different records.
Regional access therefore still requires a fresh private index of the
original alignment. There is no new intermediate alignment, derived index
or cross-experiment state.

#### Interpreting the Windows kit

Run `Benchmark-Sapienza-PERF21.cmd` for `--suite single-60 --compare-screen
--probe-io`. The two options are independently available on this suite.
The same 3,510 s compute deadline covers all launches and the optional I/O
diagnostic. Final integrity checks and cleanup may extend elapsed time.

After the synthetic check, each caller has two diagnostic launches and two
timed groups. Group one runs the stable CLI, ordinary candidate and panel
control. Group two reverses this order. The control is the same candidate
CLI with `NEWPAT_BENCHMARK_PANEL_CHECK=1`. It builds its own private index
and performs the usual panel check even after a clear whole-file screen.
This switch can only request additional verification. Every launch goes
through the same input, output, settings, grant and isolation checks.

* The release comparison uses the ordinary candidate and stable version.
  Diagnostic and control timings never enter this comparison.
* `panel_comparison` compares the two candidate paths within each group.
  The delta is ordinary minus control, over the complete command. A negative
  value favours integrated verification. Both pairs must actually use their
  intended paths with matching index thread and FASTA reader counts. A
  fallback can be correct while leaving this question unresolved.
* This comparison estimates the cost of the separate panel check with
  the new indexer held constant. It cannot reconstruct an earlier build's
  timing or isolate the effect of the buffer alone.

`host_reference_check_seconds` covers the CLI layout check on the host.
`reference_check_seconds` covers the engine check. Within that check,
`reference_read_seconds` counts the time the verifier spends obtaining
blocks, including waits and copies. The verifier and background readers
have separate CPU counters. `reference_readers` is the configured read
concurrency. `reference_bytes_read` counts bytes passed to the hash.

`index_main_cpu_seconds` includes record handling and index construction.
`index_worker_cpu_seconds` is total process CPU minus main thread CPU,
including HTSlib reading, decoding and coordination. It is not a pure
decompression timer. When Linux exposes process I/O counters, `index_read_calls`
and `index_read_bytes` report syscr and rchar for the helper, including
startup and metadata. They do not measure physical disk operations.
Do not add these nested times or subtract CPU time from elapsed time.

After both comparisons, a read-only diagnostic uses at most 90 s of the
remaining budget. Windows, the managed WSL distribution and its exact
local image each run the same isolated standard-library reader on the
first 32 MiB of each input. Read sizes follow 16 KiB, 1 MiB, 1 MiB, 16 KiB.
The timers exclude startup and hashing. All prefix digests must match for
each file across all passes. No paths, sequence data or input digests are
exported. A mismatch invalidates the comparison. A skipped or timed-out
probe supplies no timing estimates. Route order is fixed and OS caches
are uncontrolled. Interpret the results as sensitivity to read granularity
on these paths, without extrapolating prefix throughput to a complete run.

### PERF-22 — DNP row indexing and a separate preparation experiment

When a separate scan is needed for a single-sample DNP pileup of at least
1 MiB, the scientific image scans canonical seven-column text in 4 MiB
windows. The R extension records byte lengths, coordinates, reference
bases and the presence of repeated names within each row. Comparisons use the entire name. The extension
keeps no file handles or data between calls. R still validates positions
and panel bases, plans intact windows and reads the selected rows for
the original scientific calculations. This in-memory row map is distinct
from the private alignment index built for regional access.

A partial line is read again at the start of the next window. Unsupported
text, an oversized row or a missing final LF causes a full restart with
the original R reader. A short read or changed file size stops processing.
Smaller files and installations without the extension retain the R reader.
No additional BAM, on-disk index or cross-experiment cache is involved.

A local Linux check with R 4.5.0 and samtools 1.25 used the synthetic timing
BAM with the 128 DNP sites. The second fixture repeated every alignment
four times with unique read names padded to 45 bytes. The two readers
produced identical row maps, including duplicate counts. The table shows
medians over four order-alternating pairs after warm-up, in seconds.

| Synthetic pileup | Original reader | Block reader |
| --- | ---: | ---: |
| 12,157,168 bytes | 0.288 | 0.056 |
| 98,317,168 bytes | 3.253 | 0.433 |

The first comparison timed the scanner directly after loading the library.
A second four-pair check on the final reader included loading the extension
and selecting the supported format. The medians were 0.540 s versus 0.071 s
for the smaller fixture and 4.415 s versus 0.367 s for the larger fixture.
Compare the two readers within each series. Other jobs shared the Linux
host and the OS cache was uncontrolled.

These measurements cover row indexing alone. End-to-end performance on
Windows requires the installed kit.
The distributed fixture also produced byte-identical pileups and DNP
tables with both readers, with the expected counts at each of 128 sites.

#### Windows comparison

Use `Benchmark-Sapienza-PERF22.cmd` or `--suite perf22-60`. After the
synthetic check, each scenario starts with two diagnostic launches. Four
DNP pairs and two SNP pairs alternate the order of the installed versions.
All 16 runs are independent. Compare the paired wall times and check
`index_seconds` and `index_block_scans`. A valid fallback contributes to
the release comparison but supplies no evidence for the block reader.

The kit spends at most 240 s of the remaining 3,510 s compute budget
on the separate `preparation_probe`. It runs only with a matching four
decoder threads, two reference readers and sufficient resource grants.
Both serial and concurrent trials fully validate the FASTA and build a
fresh checked BAI of the original BAM. The BAI goes through a pipe into
a digest and is never saved or supplied to an analysis. The four passes
run in serial, concurrent, concurrent, serial order in one isolated image.
Each delta is concurrent minus serial within its pair. The timings include
hashing and exclude container startup. They quantify preparation only.
They do not change the execution order of a regular experiment.

The kit compares BAI bytes by digest, the pair-screen verdict and the
validated FASTA digest locally. A mismatch invalidates the comparison.
An unavailable or timed-out probe reports no estimates. Only status and
complete timing pairs leave the probe. Final checks and ZIP creation may
extend elapsed time beyond the compute budget.

### PERF-23 R — Two independent Windows comparisons

Install the matching Windows candidate. The kit verifies the installer
commit, the official 0.9.100 baseline at `9bdfcc6` and both engine identities.
Each session uses the whole primary BAM, the supplied GRCh37 reference and
FAI, and distinct catalogue-checked 0.5 autosomal panels. The second sample
is outside this protocol. Start either session explicitly. Each gets its
own 120-minute limit and separate output directory.

| Session | Entry point | Timed filters (0.9.100 / 1.0) | Interpretation |
| --- | --- | --- | --- |
| Matched filters | `Benchmark-Sapienza-PERF23.cmd` or `--suite perf23-120` | 3844 / 3844 | Equivalent results at fixed resources |
| User defaults | `Benchmark-Sapienza-PERF23-Default.cmd` or `--suite perf23-defaults-120` | 1796 / 3844 | Elapsed user time including the change in scientific filters |

The matched session explicitly sets the mask for every active caller on
both versions. The defaults session passes no scientific overrides to timed launches.
Both check all ten effective settings against the protocol. Overlap counting
stays off and minimum base quality stays at 13. Only the supplementary
alignment bit (2048) changes. Older profiles retain their strict equality
checks and cannot establish parity between the different defaults.

| Scenario | First arm | Second arm | Preliminary runs | Timed pairs |
| --- | --- | --- | ---: | ---: |
| DNP | 0.9.100 | 1.0 | 2 | 4 |
| SNP | 0.9.100 | 1.0 | 2 | 2, optionally 4 |
| DNP + SNP (matched session only) | ordinary 1.0 | overlap requested on the same 1.0 | 2 | 2 |

Run the downstream synthetic family once per session. The matched session
has 22 launches. In the defaults session each single-caller warmup is
followed by two diagnostic `filter-control` runs, 0.9.100 at 3844 and 1.0
at 1796. This gives 20 launches excluding the optional pairs. No control
or preliminary duration enters the paired statistics. Each scenario
starts in first-arm, second-arm order and reverses arm order on
each subsequent timed pair. The two optional SNP pairs extend the original
series without repeating warmup. Each invocation gets its own data and run
directories. A new private index of the original BAM is mandatory on 1.0.
In the concurrent experiment the preflight can create it. Its creation,
path, size and subsequent use are checked within that invocation.

Extended diagnostics run only during the single-caller preliminaries and
the two filter controls per caller.
The combined scenario uses lightweight scheduling records in both arms.
Its two sets of tables, genotype summaries and settings must also match
the corresponding single-caller runs. Admission alone cannot establish
overlap. A timed fallback or missing positive intersection of worker
intervals leaves the comparison incomplete. A positive duration with
incomplete records is a lower bound. Read `worker_records_complete`
alongside `worker_overlap_seconds`. A delta is second arm minus first arm
within the same pair. This protocol cannot establish combined speedup
over 0.9.100. The normal application still schedules the callers in order.

#### Scientific eligibility

Compare each caller across builds at each shared mask. Within one build
and mask all repetitions, including combined runs, must reproduce the
same table, genotype and identity report digests. Cross-build checks bind
each genotype to the count table and match coordinates, alleles and every
scientific field by marker. [CON-16](INPUT_VALIDATION.md#read-identity-in-dnpcall-and-snpcall)
decisions in the candidate must agree with the native sample, the exact
window, the hashed report, the portable count table and the warning totals.
A verified zero event count is required even when the optional TSV is absent.
A raw DNP duplicate count alone cannot identify affected markers.

| Evidence | Permitted difference and reason |
| --- | --- |
| Mask 1796 versus 3844 | The two stable runs isolate the supplementary alignment filter. The candidate must also agree with the stable build at each mask subject only to the rules below. |
| Incomplete group | The annotation may change. The group cannot span the window, so the retained result must still agree. |
| Repeated name spanning a window or missing name | Only the flagged marker may become unavailable. Require the exact native empty row and an unassigned genotype in both outputs. A missing genotype alone proves nothing. |
| DNP zero-depth placeholders | The older reader could report one discarded indel at ratio one. Allow its removal only for an otherwise empty marker when all four positions have zero depth and three literal placeholders in the same-mask candidate diagnostic. |

A changed result under matched filters makes that speed comparison
inconclusive. For defaults, count filter changes, identity exclusions and
zero-depth corrections separately. These sets can overlap. `changed_markers`
counts distinct final row differences. `legacy_identity_changes` and
`legacy_zero_depth_changes` refer to the 1796 control. Only the user-time
difference is reported for defaults. Any unexplained difference invalidates
the entire session, including earlier pairs.

#### Synthetic check of the filter change

The source engines at `9bdfcc6` and `7cedbd7` were exercised locally under
Linux with R 4.5.0 and samtools 1.25. For each caller the same synthetic
BAM contained three target windows, each with nine primary reference
reads. The first window also had a supplementary alternative read,
the second a supplementary reference read and the third no supplementary
read. All records had distinct names. Both engines ran at each mask.

| Window | 1796, both engines | 3844, both engines |
| --- | --- | --- |
| Supplementary alternative | 9 REF, 1 ALT, GT 0/1 | 9 REF, 0 ALT, GT 0/0 |
| Supplementary reference | 10 REF, 0 ALT, GT 0/0 | 9 REF, 0 ALT, GT 0/0 |
| Primary only | 9 REF, 0 ALT, GT 0/0 | 9 REF, 0 ALT, GT 0/0 |

All matched-filter rows agreed for DNP and SNP. The second row shows why
checking genotypes alone would miss a filter effect. These eight native
runs test attribution. Windows installation, field timings and the session
deadline still require the installed kit. In the source checkout,
`scripts/field_benchmark/test_sapienza_120.py` also exercises identity
decisions, a missing flanking position, conflicting controls, interrupted
runs and changed files using disposable clients.

#### Clock, failure and provenance

The Windows launcher passes the start of its monotonic timer to the kit.
At 6,900 seconds no new trial is permitted. The active trial uses the same
deadline and the scoped stop command. The rest of the 7,200 seconds covers
cancellation, final input checks and publication. A separate supervisor
bounds a stuck worker, retaining the last CRC-checked ZIP. The time limit
excludes download and installation. Verify the limit on the target PC,
including WSL startup and cancellation latency.

Admission uses the per-launch historical estimates of 151.4, 207.0 and
390.56 seconds from field sessions #127 and #124. The kit reserves 5%
for overhead and raises its estimate when measured two-arm durations
warrant it. It checks again after warmup. Admission never depends on which
arm was faster. In the matched session, a 240-second independent preparation
probe has priority over the optional SNP block. Once admitted, the extension needs all four
runs. There is no automatic continuation in another session.

Each checkpoint contains only allowlisted measurements and aggregate
status. The local trial report binds the build, arm, effective settings
and table digests. The ZIP omits result digests, sample identifiers,
paths, read names and raw output. No comparison is published before
matching full input hashes, sidecar inventory, image identities, fixed
grants and isolated execution. An incomplete timed block cannot supply
a delta. A failed integrity check invalidates the session. A provisional
`IN_CORSO` ZIP is diagnostic evidence only. Before a launch the kit checks
for 4 MiB of headroom for checkpoint files. Processing needs additional
free space. Each replacement ZIP must pass CRC, member inventory and
byte-for-byte payload checks. A failed replacement leaves the previous
verified archive in place. The final check also rehashes the local tables,
genotypes, decisions, diagnostic zero-depth coordinates and applied settings.

#### Measurement boundaries

Both callers keep the existing acquisition contract. The engine owns
validation, private scratch space and scoped cancellation. It records
successful fragment assembly in acquisition metadata. Only fully assembled
fragments contribute to `assembly_bytes` and `assembly_seconds`, which
are part of acquisition. A serial path may never assemble fragments.
DNP records indexed bytes and time, block count, logical reread bytes,
block read and compute time, and compatibility reasons. Worker times can
overlap. Do not sum them to estimate application wall time. Process read
counters, logical pileup bytes and sampled block-device I/O are separate
measures. None identifies unique compressed BGZF blocks read repeatedly.

SNP writes `work/snp-profile.json` only during extended diagnostics. It
aggregates read and setup, parsing, grouping, counts, likelihoods, output
formatting, writes and plots across blocks. Each phase reports elapsed
seconds including worker waits, number of intervals and largest sampled
parent RSS at phase boundaries in MiB when available. This is separate
from the engine cgroup peak. A missing phase stays unknown. The diagnostic
file is outside scientific outputs and never becomes input to another run.

### PERF-24 — DNP row maps during fragment assembly

For each sample, the engine knows the total length of its completed
chromosome fragments before concatenation. From 32 MiB (one default raw
block) it also parses the bytes as it writes them. The 4 MiB parser is
shared with PERF-22. It keeps an incomplete line across input chunks.
Each nonempty fragment must end in LF. The output must match the expected
size. A short write, an incomplete transfer or a changed file stops the run.

R receives only the chromosome, position, reference base, byte length and
a flag for repeated read names at that position. The sum of preceding
lengths gives each starting byte offset. The row IDs of flagged positions
are kept separately for each sample. Existing block reads and per-window
identity decisions still use the original pileup. The writer transfers
the map through a pipe after publishing the complete pileup. R verifies
the file identity, size and timestamps before using the map and around
each block read. No map file or cross-run cache is created.

The combined payload of encoded rows stays below 8 MiB per invocation.
This limit excludes R objects, raw buffers and parser workspace. If a
sample would exhaust that budget, has a row exceeding 4 MiB or uses an
unsupported format such as CRLF, discard its whole map and restart its
ordinary reader at byte zero. A direct scan, an empty file or a smaller
assembly also retains the ordinary reader. An optional standalone test
can set `NEWPAT_DNP_STREAM_INDEX=0` for PERF-22 or `1` to remove the
assembly size threshold. Neither mode changes samtools options or the
worker budget.

Use `index_stream_scans` and `index_block_scans` in `work/dnp-blocks.json`
to distinguish an accepted map from an independent native scan. With
one sample, two zeros indicate the R line reader. For an accepted map,
`index_bytes` is the covered pileup size. Construction is part of
`assembly_seconds` and acquisition. Only decoding and verification
contribute to `index_seconds`. Compare acquisition plus indexing and
the elapsed engine command. Counting assembly again would double-count
work.

#### Native Linux comparison

The first comparison timed the Python helper launch, ordered assembly
of four completed fragments, transfer and creation of a usable R map.
Each pair used the same bytes. Four timed pairs alternated order after
a warm-up pair. The larger fixture repeated each fragment eight times
to exercise the reader only. All corresponding maps agreed, including
offsets and ambiguous row IDs.

| Pileup bytes | PERF-22 median | During assembly median | Faster during assembly |
| ---: | ---: | ---: | ---: |
| 12,157,168 | 0.326 s | 0.340 s | 2/4 |
| 97,257,344 | 1.441 s | 0.903 s | 4/4 |

The 32 MiB cutoff is a conservative engineering choice between the two
sizes tested. The comparison does not locate an exact crossover. An
exploratory serial prototype also routed samtools output through Python.
In three complete pairs on the smaller input, median acquisition plus
indexing went from 1.077 s to 1.205 s. Serial acquisition keeps the
direct file write.

A separate end-to-end check used Python 3.12.16, R 4.5.0 and samtools
1.25 on Linux. Prefixing every name in the distributed timing BAM with
168 copies of `x` left all 128,000 alignment identities distinct and
produced a 98,173,168-byte pileup with 512 rows. The panel and reference
were unchanged. Both arms used the same scientific code, BAQ enabled,
two acquisition workers, one R worker and a 4,096 MiB planning limit.
Only the assembly-time map was toggled. An earlier validation pair retained
identical pileups. Timed runs omitted that diagnostic copy. The individual
table, summary and settings were byte-identical across all measured runs.
Each of 128 sites had 600 reference, 400 alternative and zero other observations,
with genotype `0/1`.

The table includes all three complete pairs from the fixed source copy.
Earlier development trials are excluded. Each numeric cell lists the PERF-22
value first, then the assembly-time map value. Engine time includes
startup, acquisition, indexing, computation, output and validation.
Peak memory is the maximum sampled sum of proportional set sizes (PSS)
for the engine and its live descendants, using Linux `smaps_rollup` and
a 20 ms wait between polls. Sampling can miss transient peaks.

| First arm | Acquisition + indexing (s) | Engine (s) | Peak PSS (MiB) |
| --- | ---: | ---: | ---: |
| Assembly | 4.69 / 6.73 | 48.10 / 50.77 | 353.63 / 314.13 |
| PERF-22 | 4.70 / 4.74 | 59.78 / 40.94 | 355.75 / 318.03 |
| Assembly | 5.03 / 4.91 | 36.86 / 33.39 | 358.45 / 318.97 |

The observed memory peak fell by 37.7–39.5 MiB in all three pairs.
The median paired change was +0.041 s for acquisition and indexing
together, and −3.474 s for the engine command. Individual engine changes
ranged from −18.846 s to +2.671 s. The host was shared and other test
workloads varied. The timings do not establish a consistent
end-to-end speedup or predict performance on the installed Windows and
Apple Silicon builds.

### PERF-25 — Integrated BAM scan experiment

Keep the ordinary acquisition for 1.0. The prototype in
`scripts/perf25` is confined to the source repository. It has no desktop,
engine or installer switch. The experiment asks whether combining index
construction with pileup production saves time once the DNP row map and
the existing regional read optimizations are included.

The standalone build indexes each original BGZF offset before mpileup
filters or changes the record. It requires coordinate order and a clean
end of input. The combined experiment gives SNP its own BED and options
via a second mpileup process. A bounded pipe carries the original records
in order, serialized as BAM at compression level zero. This removes a
scan of the original compressed input but adds serialization, decoding
and waiting between processes. It creates no intermediate BAM on disk.

#### Comparison and scope

The native Linux comparison used code `9f3128e` with the application at
`8643cce`, Python 3.12.16, R 4.5.0 and samtools/HTSlib 1.25. Inputs were
on ext4 and trial output on tmpfs. The shared host had nine logical CPUs
available by affinity. The ordinary arm used a fixed grant of up to four
workers after admission, with a 2,304 MiB pool. Each integrated consumer
had a 576 MiB address-space limit. Caches were left intact.

The synthetic timing BAM had 128,000 original records with name padding,
one extra mapped record beyond the final target and one unplaced record.
Both panels had 128 loci on four contigs. A second comparison used the
same 19,344,831-byte BAM and just the first three loci per panel on one
contig. Each arm built a fresh private BAI. The ordinary combined
arm reused that index within the run. The full panels qualified for
regional reads and for transferring the DNP overlap check to SNP. The
three-locus case used bounded target selection for each caller.

An instrumented build summed the bytes returned by reads of the original BAM inode.
The union of compressed byte intervals covered the entire file in each
trial. Reread bytes are the total less that union, including header checks,
read-ahead and seeks. Physical storage traffic, temporary files and pipe
traffic are outside these counters.

| Panel and caller | Ordinary bytes | Integrated bytes | Ordinary reread bytes | Integrated reread bytes |
| --- | ---: | ---: | ---: | ---: |
| Full DNP | 38,815,371 | 19,357,055 | 19,470,540 | 12,224 |
| Full SNP | 38,815,371 | 19,357,055 | 19,470,540 | 12,224 |
| Full combined | 58,273,687 | 19,357,055 | 38,928,856 | 12,224 |
| Three loci combined | 20,325,619 | 19,357,055 | 980,788 | 12,224 |

The uninstrumented comparison alternated order over four pairs per case.
Paired values give the ordinary median followed by the integrated median.
Acquisition includes the private index and pileups after common checks.
The map interval runs from R launching the helper until the DNP map is
ready, including SNP acquisition in a combined trial. Command time covers
the complete probe including startup and shutdown. CPU includes the
child tree. Peak memory is the maximum sampled sum of process PSS with
a 20 ms wait between polls. Sampling can miss short peaks.

| Panel and caller | Acquisition (s) | Through map (s) | Command (s) | CPU (s) | Peak PSS (MiB) | Faster integrated commands |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full DNP | 2.04 / 2.86 | 2.80 / 4.20 | 3.54 / 4.61 | 7.03 / 4.87 | 96.99 / 115.66 | 0/4 |
| Full SNP | 1.82 / 3.19 | — | 2.38 / 3.71 | 6.17 / 4.16 | 29.34 / 26.49 | 0/4 |
| Full combined | 4.73 / 5.20 | 5.59 / 6.64 | 6.04 / 7.10 | 15.82 / 10.73 | 101.18 / 115.65 | 0/4 |
| Three loci combined | 0.34 / 0.56 | 1.26 / 1.17 | 1.65 / 1.59 | 1.75 / 1.87 | 88.46 / 93.20 | 2/4 |

The full DNP pileup contained 110,461,168 bytes. The ordinary arm built
the map during chromosome assembly. The integrated arm reread that
pileup with the block reader. The smaller panel used the block reader
in both arms. PERF-24 and PERF-25 savings therefore cannot be added.

For the full combined panel, the integrated arm reduced logical BAM
reads by 66.8% and used less CPU in all four pairs. Each command took
0.665–1.453 s longer and added 14.39–14.58 MiB at the sampled peak. The
ordinary command also finished first in all eight single-caller pairs.

On the three-locus panel, ordinary selection had already removed most
rereads. Integration saved 4.8% of source bytes and won two pairs out
of four. The median paired change was −0.036 s, with changes from
−0.599 to +0.362 s. That small gain was not repeatable.
Installed Windows and Apple Silicon performance, full scientific runtime
and comparisons against 0.9.100 remain outside this experiment.

#### Correctness checks

Every measured arm matched a separate stock BAI and independent
whole-file pileup per caller, including DNP map totals where applicable.
Regional queries retrieved both tail records. Additional tests covered
reversed and distinct panels, filtered records, an empty BAM, stale
adjacent indexes, invalid order, missing EOF, truncation, corrupt CRC,
memory limit failure, a changed input, a failing consumer and cancellation
with a blocked pipe. A failed trial left no result group.

A separate native run omitted name padding. The ordinary serial engine
and replay of the combined pileups produced byte-identical pileups,
count tables and genotype summaries for each caller. Both tables matched
the archived timing digests. All 128 loci per caller had 600 reference,
400 alternative and zero other observations with genotype `0/1`.
The scientific comparison was outside the timed trials.

The repository contains reproduction instructions in
`scripts/perf25/README.md` and the input hashes, counters, all four pairs
per case and native output hashes in `docs/validation/1.0-perf25-linux.json`.
Only the fixed source version above is included. Development runs used
to check memory sampling, target selection and overlap proof reuse are excluded.

### PERF-26 — SNP timing, reference preparation and BAM fingerprints

Keep the existing execution order and input verification policy for 1.0.
These isolated experiments used `cabdc47` on top of `fcf2c87`. They do
not change the application, the scientific image or the installers.

The shared Linux host ran Python 3.12.16, R 4.5.0 and samtools/HTSlib 1.25
on ext4. Each case used a warm-up pair and four measured pairs, alternating
which arm started first. Each invocation had fresh private storage. No
cache flush was attempted. Times cover individual commands and exclude
the external comparison against independent results. They do not measure
a complete desktop workflow, a Windows filesystem mount or Apple Silicon.

Paired cells show the ordinary median followed by the variant median.
The delta is the median of within-pair changes in command time. A negative
value means less time in the variant. CPU covers the reaped process tree.

| Factor | Command (s) | Paired delta (s) | Variant faster | CPU (s) | Peak PSS (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| SNP instrumentation | 22.112 / 18.960 | -4.452 | 4/4 | 21.834 / 18.526 | 232.98 / 233.42 |
| FASTA and BAI | 1.926 / 1.500 | -0.452 | 3/4 | 1.925 / 1.634 | 30.95 / 30.97 |
| SHA-256, 19.3 MB | 0.441 / 0.693 | +0.174 | 1/4 | 0.593 / 0.699 | 15.55 / 15.60 |
| SHA-256, 154.6 MB | 2.922 / 2.992 | +0.331 | 2/4 | 3.590 / 3.881 | 15.55 / 15.68 |

| Factor | Logical reads (MB) | Logical writes (bytes) | Peak allocated workspace (KiB) |
| --- | ---: | ---: | ---: |
| SNP instrumentation | 30.012 / 30.056 | 95166.5 / 95794.0 | 116 / 120 |
| FASTA and BAI | 132.404 / 132.404 | 1881.0 / 1897.0 | 18 / 18 |
| SHA-256, 19.3 MB | 40.340 / 20.995 | 988.5 / 940.0 | 8 / 6 |
| SHA-256, 154.6 MB | 310.864 / 156.257 | 997.0 / 948.5 | 8 / 4 |

Logical I/O includes imports, pipes, checks and result writing. Kernel
storage read counters had a median of zero in every arm. Logical reads
cannot be interpreted as physical disk traffic. The observer waited 10 ms
between samples of process-tree PSS and file space. Short peaks and files
removed between polls can be missed. Each BAI measured exactly 336 bytes
before removal. The private space figures exclude fixed inputs and binaries.

#### SNPcall in R

The only switch was the existing phase recorder. Both arms ran the same
serial scientific script on the unpadded PERF-25 pileup. The input covered
128 loci and 384,000 observations in three blocks. The two tables matched the archived count and
genotype digests, including 600 reference, 400 alternative and zero other
observations with genotype `0/1` at each locus. All pages of five plot
documents matched after rendering at 72 dpi outside the timer.

| Profiled R phase | Median (s) | Range (s) |
| --- | ---: | ---: |
| Read inputs and plan windows | 1.343 | 0.971–2.431 |
| Parse observations | 1.246 | 1.014–2.325 |
| Group by window and read | 3.072 | 2.219–5.809 |
| Count and calculate likelihoods | 2.111 | 1.970–2.316 |
| Format and write results | 0.264 | 0.128–0.349 |
| Plot and write identity information | 4.331 | 3.579–5.370 |
| Outside phase timers | 5.825 | 4.185–7.957 |

The median profiled Rscript duration was 18.757 s. Combined phases are
summed within each run before taking the median. Separate medians need
not sum to the command total. The residual includes package loading,
startup, bookkeeping and shutdown. A separate check timed only
`source("scientific/vendor/NEWPAT/SNPcall/SNPcall.R")` with the checkout
helpers in five fresh Rscript sessions. After warm-up its median was
2.686 s. This interval overlaps work in the residual and cannot be added
to it or subtracted as a fixed cost.

To reproduce the separate load check from the repository root, set
`NEWPAT_PARALLEL_HELPER`, `NEWPAT_SETTINGS_HELPER` and
`NEWPAT_SETTINGS_REGISTRY` to the absolute paths of `parallel.R`,
`settings.R` and `settings_data.json` in `src/newpat_scientific`.
Use `Rscript --vanilla` and take the difference between `proc.time()`
immediately before and after the source call. Sourcing the file leaves
the main function uncalled.

Plotting and grouping were the largest named phases. Inspect these and
package startup first in a future installed profile. Recording phases
finished sooner in these pairs, but both arms perform the same scientific
work and the host showed substantial variation. This observation does
not establish a speed benefit from instrumentation.

#### Preparing FASTA and BAI

The 34,078,772-byte FASTA and 19,344,985-byte BAM had four matching
contigs with M5 tags. Both command times include the full client FASTA/FAI
check, header validation and M5 verification before the two operations below.
The only change was whether the engine's full FASTA check and the private
BAI build overlapped. Both used one FASTA reader and four extra BAM decoder
threads. The client and engine FASTA digests matched an independent pass.
The index matched stock samtools and the pair screen stayed clear.

The median time of the two operations together fell from 0.619 to 0.455 s,
with 0.232 s of median overlap. The variant won two of four comparisons
within this interval. Whole-command changes ranged from −1.209 to +2.126 s.
The larger apparent gain in command medians also reflects variation in
common steps. Recheck on the mounted target filesystem before changing
scheduling. Retain both FASTA checks.

#### SHA-256 of original BAM bytes

The ordinary arm built the private BAI and then hashed the original BAM
in a separate pass. The variant updated the same OpenSSL SHA-256 digest
while HTSlib read compressed input for that BAI. Both used two extra
decoder threads. The observer skipped already processed prefixes and
deferred the early EOF probe. Changing just the gzip timestamp preserved
the BAI and changed the fingerprint, as expected.

The integrated arm eliminated a separate read of 19,344,831 or 154,606,905
bytes. On the larger file both indexers read 154,610,909 bytes, including
an early 28-byte probe and 3,976 duplicate bytes. The index and hash
interval had medians of 2.595 and 2.725 s respectively for the ordinary
and integrated arms. Total time did not improve consistently at either
size. All digests matched independent file reads and the full client
hash. All index bytes matched the independent stock index.

This comparison applies to one requested full digest. In automatic mode
the client records metadata for these BAMs because they exceed 16 MiB.
A digest recorded during indexing cannot replace provenance checks before
or after execution. No new hashing policy or index reuse is enabled.

Keep the header preflight. In a separate negative test a 70-byte input
truncated within the first BGZF block exceeded a four-second deadline
when passed directly to the threaded checked BAI builder. The ordinary
header check and the probe's independent single-threaded indexer both
rejected it before the threaded path. This observation concerns direct
use of the low-level helper.

The source repository contains the protocol in `scripts/perf26/README.md`
and all measurements and verification hashes in
`docs/validation/1.0-perf26-linux.json`.

### CON-18 A — Generating an index and checking a selected BAI

Two Linux x86-64 rounds at `b6f8b43` measured the complete native `execute_plan` call, including verification or generation and R output. Each run used a fresh Python 3.12.16 process, samtools and HTSlib 1.25, R 4.5.0, automatic execution with a three-worker ceiling and a new run directory. The measurements exclude desktop preparation, container startup and optional export. The BAI existed before the measured call. No cache flush was attempted.

The small fixture used `scripts/perf25/fixture.py` with `--small` and a samtools subsample of 0.009 with seed 41. The resulting BAM had 1,159 records and SHA-256 `231634abb2b4f908731c8b0bb94cd0cebef0b15aa97049a00a930b6c56fa82bc`. Each panel retained one site per contig, starting at position 64. Combined plans used two separate files with identical bytes. Each pair reversed its order in round 2.

| Plan | First mode in round 1 | Generated, round 1 | External, round 1 | Generated, round 2 | External, round 2 |
| --- | --- | ---: | ---: | ---: | ---: |
| DNP, one BAM | Generated | 9.16 s | 8.61 s | 7.69 s | 9.66 s |
| SNP, one BAM | External | 10.09 s | 8.21 s | 9.66 s | 9.03 s |
| DNP and SNP, two BAMs | Generated | 27.56 s | 38.42 s | 28.82 s | 27.35 s |

All 24 individual tables matched their serial controls byte for byte. An independent sequential `samtools view` read of the synthetic alignments reproduced reference, alternate, other and total counts in all 96 rows. The single-caller runs used three chromosome workers and checked pairs before splitting. In the two-sample runs both callers scanned sequentially despite having prepared the indexes. A separate one-BAM combined test confirmed direct access through the same verified BAI in both callers.

A mixed experiment used the complete 128,002-record fixture twice, with a selected BAI for one sample and an export for the other. The four tables matched sequential counts at 128 sites each. After removal of the working files, an explicit query of the exported BAI at `chrTiming01:64-64` returned the same 1,000 records in the same order as the sequential scan.

These are functional checks on synthetic inputs. DNP and combined timings changed direction between rounds. Two SNP pairs on this workload do not establish an advantage on large BAMs or installed systems. Keep fresh generation as the default. Include the whole-BAM check in comparisons because it occurs before caller-level index timers start.

### Container checks for caller comparisons

The scientific CI job runs `scripts/verify_performance.py` against the built image. It uses three separate containers with the bundled synthetic timing BAM. The ordinary and experimental plans request two CPUs and 6,144 MiB each. The third requests overlap with two CPUs and 3,072 MiB. The checks use the effective grants. When the lower grant cannot fit both callers, admission should skip optional SNP coverage probes and index creation. The analysis can still build its required index later.

The verifier compares the CPU and memory limits reported by Docker inspection with the requested limits. It checks outputs against their digests, the two count tables against the timing fixture reference, and the SNP pileup, genotypes and applied settings across runs. The field reader verifies the schedule and worker grants. The three synthetic runs use a temporary directory because each SNP pileup exceeds the qualification archive's 8 MiB per-file limit. After verification, the `caller_profiles` entries in `newpat-performance-check/artifacts/verification.json` retain the output digests, parameters, inspected limits, decision and engine cgroup peak at plan completion. A missing kernel counter remains null. CI uses no speed threshold.

### Measuring an installed Windows or Apple Silicon job

Use the `NewPat-Field-Benchmark` ZIP from the installer build for the installed candidate. The launcher and the comparison check both the project version and the complete source commit against the package manifest. Mixing two builds with the same version but different commits stops the comparison.

The development field kit accepts repeated `--bam` arguments, an indexed FASTA, a DNP panel and an SNP panel. Both arms use the installed CLI, the same BAMs and the same scientific settings. The kit checks the actual overlap or fallback, the resource grants and the output tables. It measures the first access before hashing the inputs, warms up the other mode and alternates the order for three timed pairs. A second session started with `--first overlap` reverses the initial order. Prior cache state needs separate evidence for a cold-cache claim. The portable report contains sample aliases, file sizes, digests and timings. The BAMs and full logs stay on the testing machine.

On macOS the kit requests the ordinary or overlap mode explicitly from the matching launcher. The launcher still clears inherited NewPat settings. Only the paired analysis receives the measurement request, and only the experimental invocation requests overlap. Runtime preparation and ordinary desktop launches receive neither flag.

The report includes the time spent evaluating the experimental schedule and the engine cgroup's memory high-water mark at plan completion when available. That peak covers all work charged to the cgroup, including file cache. A shared Linux cgroup may include unrelated processes. An unavailable peak stays empty and the report marks memory evidence as incomplete. This one-time reading leaves both modes free of continuous diagnostics.

The kit records initial installation checks and runtime preparation in `preparation_seconds`. Each job's `wall_seconds` covers the installed command from launch through exit, including any repeated preparation such as the macOS launcher's Lima check. Kit validation and PDF export are outside the job timer. The kit records the host limits, suggested, configured and detected VM capacity, workload estimates and scheduling reasons when available. `overlap_seconds` covers the caller steps. `worker_overlap_seconds` intersects the union of recorded samtools process and R task intervals for each caller. Neither measures CPU occupancy. With incomplete records a positive intersection is a lower bound and an undetected intersection stays null.

A pair contributes a timing change only when the budgets match, the caller steps overlap in the experimental job and each job was admitted alone without waiting. A fallback, contention at admission or missing queue evidence in a measured pair gives `CONFRONTO_INCOMPLETO`. A budget mismatch within or across pairs gives `BUDGET_DIFFERENTI`. Either condition suppresses the overall median. The admission record cannot rule out unrelated host load or another job starting later. A mismatch in scientific tables or settings fails the comparison.

The next decision about automatic overlap needs these comparisons on Windows/WSL2 and Apple Silicon/Lima with representative inputs and panel coverage. The kit is a development tool and adds no setup or calibration step to the desktop workflow. The extracted ZIP includes the commands for both platforms. [Field kit instructions](https://github.com/GregorioDalia/NewPat-Desktop/blob/dev/1.0-integration/scripts/field_kit/Confronto-caller.txt)

<a id="misure-e-significato"></a>

### Reading private alignment index times

The ordinary field kit records `alignment_index_seconds` per caller step in `report.json`. The paired kit includes the same measure under each trial’s `phases`. It covers elapsed time preparing private alignment indexes, including waits. Check `alignment_index_actions` for counts of indexes generated and shared within the job. A historical `restored` action indicates an experimental cross-job transfer. Exclude such trials from independent-run comparisons. Several DNP builds can overlap. One timer covers the batch.

In `confronto.csv`, `dnp_alignment_index_seconds` is part of `dnp_pileup_seconds`. The separate `dnp_index_seconds` measures R indexing of the pileup. The `snp_max_alignment_index_seconds` column gives the largest individual SNP step value when every sample has a timer. The preliminary SNP estimates can include index work before those steps. Inspect `snp_sample_estimates[].index_seconds` separately. Use the job wall clock for totals. Adding nested or concurrent times would double-count work.

In the paired kit, experimental admission can prepare indexes before either step starts, even if the plan falls back to ordinary scheduling. Both steps may then report reuse. Each trial’s `admission_index_timings` lists the recorded SNP probes by step ID. The start offset uses the probe module’s monotonic clock origin. The durations can overlap and are already included in `admission_seconds`. Missing values provide no timing evidence.

Both columns stay empty for dual runs. A missing step timer on a BAM leaves the corresponding value unavailable and makes ordinary field phase telemetry incomplete. The paired comparison continues to assess matching outputs, budgets, overlap and admission independently.

## Interpreting measurements

| Measure | Scope |
| --- | --- |
| Total wall time | The benchmark supervisor measures the complete command, including startup, environment setup, preparation, computation and finalization. |
| Run duration | Difference between `started_at` and `finished_at` in `run.json`. |
| Step duration | Preparation, computation and verification for one step in `workflow-state.json`. Concurrent steps can overlap. |
| Phase duration | Monotonic time between engine events. The R phase can include samtools, calculations and plotting. Nested phases overlap. |
| Docker memory | External Docker observer. On Linux the Docker CLI subtracts inactive cache when displaying memory. |
| Cgroup memory | Kernel accounting for the entire group, including applicable cache. A peak is available when the kernel exposes the counter and the observer reads it. |
| Process RSS | Resident memory for an R, samtools or supervising process. Summing RSS can double-count shared pages. |
| CPU and I/O | Counters visible inside the container. Host filesystems, caching and virtualization affect attribution. |

Use the same memory source across runs. Periodic samples can miss short peaks. A kernel peak reflects activity up to the last successful counter read. Leave missing measurements unavailable. For exit code 137, check the diagnosis in `run.json`. Docker can flag an out-of-memory termination of the container. When a child process is killed and the engine survives, an increase in the Linux cgroup `oom_kill` counter during the command confirms that the kernel killed a process in that group for lack of memory. Use the scientific step log and the per-process samples to identify the affected phase. Exit code 137 alone leaves the cause open.

<a id="consultazione-dei-risultati"></a>

## Files to inspect

| File or field | Contents |
| --- | --- |
| `run-report.html` | Human-readable overview and links to measurements. |
| `run.json` → `resource_budget` | Capacity, reserve, policy and startup worker ceiling. |
| `run.json` → `concurrent_execution` | Fixed CPU and memory allocation, participants, number and duration of admission checks, waiting status and desktop queue timing. |
| `work/desktop-scheduling/grants.jsonl` and `workflow-state.json` → `desktop_resource_grants` | Historical runs using step-boundary grants. The two records identify host offers and the grants applied by the engine. |
| `performance/summary.json` | External Docker observer summary. |
| `performance/container-samples.jsonl` | Container resource samples. |
| `performance/engine/summary.json` | Availability and summary of engine measurements. |
| `performance/engine/samples.jsonl` | Cgroup and process samples. |
| `performance/engine/phases.jsonl` | Phase start, end and duration. |
| `work/parallel/*.jsonl` | Worker budgets and task events. |
| `work/dnp-acquisition-budget.json` | DNP acquisition worker allowance. |
| `work/dnp-pileup.json` | Acquisition strategy, elapsed time and observed processes. |
| `work/dnp-blocks.json` | Acquisition, indexing and R block execution metrics. |

When you export diagnostics for a selected experiment, its `run.json` includes the startup budget. For older experiments that adjusted resources between steps, the ZIP also includes the recorded numerical offers and applied limits when available. Match them by `grant_id` to see which offers took effect. The export keeps up to the latest 256 records from each source within the bundle’s byte limits. The ZIP manifest reports truncation and unreadable journal rows.

The scientific worker and DNP files in `work/` are relative to `output/workflow/steps/<id>/` for a plan. Compare the recorded allocation with the phase estimates, eligible tasks and observed worker counts. Sum task times to describe work performed. Use phase or wall duration to describe time experienced by the user. Short runs, interruptions and file-size caps can leave partial measurements. Inspect collector status alongside analysis state. Reports may include original sample names and paths.

<a id="protocollo-per-un-bam-grande"></a>
<a id="protocollo-per-input-reali"></a>

## Repeating a real-data benchmark

1. Keep file contents, indices, panels, frequencies, sample order, family roles, settings and checksum policy fixed. Record application and image identity.
2. Keep hardware, storage, power source, power profile, VM allocation and container limits fixed. Record competing load. Full hashing also reads every byte. Distinguish the first read from subsequent cached reads.
3. Alternate conditions, using a new run name each time. Where practical, repeat at least three times. Report median, spread, test conditions and any failures.
4. Verify sample identities and output agreement. Keep synthetic and real-data results separate. Fix the pairs/trios, panels, cutoffs and frequencies for CPI/postnatal CPI.
5. Change one factor at a time. Separate DNP acquisition, indexing and block computation. For composite workflows record both overall and per-step time.

The checkout includes a supervisor for DNPcall or DNPcall → Contamination. It accepts a list of distinct BAMs. This example uses a one-line list. Write each condition to a new directory. Omit `--performance-diagnostics` for a normal timed run.

```sh
python scripts/benchmark_workflows.py \
  --bamlist /data/one-sample.txt --reference /data/genome.fa \
  --panel /data/DNP_list.txt --output-dir /results/dnp-benchmark \
  --sample-counts 1 --repeats 3 --workflow dnp-call --performance-diagnostics
```

`benchmark.json` retains inputs, times, resources and available summaries. To compare one, two and N BAMs in one experiment, pass the desired counts to `--sample-counts` (for example, `1 2 4` for a four-file list). For each count the supervisor selects that many entries from the start of the same ordered list. To measure several desktop experiments competing for the runtime, launch the same workload as separate experiments, record their submission times and compare the elapsed time to finish the whole group with each run’s individual time and assigned resources.

The [installed synthetic suite](WINDOWS_INSTALLATION_TEST.md) checks known workloads. For a physical Apple Silicon comparison, the [Mac worker benchmark](MACOS_INSTALLER.md#compare-worker-settings-on-an-apple-silicon-mac) uses the installed package and checks each condition against the serial output. The [0.9.10 audit](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.10/docs/AUDIT_0.9.10.md#portable-cpu-and-memory-policy) identifies which measurements came from earlier Mac runs and which exercised the policy on Linux. Measure representative local inputs to estimate elapsed time on a particular machine. [Run records](RUNS.md) · [Docker statistics](https://docs.docker.com/reference/cli/docker/container/stats/) · [Linux cgroup v2 counters](https://docs.kernel.org/admin-guide/cgroup-v2.html)

### Synthetic comparison of the fixed allocation

The [sixteen individual measurements and scientific output digests](https://github.com/GregorioDalia/NewPat-Desktop/issues/106) cover one BAM with 128,000 alignments over four contigs from the [bundled timing fixture](https://github.com/GregorioDalia/NewPat-Desktop/tree/v0.9.100/examples/synthetic-trio/timing). Each caller analyzed 128 loci. The Linux AMD64 scientific runtime used R 4.4.2, samtools 1.25, four logical CPUs selected by affinity and about 9.73 GiB of visible capacity. Each profile was measured twice, reversing the run order on the second pass. Files were on memory-backed storage with a warm cache on a shared host.

| Median engine wall time | Serial | Up to two workers | Up to four workers | Automatic |
| --- | ---: | ---: | ---: | ---: |
| DNPcall | 12.58 s | 9.71 s | 9.25 s | 9.25 s |
| SNPcall | 7.45 s | 7.49 s | 6.86 s | 7.20 s |

Automatic DNP acquisition used three processes and the R phase used two. Automatic SNP acquisition used four. Both pileups and four result tables were byte-identical across profiles. At every site, each caller returned 600 reference reads, 400 alternative reads, zero other reads and genotype 0/1. The elapsed times cover the engine command. Installed GUI startup, VM startup, physical disks and the effect of competing experiments require separate measurements.

<a id="collaudo-dei-cinque-moduli-nella-0850"></a>
<a id="collaudo-del-parallelismo-0812"></a>
<a id="collaudo-del-pileup-parallelo-0813"></a>
<a id="collaudo-delle-ottimizzazioni-0814"></a>

Earlier experiments and their test conditions are indexed in the [historical performance studies](https://github.com/GregorioDalia/NewPat-Desktop/blob/c2b936b6d581137746b372b9bbade2318bae716c/docs/archive/README.md#audits-tests-and-decisions).
