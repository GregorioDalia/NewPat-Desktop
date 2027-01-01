# Scientific programs and reference models

NewPat packages six R programs from [DNPcall](https://github.com/fravasini/DNPcall) and [NEWPAT](https://github.com/lpistacchia/NEWPAT). The image includes R, samtools, their dependencies and the `newpat_scientific` preparation library. Before execution the engine checks all six operational scripts against [SHA256SUMS](SHA256SUMS). Analyses use the copies inside the verified image. The host client owns file selection and run records.

| Workflow | Bundled source |
| --- | --- |
| DNPcall | [DNPcall.R](vendor/DNPcall/DNPcall.R) |
| SNPcall | [SNPcall.R](vendor/NEWPAT/SNPcall/SNPcall.R) |
| Contamination | [detect_contamination.R](vendor/NEWPAT/contamination/detect_contamination.R) |
| Prenatal CPI | [cfDNA_CPI_estimator.R](vendor/NEWPAT/CPI_from_cffDNA/cfDNA_CPI_estimator.R) |
| Postnatal CPI | [Postnatal_CPI.R](vendor/NEWPAT/CPI_postnatal/Postnatal_CPI.R) |
| Fetal sex | [Fetal_sex.R](vendor/NEWPAT/Fetal_sex/Fetal_sex.R) |

<a id="provenienza-e-identità"></a>

## Regression references

The routine combined DNP/SNP check runs the candidate on the [bundled synthetic trio](../examples/newpat-synthetic-trio.zip). It compares six caller tables against 18 expected locus-level rows derived from the read design. In the source repository, `tests/fixtures/synthetic-trio-v2/` contains the expected rows, the input digests and the derivation. The same check also runs five loci from two separate engine fixtures, including a DNP homozygous ALT call (`1/1`) and two SNP calls masked as `NA` by the Other-read threshold. Both sets of expectations can be checked using the candidate alone.

The full scientific qualification also compares the candidate with frozen scripts and tests additional model-specific cases. [CI evidence and reuse rules](../docs/CI_CD.md)

| Analysis | Reference used in full scientific qualification |
| --- | --- |
| DNPcall | Version `v0.8.5`, commit `eafadf7002a9c7d7c1b9af9ccafc47d698a059e5`, archived in `tests/reference_r/0.8.5`. |
| SNPcall | [Upstream SNPcall 2.0](https://github.com/lpistacchia/NEWPAT/tree/ce59f4beeeec710b1b42d425cb87d7aad729f71d/SNPcall), Git blob `7a2e01e94c9e278af52aa861646fec3b16df8b1c`. Local reference `tests/reference_r/2.0/SNPcall.R` has SHA-256 `855a96c897d1bcb8ce30b725baecfa739d01be323252da07554a63aa66965da4`. |
| Contamination, prenatal and postnatal CPI | [NEWPAT snapshot](https://github.com/lpistacchia/NEWPAT/tree/c753afc4be62dfc0b81b8cb683a6e850516f5ffd), frozen in `tests/reference_r/NEWPAT_20261126`, plus independent analytical expectations. The [20-marker prenatal examples](../tests/fixtures/prenatal_cpi/README.md) include expected results for both SNPs and DNPs. |

The [R package manifest](../docker/scientific-runtime/r-packages.tsv) pins dependencies for image construction. Each run records verified engine hashes separately from the client identity.

## DNPcall

Each panel row defines a chromosome, two adjacent positions and two-base REF/ALT alleles. The engine prepares a normalized panel, an ordered BAM list and read-only input mounts. Numbered aliases map to original files in the run metadata. R executes from the run root with `--out=output`. Summaries retain a data frame for a single genotype column. The UpSet plot requires at least two samples and is omitted in a single-sample run.

Acquisition reads the phase budget from `work/dnp-acquisition-budget.json`. The first caller reads each entire alignment to build a private BAI, CSI or CRAI. The index is reused across steps in the experiment. With multiple inputs, each DNP step runs a separate `samtools mpileup -l` task per sample and produces one seven-column file per sample. For a single scan, DNPcall and SNPcall can first use `samtools view -M -X -L` with that index to select the overlapping reads once, preserving alignment order. The [file-size guard](../docs/RESOURCES.md) limits the temporary BAM. If the selection fails, acquisition uses the original alignment. CPU, memory and the number of samples bound concurrency. Samples keep their order from the BAM list. An input without any reads on the selected loci produces an empty pileup.

With one coordinate-sorted BAM and multiple eligible chromosomes, the helper passes the original BAM and its experiment-specific index directly to `samtools mpileup -X -r`. No selected BAM or additional CSI is needed. Chromosome tasks for CRAM or low-level invocations without an experiment index still use an indexed selection. Every task retains the original BED, reference and scientific settings. The helper assembles their output in BAM dictionary order. A readable but outdated index can omit covered loci, so these tasks use only indexes generated from the current input. `work/dnp-pileup.json` records the access method, the admitted workers and the observed process count.

Large intermediates use the runtime's Linux scratch storage. The client manages run-volume cleanup. Successful completion removes the temporary BED and pileups and validates output tables. Each sample has an independent file index and block plan. Block reads group byte-contiguous requested rows and preserve order, repeats and gaps. The planner selects its byte target from the run budget and estimated work, preserving indivisible locus groups. Samples and blocks share one worker pool. Process RSS and whole-container peak memory are separate measures. [Performance diagnostics](../docs/PERFORMANCE.md)

## SNPcall

SNPcall 2.0 takes a panel and a pileup with reference, quality and QNAME fields. In BAM mode the engine creates three-base BED windows and calls samtools before R. When the budget and the data allow chromosome-level concurrency, SNPcall follows the same direct BAM access or indexed selection as DNPcall. The engine assembles the pileup in header order. For both callers, when samtools needs to track a template across a chromosome boundary to process overlapping reads consistently, the engine uses a single scan. On the direct BAM path this scan reads the original alignment in order. A failed partition or a pool that exceeds its memory allowance triggers a fresh sequential scan. A failed sequential scan stops execution. The default maximum depth is 2147483647 reads per position in each BAM. NewPat passes the equivalent `-d 0` to samtools. A four-column panel uses `chr,pos,ref,alt`. A three-column panel with `pos=chr:position` is normalized to the same format. Both accept positions from 2 through 2147483646 inclusive.

`output/SNPcall_output.txt` contains 17 base columns covering coordinates and alleles, REF/ALT/Other counts, total, REF fraction, `GL0`/`GL1`/`GL2`, `GT`, indel statistics and observed bases with counts. GL values are natural log likelihoods using central-base Phred scores for REF/ALT observations. The default Other fraction threshold of 0.1 makes `GT` missing at or above the threshold. Central indels are counted before filtering. A flanking indel can also exclude a read. The ratio is `N_REF / (N_REF + N_ALT)`.

DNPcall and SNPcall append the optional `read_identity` field to affected sample tables. Downstream calculations use the [explicit exclusion reason](../docs/INPUT_VALIDATION.md#how-unavailable-markers-affect-calculations) when the tables are reimported.

Each three-base window belongs to its own SNP before QNAME grouping. Positions shared by adjacent windows contribute to both. The scheduler retains complete SNP/QNAME groups and restores order before calculation. The [shared identity check](../src/newpat_scientific/read_identity.R) evaluates repeated and missing names within each SNP or DNP window before indel filtering. Misaligned observation fields stop the caller. See [input validation](../docs/INPUT_VALIDATION.md#read-identity-in-dnpcall-and-snpcall) for the decision rules and output record. Common aggregations and likelihood-group indices avoid redundant passes. Panel reading uses one thread.

Outputs include genotype and REF/ALT/Other plots, genotype tables and summaries with explicit missing values. Multiple samples also yield shared-coverage results. R phase duration and initial/final process memory are distinct from complete elapsed time and peak container memory.

## Contamination

This module accepts SNP coordinates (`chr,pos`) or DNP coordinates (`chr,pos1,pos2`) and a compatible panel. The Other filter uses `Other/(REF+ALT+Other)`. Per-site contamination is `unexpected/(REF+ALT)`. Genotype thresholds, the Other filter and zero inclusion are configurable. The summary reports `informative_sites`, arithmetic mean and standard deviation. With no informative sites the count is zero and estimates are `NA`.

## CPI coordinate matching

Both operational CPI scripts use the shared coordinate reader in [settings.R](../src/newpat_scientific/settings.R). The reader normalizes `pos`, or both `pos1` and `pos2`, in the population, panel and count tables before duplicate detection, allele checks and site selection. It keeps numeric coordinates for the joins and uses decimal digits for text lookup keys. An integral value such as `100000` therefore has the same identity whether R inferred integer or double storage. The reader rejects positions at or above 2⁵³ because distinct integer positions can round to the same double. Chromosome identifiers remain text.

The 16 December 2026 change concerns coordinate matching. The frozen upstream scripts, genotype thresholds, PI formulas and order of aggregation remain unchanged. The native regression in `tests/test_native_r_cpi_locus_scope.py` checks both marker types with mixed numeric representations, a genuinely absent paternal call and conflicting alleles.

## Prenatal CPI

Inputs are explicit maternal cfDNA–father pairs, compatible SNP/DNP population frequencies and optional panels. Shared samples are read once. The module computes curves over exact intervals. Select a minimum fetal-read count, a percentage of maternal REF + ALT reads, or both. When neither is specified, the minimum is two reads. With percentage alone, the curve starts at one read. Active filters are inclusive and the marker type determines the error constant. Missing ancillary metadata does not exclude sites with valid scientific fields. Each parent must meet the selected coverage and Other-read limits. An experimental option includes presumed homozygous fetal sites in the CPI and records their contribution separately. Fetal fraction uses putative heterozygous fetal sites. Outputs include the fraction, log CPI, threshold series, HOM site table and paginated PDFs.

## Postnatal CPI

Postnatal CPI takes mother–father–child trios and SNP/DNP frequencies. The module caches shared samples and schedules trios within the common budget. Optional minimum coverage applies to each trio member. Users can select any nonempty subset of the four compatible mother–child genotype combinations. Sites with an obligatory paternal allele use a transmission or mismatch weight divided by its population frequency. Heterozygous mother–child sites contribute 1/(f_REF + f_ALT). Each trio yields one CPI, its base-10 logarithm, and a table of sites with inclusion and exclusion details. With zero eligible sites both index fields are `NA`. [Postnatal settings and output](vendor/NEWPAT/CPI_postnatal/README.md)

## Fetal sex

The bundled R script is based on [NEWPAT revision dde1a75](https://github.com/lpistacchia/NEWPAT/tree/dde1a759e4b994a42ec9c9651f896394c546b109/Fetal_sex). All counts come from one maternal cfDNA sample. Each of the three regional tables can hold SNP or DNP counts. The adapter can also split a combined autosomal and X DNP table when the Y table contains SNPs. Both the adapter and the R reader check that REF and ALT differ ignoring case and contain only A/C/G/T, with one base per SNP allele or two per DNP allele. They reject duplicate regional coordinates. Use X and Y panels previously validated for specificity. The author describes the thresholds as preliminary.

**Native output.** With autosomal DNPs, X DNPs and Y SNPs, the R summary records F or M when the ratios meet one of the two patterns. Missing or discordant ratios give Undetermined. The other seven combinations yield counts and ratios with the native status `Not classified`.

**Desktop and PDF.** For new DNP/DNP/SNP and SNP/SNP/SNP experiments the client verifies the recorded site minima, autosomal fetal fraction and ratio thresholds. In the [two reference cases](../tests/fixtures/fetal_sex/README.md), the native ratios (1, 0, 0) and (0.125, 1.5, 12) yield F and M respectively. Both cases have too few informative autosomal and X sites for the default desktop thresholds. [How to compare the results](../docs/RUNS.md#fetal-sex-records)

## Configuration and verification

`newpat settings` lists parameter defaults, limits and model constants. `--scientific-config PATH` and `--set module.parameter=value` apply validated overrides. Each step records effective settings and code references. A missing estimate (`NA`) remains distinct from zero.

`scripts/verify_engine_package.py` exercises the installed image on synthetic inputs. Fixture descriptions include inputs, expectations and limitations for [DNPcall](../tests/fixtures/dnp_engine/README.md), [SNPcall](../tests/fixtures/snp_engine/README.md), [Contamination](../tests/fixtures/contamination/README.md), [CPI](../tests/fixtures/cpi/README.md), [CPI error constants](../tests/fixtures/cpi_engine/README.md), [postnatal CPI](../tests/fixtures/cpin/README.md) and [independent model checks](../docs/VALIDATION.md).

`scripts/verify_r_equivalence.py` compares the two callers with their frozen references in the same runtime. `scripts/verify_five_modules.py` checks CPI, postnatal CPI and Contamination against upstream and analytical expectations for both marker types. The checks include unrounded values, tables and plots. Changes to a scientific script require review of its provenance, manifest and relevant regressions. Package identity, fixture equivalence and expert assessment on independent data address separate questions.

The module guides under `vendor/` describe the bundled implementations and link to the original projects. Consult the [NewPat user guide](../docs/USER_GUIDE.md) for installation and file locations. [Third-party notices and licenses](../THIRD_PARTY_NOTICES.md)
