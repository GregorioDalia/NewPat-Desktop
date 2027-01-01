# Technical and domain validation worksheet

Record installation, execution and scientific agreement separately. Identify the exact package, commit, platform and data used. Use **not run** or **not assessable** where appropriate. The installed self-test covers its fixtures. Scientific suitability on representative data requires independent domain review. [Installed synthetic suite](WINDOWS_INSTALLATION_TEST.md) · [Installer acceptance](INSTALLER_ACCEPTANCE.md)

From 1.0.0 the maintainer records [candidate observations](INSTALLER_ACCEPTANCE.md#candidate-observations) per installed scenario and per module. Keep each claim tied to the reviewed build, report and data scope. A pending domain review or deferred non-upgrade trial remains outstanding on either distribution channel.

## Environment and installation

Use a separate record for Windows 10 22H2 x64 build 19045, Windows 11 x64, macOS 14+ Intel, macOS 14+ Apple Silicon and Ubuntu 24.04 x86_64 as applicable. Windows uses WSL2. The Mac uses Lima and a scientific image built for the host architecture. Ubuntu uses its local Docker daemon. Distinguish installed packages from source checkouts.

| Field | Observed value |
| --- | --- |
| OS version, hardware and architecture | |
| NewPat version and full installed source commit | |
| Installer build ID, package source, route and SHA-256 | |
| Downloaded payload SHA-256 for the guided Windows setup | |
| Logical CPUs, physical RAM, account type and effective runtime limits | |
| Windows WSL2 version and initial availability | |
| Mac model, Lima version, guest architecture and Rosetta availability | |
| Ubuntu Docker Engine and Compose versions, origin and daemon access | |
| Clean install, repair or upgrade from which version | |
| Data and results roots | |
| Setup outcome, permissions, restarts and manual steps | |
| `doctor --runtime` and final `self-test` result | |
| Desktop launch, interaction and terminal menu access | |
| Isolation from other or experimental installations | |
| Saved preferences and actual values in the run summary | |
| Input checksum mode and CPU, RAM and process limits | |

On Windows, exercise the complete ZIP and guided setup separately. Open the shortcut for that installation and [verify the active commit](DISTRIBUTION.md#identify-an-installed-build). Retain `setup.log` and `state.json` in the active application directory's `.runtime\installer` folder. Test initial WSL enablement, reboot/resume, installation on a working WSL system and upgrade as separate cases.

On Ubuntu, record the initial Docker and Compose state and any dependencies installed with the DEB. Start NewPat as the regular user. Check that the account can open the saved results after signing in again and that unrelated workloads retain their settings. [Ubuntu installation](LINUX_INSTALLER.md)

On the Mac, open the architecture-specific `.pkg`, launch NewPat from Applications, check Lima provisioning and open both the desktop interface and the packaged CLI. Retain `runtime.json` and `setup.log` in `~/Library/Application Support/NewPat-Desktop/.runtime/macos`. Record Gatekeeper messages and path or authorization issues. On Apple Silicon, confirm that the guest, R and samtools execute natively on ARM64 with Rosetta disabled.

For each platform test reopening, reinstalling, resuming interrupted setup and retention of user files. Distinguish reinstalling the same build from upgrading between versions. Use the documented ownership check for Mac VM removal. Check the package actually used, in addition to reviewing [automated build evidence](CI_CD.md).

<a id="prima-prova-con-docker-desktop"></a>

## First end-to-end check

For a first check without study data, open **Environment and help → Open demo**, review the three prefilled BAMs and run both callers with the supplied reference and panels. For each caller, the three maternal loci should each have 96 REF, 4 ALT and genotype `0/0`. The paternal and child loci should each have 50 REF, 50 ALT and genotype `0/1`. All have zero Other reads. Choose **Save example data** to copy the instructions and inputs for the downstream analyses. The [expected results table](../tests/fixtures/synthetic-trio-v2/expected.tsv) lists all 18 rows and their coordinates.

For a representative case with your own inputs, follow these steps.

1. Open NewPat, check the version and choose a results folder for the test.
2. Run the environment check (option **8** in the terminal menu).
3. Run DNPcall on a known BAM, matching indexed reference and DNP panel. Record settings before launch.
4. Verify final state, sample count, alias mapping, loci, counts and genotypes.
5. Use the matching panel and individual count tables for Contamination. Compare the summary and per-site results.
6. Exercise SNPcall, prenatal CPI, postnatal CPI and fetal sex on cases with the required inputs, roles and independent expectations. The demo trio covers autosomes only. Use separate [maternal reference cases](../tests/fixtures/fetal_sex/README.md) for fetal sex. [User guide](USER_GUIDE.md)

`--dry-run` exercises request preparation. Record it as a simulation. A scientific comparison requires an executed run and actual outputs.

### Check all six modules with the examples

Record the build, example version, settings, run IDs and observed values for each check. Use fresh experiments with default parameters and no manual exclusions. Compare the table-only route with the alignment route before changing settings.

| Inputs | Checks |
| --- | --- |
| [Three simulated samples](GUI.md#try-the-shared-example) | Across both callers, check 18 sample–marker–site combinations. Each has 100 reads. Expect 96 REF, 4 ALT and genotype `0/0` for `mother`, 50 REF, 50 ALT and `0/1` for `father` and `child`. |
| [Trio v2 tables](USER_GUIDE.md#check-the-plan-and-the-results) | Test DNP and SNP separately. Check the mean contamination and number of informative sites per sample, both prenatal selections and the three postnatal contributions. Compare the full-precision log index before checking the rounded display. |
| [Two maternal cases](../tests/fixtures/fetal_sex/README.md) | Compare all four native output tables for each case. Record F and M in the native summaries. Check that the desktop and both PDF formats explain why neither case meets the default site minima. Verify included and covered Y sites separately. |

### Composite plans

Check both the plan outcome and its individual steps. Compare every DNP or SNP table with the one consumed downstream. Keep marker types distinct. Verify the original BAM or CRAM to table mapping, roles and IDs for pairs or trios, including families sharing a parent. Compare single-module results with the same steps inside a plan at identical settings. For SNPcall compare the BAM and imported-pileup routes from the same case and test same-named files in separate directories. Exercise invalid input and cancellation. Pending dependants should stay blocked and existing evidence should remain available. A repeated experiment gets a new folder.

For prenatal CPI, supply appropriate maternal cfDNA and paternal samples and compatible frequencies. For postnatal CPI, supply distinct mother, father and child samples. SNP and DNP calls can each feed Contamination, prenatal and postnatal CPI on their respective branches. A contamination estimate is a separate output and does not drive an automatic CPI filter.

### Reuse and review of calling tables

For each marker type, keep an unfiltered run and the SHA-256 of every source table. Reopen the counts, remove a known coordinate and compare each result with a separate run on independently filtered copies. For CPI, check every participating table containing that locus, including maternal cfDNA. For Contamination and fetal sex, check only the selected input and step. Preserve an untouched calculation as a control.

Check the excluded coordinates, original and retained counts and both digests in [the run record](RUNS.md#manual-exclusions). Verify the results ZIP and reopen with the original receipt. Repeat with the receipt unavailable in a separate data directory. An unverified selection must not be presented as verified. Start a fresh analysis and check that all original loci are available. Record scientific review of the exclusion policy separately.

## Repeat the scientific correctness suite

From the repository root, build the candidate scientific image and run the same native suite as CI. These commands work with Linux containers in Docker Desktop on Windows PowerShell, macOS, or Docker on Linux. They generate tiny artificial reads and tables locally. The inputs, reference bases and expected observations are defined in the tests. No study BAMs or external genome downloads are required.

```sh
docker build --platform linux/amd64 -f docker/scientific-runtime/Dockerfile -t newpat-science-check .
docker run --rm --platform linux/amd64 --network=none --cpus=4 --memory=8g -v "${PWD}:/qualification:ro" -v "${PWD}/build/oracle-results:/evidence" -w /qualification -e PYTHONPATH=/opt/newpat/lib:/qualification/src --entrypoint python3 newpat-science-check /qualification/.github/scripts/check_native_r.py --report /evidence/native-r.json
```

A successful run exits with code 0 and writes `"passed": true` in `build/oracle-results/native-r.json`. The report records the scientific manifest and test-source digests, R and samtools versions, duration by test method, parameterized comparisons, and any failures or skips. A missing required suite or a skipped native test prevents a pass. The scientific job attaches the same report to its diagnostics in the native R check directory. Runs on different machines can be compared using the same revision, manifest and test case IDs. Durations include fixture construction and validation.

| Question | Inputs and expected result |
| --- | --- |
| Are the counts, genotypes and likelihoods right? | Cross all 12 ordered SNP allele pairs and all 240 ordered DNP haplotype pairs with ten read mixtures. Each mixture specifies the reads before BAM creation. Compare REF, ALT, Other and GT and independently calculate the three diploid log-likelihoods at known Phred scores. Separate cases vary Phred and mapping quality, zero-quality observations, depth limits, orphaned pairs, excluded flags and acquisition modes. [Caller oracle](https://github.com/GregorioDalia/NewPat-Desktop/blob/bdf17ee97265edde3b65a04d26abd61786db5a87/tests/test_native_r_caller_oracle.py) |
| Is the correct reference and sample used? | Run three distinguishable BAM profiles with plain and BGZF FASTA, changed reference bases, sample order and indexing. A matching panel on an allele-swapped reference must produce the predicted counts. An old panel against those same bases or a missing compression index must fail. These are small custom assemblies. The hg19/GRCh37 and hg38/GRCh38 catalog checks are separate. [Reference oracle](https://github.com/GregorioDalia/NewPat-Desktop/blob/bdf17ee97265edde3b65a04d26abd61786db5a87/tests/test_native_r_reference_oracles.py) |
| Does contamination use the right sites and denominator? | Sweep all 91 splits of 90 allele observations at four Other-read levels. Test default, asymmetric and strict settings on both marker types. Check site membership, unexpected-read counts, fractions, the sample mean, sample standard deviation and the expected missing values in empty or one-site samples. [Contamination oracle](https://github.com/GregorioDalia/NewPat-Desktop/blob/bdf17ee97265edde3b65a04d26abd61786db5a87/tests/test_native_r_contamination_oracle.py) |
| Does prenatal CPI change by the predicted amount? | Multiply independently specified rational per-site indices and compare both the product and its base-ten logarithm at each fetal-read threshold. Repeat with exchanged alleles, altered settings and two panels. In a separate batch, six pairs share parents. Their six different single-locus indices are known in advance and must stay attached to the right pair when ordering and worker settings change. [Threshold and panel oracle](https://github.com/GregorioDalia/NewPat-Desktop/blob/bdf17ee97265edde3b65a04d26abd61786db5a87/tests/test_native_r_prenatal_oracle.py) · [Family oracle](https://github.com/GregorioDalia/NewPat-Desktop/blob/bdf17ee97265edde3b65a04d26abd61786db5a87/tests/test_native_r_family_oracle.py) |
| Does the revised prenatal model match the supplied examples? | The [20-marker DNP and SNP cases](../tests/fixtures/prenatal_cpi/README.md) supply summaries, threshold series and HOM audit tables. Compare matching and mismatching counts as well as the indices. Exercise the optional HOM rule separately because both published examples use its default, off. |
| What contributes to the postnatal scalar? | Exercise the 27 combinations of maternal, paternal and child diploid genotypes, including disabled combinations, maternal incompatibility, paternal mismatch and HET–HET loci. Compare the site PI values, log sum and single trio result with the analytical expectation and the upstream examples. [Upstream expected site tables](https://github.com/lpistacchia/NEWPAT/tree/97c4eb5f7a901d0435b950c3e2a52a8bd7eae9d4/CPI_postnatal/examples/outputs) |
| How does fetal sex handle regional choices? | Match the four published files for each [reference case](../tests/fixtures/fetal_sex/README.md). Compare combined and separate maternal DNP counts. Check all eight native marker combinations, available ratios, zero Y coverage and boundary values. Only DNP/DNP/SNP receives a native classification. In the desktop verify that DNP/DNP/SNP and SNP/SNP/SNP use the same ratio boundaries. Check each site minimum exactly and one site below, including zero-coverage Y sites retained by the recorded policy. Check the median of the individual autosomal percentages against each marker-specific minimum, including equality, a value just below, an even number of sites and an unavailable denominator. Verify that changing the minimum for fetal sex leaves the prenatal CPI unchanged. |
| Are the selected settings preserved? | In `tests/test_scientific_settings.py`, check omission, nullability, admissible choices and each effective boundary on both sides. Compare Python validation and the R record before display rounding. Keep missing input parameters separate from a lack of informative sites. |

For example, in the shared-parent case the synthetic maternal sample contains 97 REF and three ALT observations. At an ALT frequency of 0.2, a homozygous ALT father gives a single-site index of 5, a heterozygous father 2.5, and a homozygous REF father 0.1 with the selected mismatch weight of 0.02. The table is checked separately for each pair and fetal-read threshold. These are software checks against the specified model. Accuracy on representative family data requires separate domain validation.

## Per-analysis record

| Field | Observed value |
| --- | --- |
| Case ID suitable for sharing | |
| NewPat version, image identity and run name | |
| Workflow, input mode and configured parameters | |
| Input provenance, genome reference, panels and frequencies | |
| Plan step IDs, sample IDs, marker types, pairs or trios | |
| Output location | |
| Expected result and source of that expectation | |
| Observed counts, estimates and relevant plots | |
| Columns, ordering, comparison criteria and numerical tolerance | |
| Technical outcome (completed, failed or interrupted) | |
| Scientific outcome (agreement, discrepancy or not assessable) | |
| Usability problems, exact messages and reproducible materials | |

For a revised scientific script, retain the upstream revision, a shareable example input, the author’s invocation and the independently checked expected result. For the revised postnatal workflow use the enabled mother–child combinations, verify the raw CPI and its log₁₀ value, and check for a zero site count and two unavailable indices when no sites qualify. For fetal sex, compare the four output tables for each [published upstream example](https://github.com/lpistacchia/NEWPAT/tree/dde1a759e4b994a42ec9c9651f896394c546b109/Fetal_sex/examples) and exercise the Undetermined outcome and filter boundaries.

A rerun of the same implementation measures repeatability. Use an independent analytical result, validated dataset or reference implementation when evaluating accuracy.

## Coverage by module

| Area | Cases and observations |
| --- | --- |
| DNPcall | Single and multiple alignments, BAM, CRAM and mixed sets, list and repeated arguments, serial and parallel execution, sample aliases, locus counts and genotypes. |
| SNPcall 2.0 | BAM, CRAM and matching pileup, REF/ALT/Other, qualities, likelihoods, genotypes at the configured Other threshold (default 10%), central and neighboring indels, overlapping windows, uncovered loci and multiple samples. |
| Contamination | Identical inputs selected by file or directory, optional `ratio_REF_ALT`, no informative sites. Check that omitting `REF`, `ALT` or both from a count table stops the analysis and identifies the missing columns. |
| Prenatal CPI | Explicit pairs, compatible frequencies, all loci, one panel or several labeled cutoffs, fetal fraction, CPI curves, count-only and percentage-only thresholds, their intersection and no informative sites. |
| Postnatal CPI | Explicit trios, SNP and DNP frequencies, the four compatible genotype combinations, mismatches, coverage at the cutoff and no eligible sites. |
| Fetal sex | One maternal cfDNA sample, regional panels and reimported tables, archived combinations, insufficient sites, discordant ratios, uncovered Y sites and exclusions that would empty a region. Verify that other selected analyses can continue without fetal sex. |
| Composite plans | Both caller branches, all four downstream analyses, explicit families, single and batch SNPcall, standalone parity and blocked steps on failure or interruption. |
| Paths and validation | Spaces, paths outside the project, custom results roots, missing files, invalid encoding, duplicate headers, aliases and case collisions. |
| User interaction | Saved defaults, a clean new experiment form, per-run overrides, cancellation, results access and reopening after failure. |

Repeat a known case with identical explicit parameters and compare effective values in `run.json`. Test changing, discarding and restoring preferences and a saved reference that becomes unavailable. Direct CLI runs should use their own explicit arguments. Test SNP and DNP panels with and without headers and with mixed allele case. Confirm that identical repeated markers generate a warning and count once, while conflicting alleles stop the call. Original files must remain intact. Reject negative counts, repeated count-table loci, zero or nonfinite frequencies. Record warnings separately when supplied values are retained, for example a ratio inconsistent with the counts. [Input and output checks](INPUT_VALIDATION.md)

For equivalent modes, compare the actual tables using the preselected order and tolerance. Keep CPI cutoff labels separate. For plots check zero, class boundaries, missing values, sample labels and legibility with many loci. An `NA` estimate can be expected without informative sites. For DNP, check the samtools exit and artifact validation. [Scientific references](../scientific/README.md)

Test cancellation through both the supported interface and CLI. A failed run must remain accessible with its log. Incomplete-run inspection should distinguish unavailable runtime, absent container and active container while preserving the original record. [Run states](RUNS.md)

## Reproducible comparisons for family WGS cases

The [family study](https://github.com/GregorioDalia/NewPat-Desktop/issues/117) uses 1000 Genomes trios as a source of whole-genome sequencing (WGS) data. Keep the original trios for postnatal comparisons. Define biological and unrelated comparisons in advance. Verify pedigree and relatedness before assigning a negative comparison. A different family identifier alone does not establish that the participants are unrelated.

For prenatal comparisons, record the target and observed mixture depth separately from the source WGS depth. Record the negative control (0% fetal fraction) separately from the low-fraction conditions. The study and its scientific assessment remain open.

Before testing, agree on the following items and record the decisions with the study.

- Specify the number of replicates, the unrelated comparisons, any additional low-fraction and known-contamination controls, and the expected outcome per condition.
- Define acceptable differences, units and denominators before comparing estimates. Count missing, non-calculable, inconclusive, indeterminate and non-assessable outcomes separately where applicable. Record technical failures separately from scientific outcomes.
- Assess the two fetal sex marker combinations separately. Report both the proportion assessable among all cases and agreement among classified cases. Keep 30/10/10 as the initial site minima. If tuning these minima, separate exploratory families from those used to evaluate the revised settings.

Keep a local record for each case and replicate. Freeze the reference results and comparison plan before inspecting the candidate outputs.

| Record | What to keep |
| --- | --- |
| Source and roles | Coded case and replicate IDs, dataset release and accessions, pedigree evidence, assignment of each sample to its biological role and input SHA-256 values |
| Simulation | Generator revision, exact command and seed, intended and realized depth and fetal fraction, and the independently produced truth record |
| Analysis | Reference build and sequence digest, panel and frequency file digests, regional marker choices, selected loci, effective settings, software revisions and run IDs |
| Comparison | Reference provenance, fields and unique keys, units, treatment of missing values, criteria agreed in advance, comparison command and report |
| Review | Technical outcome and discrepancies, then a separate scientific assessment with reviewer and date. Leave the assessment pending if the required expectation is unavailable. |

### Compare individual result tables

From the source checkout, use `scripts/compare_validation_tables.py` on two separate local files. For example, after running the supplied Female_fetus example, place its generated summary at `observed/Fetal_sex_summary.txt`. Run the following from the repository root.

```sh
python scripts/compare_validation_tables.py tests/fixtures/fetal_sex/outputs/Female_fetus/Fetal_sex_summary.txt observed/Fetal_sex_summary.txt --key Sample --numeric N_A_sites N_X_sites N_Y_covered_sites Ratio_A Ratio_B Ratio_C --text Fetal_sex
```

Repeat for the site tables. Use only fields present on both sides. A table containing multiple samples needs a sample identifier in its key. For per-sample tables verify the sample map first. Keep marker combinations and analysis settings separate.

| Table | Example keys | Examples of fields to compare |
| --- | --- | --- |
| SNPcall or DNPcall per sample | `chr pos` or `chr pos1 pos2` | REF, ALT and GT as text. REF, ALT and Other counts and total as numbers. |
| Contamination | `individuo` | `informative_sites` and `mean_contamination` in the original units |
| Prenatal CPI | `Pair` for a single panel with unique pair names | `Median_fetal_fraction_raw` and `Log10_CPI_medianFF`. Compare each panel and curve separately. |
| Postnatal CPI | `Trio` within a marker branch | `N_sites`, `CPI`, `Log10_CPI` and the per-site contributions in their own table |
| Fetal sex | `Sample` within one marker combination | Counts and available ratios. Compare the native status as text, keeping `Not classified` distinct from `Undetermined`. Compare the [desktop interpretation](RUNS.md#fetal-sex-records) separately, including the reasons for any unmet minimum. |

Supply UTF-8 tab-separated files or add `--format csv` for comma-separated tables such as the prenatal summary. Keys and `--text` fields are literal. The tool matches rows by key and compares only the selected fields. It compares `--numeric` values as exact decimals, without rounding or scientific tolerances. An `NA` on one side and zero on the other differ. Two `NA` values increment `both_na` for the column and contribute no numerical agreement.

The JSON report includes both file digests, the comparison settings, row counts, field counts and the first differing line numbers. Keep it with the local case record. It omits sample identifiers and cell values. Exit 0 means the selected fields agree with at least one comparable value. Exit 1 flags differences, including missing or extra keys. Exit 2 indicates invalid input, including a duplicate key. Exit 3 means no comparable values were present on either side. Agreement alone cannot establish scientific suitability.

## Isolation, updates and resource settings

Qualify the candidate on a clean profile. Record package checksum and commit, verify the default paths, complete the demo, reopen its results and check a known scientific output. For a later NewPat update, identify both builds and confirm that paths, preferences and results survive the handoff.

For resource configuration, record physical RAM, saved and effective VM settings and container limits. Test preview cancellation, saving with restart deferred and applying after confirmation. Verify backups and unrelated settings. Coordinate a WSL restart with work running in other distributions.

Use sample filenames with spaces and identical basenames in different folders. Verify sample maps and labels in tables and PDFs against canonical outputs. For failures distinguish an observed cause, unavailable diagnostics and an inference based on an exit code.

### Regression checks for direct BAM access and version comparisons

From a development checkout with Python 3.12 and the development dependencies installed, run the focused checks below. The native tests also require R, its scientific dependencies and samtools. Use the scientific image check above for qualification, since a host without these dependencies can skip tests.

```sh
python -m pytest tests/test_overlap_checks.py tests/test_overlap_failures.py tests/test_private_index_lifecycle.py
python -m pytest tests/test_native_r_dnp_indexes.py tests/test_native_r_snp_indexes.py
python -m pytest tests/test_gui_service.py tests/test_result_receipts.py
python -m pytest tests/test_field_kit.py tests/test_windows_benchmark_launcher.py scripts/field_benchmark
```

| Risk | What the tests must establish |
| --- | --- |
| SNP reads an unchecked interval | Compare all ordered pairs of windows over five coordinates against an independent containment calculation. Exercise a different contig, an uncovered gap, changed filters and a replaced executable. |
| A split alters scientific output | Compare the actual pileup bytes with a separate ordered samtools scan. A single unsafe part in a later sample must keep the joint scan in order. |
| Another caller observes partial evidence | Interrupt a writer before publication, cancel a waiting caller and retry after a failed index build. Repeat the same inputs in a fresh experiment and check that all private paths have changed and the previous ones are gone. |
| A stale report is exported | Change the inventory during the receipt transaction or alter provenance after the user has selected a report. A failed transaction must leave other experiments intact. |
| An invalid pair affects the timing conclusion | Reject duplicate arms, failed trials, invalid durations and incomplete index evidence. Exclude first access and warmup. Keep valid outliers and require matching resource grants. |

These regressions test the work performed and its outputs without setting wall-time limits for performance. Measure speed separately with the [installed benchmark](PERFORMANCE.md) on the target machine.

## Evidence and reporting

Retain the run, including `run.json`, `execution.log`, `work`, outputs and the inputs needed to repeat the case. The default `auto` provenance policy records size and modification time for files larger than 16 MiB. Use `--input-hashes full` when the protocol requires full checksums and account for the additional I/O.

Report the software version, platform, exact operations, expected and observed results and complete error message. Logs, names and paths may identify samples. Review materials before sharing them through an appropriate channel.
