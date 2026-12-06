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

The routine combined DNP/SNP check runs the candidate on the [bundled synthetic trio](../examples/newpat-synthetic-trio.zip). It compares six caller tables against 18 expected locus-level rows derived from the read design. In the source repository, `tests/fixtures/synthetic-trio-v1/` contains the expected rows, the input digests and the derivation. The same check also runs five loci from two separate engine fixtures, including a DNP homozygous ALT call (`1/1`) and two SNP calls masked as `NA` by the Other-read threshold. Both sets of expectations can be checked using the candidate alone.

The full scientific qualification also compares the candidate with frozen scripts and tests additional model-specific cases. [CI evidence and reuse rules](../docs/CI_CD.md)

| Analysis | Reference used in full scientific qualification |
| --- | --- |
| DNPcall | Version `v0.8.5`, commit `eafadf7002a9c7d7c1b9af9ccafc47d698a059e5`, archived in `tests/reference_r/0.8.5`. |
| SNPcall | [Upstream SNPcall 2.0](https://github.com/lpistacchia/NEWPAT/tree/ce59f4beeeec710b1b42d425cb87d7aad729f71d/SNPcall), Git blob `7a2e01e94c9e278af52aa861646fec3b16df8b1c`. Local reference `tests/reference_r/2.0/SNPcall.R` has SHA-256 `855a96c897d1bcb8ce30b725baecfa739d01be323252da07554a63aa66965da4`. |
| Contamination, prenatal and postnatal CPI | [NEWPAT snapshot](https://github.com/lpistacchia/NEWPAT/tree/c753afc4be62dfc0b81b8cb683a6e850516f5ffd), frozen in `tests/reference_r/NEWPAT_20261126`, plus independent analytical expectations. The [20-marker prenatal examples](../tests/fixtures/prenatal_cpi/README.md) include expected results for both SNPs and DNPs. |

The [R package manifest](../docker/scientific-runtime/r-packages.tsv) pins dependencies for image construction. Each run records verified engine hashes separately from the client identity.

## DNPcall

Each panel row defines a chromosome, two adjacent positions and two-base REF/ALT alleles. The engine prepares a normalized panel, an ordered BAM list and read-only input mounts. Numbered aliases map to original files in the run metadata. R executes from the run root with `--out=output`. Summaries retain a data frame for a single genotype column. The UpSet plot requires at least two samples and is omitted in a single-sample run.

Acquisition reads the phase budget from `work/dnp-acquisition-budget.json`. In serial mode, `samtools mpileup -l` scans the original BAMs in sample order. When there are multiple eligible target chromosomes and the budget admits concurrent work, the helper first scans each original BAM with `samtools view -L`. This creates a temporary BAM of the alignments overlapping the panel and its own CSI index. Chromosome tasks use these private files with the original BED, reference and scientific settings. The helper joins their output in BAM dictionary order before R processes the pileup.

The source scan is necessary even when a BAI or CSI is present next to the original BAM. A readable index from an earlier version of the BAM can omit a covered locus. Parallel acquisition therefore incurs a sequential input pass and uses scratch space for the selected reads and their indexes. The original BAMs and their indexes remain read-only. CPU, memory and the number of eligible chromosomes bound the worker count. `work/dnp-pileup.json` records the access method, the admitted workers and the observed process count.

Large intermediates use the runtime's Linux scratch storage. The client manages run-volume cleanup. Successful completion removes the temporary BED and pileup and validates output tables. Block reads group byte-contiguous requested rows, preserving order, repeats and gaps. The global pileup index and column types apply across all blocks. The planner selects its byte target from the run budget and estimated work. Indivisible locus groups stay intact. Samples and blocks share one worker pool. Process RSS and whole-container peak memory are separate measures. [Performance diagnostics](../docs/PERFORMANCE.md)

## SNPcall

SNPcall 2.0 takes a panel and a pileup with reference, quality and QNAME fields. In BAM mode the engine creates three-base BED windows and calls samtools before R. When the budget and the data allow chromosome-level concurrency, the engine first scans the BAM and writes panel-overlapping alignments and a private CSI index to scratch. Workers read these targets and reassemble the pileup in header order. For both callers, when samtools needs to track a template across a chromosome boundary to process overlapping reads consistently, the engine uses a single scan. A failed partition or a pool that exceeds its memory allowance triggers a fresh sequential scan. A failed sequential scan stops execution. The default maximum depth is 2147483647 reads per position in each BAM. NewPat passes the equivalent `-d 0` to samtools 1.21. A four-column panel uses `chr,pos,ref,alt`. A three-column panel with `pos=chr:position` is normalized to the same format. Both accept positions from 2 through 2147483646 inclusive.

`output/SNPcall_output.txt` contains 17 columns covering coordinates and alleles, REF/ALT/Other counts, total, REF fraction, `GL0`/`GL1`/`GL2`, `GT`, indel statistics and observed bases with counts. GL values are natural log likelihoods using central-base Phred scores for REF/ALT observations. The default Other fraction threshold of 0.1 makes `GT` missing at or above the threshold. Central indels are counted before filtering. A flanking indel can also exclude a read. The ratio is `N_REF / (N_REF + N_ALT)`.

Each three-base window belongs to its own SNP before QNAME grouping. Positions shared by adjacent windows contribute to both. The scheduler retains complete SNP/QNAME groups and restores order before calculation. Tokenization has a compatibility path. Common aggregations and likelihood-group indices avoid redundant passes. Panel reading uses one thread.

Outputs include genotype and REF/ALT/Other plots, genotype tables and summaries with explicit missing values. Multiple samples also yield shared-coverage results. R phase duration and initial/final process memory are distinct from complete elapsed time and peak container memory.

## Contamination

This module accepts SNP coordinates (`chr,pos`) or DNP coordinates (`chr,pos1,pos2`) and a compatible panel. The Other filter uses `Other/(REF+ALT+Other)`. Per-site contamination is `unexpected/(REF+ALT)`. Genotype thresholds, the Other filter and zero inclusion are configurable. The summary reports `informative_sites`, arithmetic mean and standard deviation. With no informative sites the count is zero and estimates are `NA`.

## Prenatal CPI

Inputs are explicit maternal cfDNA–father pairs, compatible SNP/DNP population frequencies and optional panels. Shared samples are read once. The module computes curves over exact intervals. Select a minimum fetal-read count, a percentage of maternal REF + ALT reads, or both. When neither is specified, the minimum is two reads. With percentage alone, the curve starts at one read. Active filters are inclusive and the marker type determines the error constant. Missing ancillary metadata does not exclude sites with valid scientific fields. Each parent must meet the selected coverage and Other-read limits. An experimental option includes presumed homozygous fetal sites in the CPI and records their contribution separately. Fetal fraction uses putative heterozygous fetal sites. Outputs include the fraction, log CPI, threshold series, HOM site table and paginated PDFs.

## Postnatal CPI

Postnatal CPI takes mother–father–child trios and SNP/DNP frequencies. The module caches shared samples and schedules trios within the common budget. Optional minimum coverage applies to each trio member. Users can select any nonempty subset of the four compatible mother–child genotype combinations. Sites with an obligatory paternal allele use a transmission or mismatch weight divided by its population frequency. Heterozygous mother–child sites contribute 1/(f_REF + f_ALT). Each trio yields one CPI, its base-10 logarithm, and a table of sites with inclusion and exclusion details. With zero eligible sites both index fields are `NA`. [Postnatal settings and output](vendor/NEWPAT/CPI_postnatal/README.md)

## Fetal sex

The bundled R script is based on [NEWPAT revision dde1a75](https://github.com/lpistacchia/NEWPAT/tree/dde1a759e4b994a42ec9c9651f896394c546b109/Fetal_sex). All counts come from one maternal cfDNA sample. The adapter can split a combined DNP table by chromosome or read separate autosomal and X tables. It passes both regions and the separate Y SNP table to the R script. The reader retains literal identifiers and alleles, rejects duplicate regional coordinates and requires distinct single bases at Y loci. Use X and Y panels previously validated for specificity. For the two published examples the expected ratios (A, B, C) are (1, 0, 0) with outcome F and (0.125, 1.5, 12) with outcome M. Missing ratios or a combination outside both sets of thresholds gives Undetermined. The author describes the thresholds as preliminary.

## Configuration and verification

`newpat settings` lists parameter defaults, limits and model constants. `--scientific-config PATH` and `--set module.parameter=value` apply validated overrides. Each step records effective settings and code references. A missing estimate (`NA`) remains distinct from zero.

`scripts/verify_engine_package.py` exercises the installed image on synthetic inputs. Fixture descriptions include inputs, expectations and limitations for [DNPcall](../tests/fixtures/dnp_engine/README.md), [SNPcall](../tests/fixtures/snp_engine/README.md), [Contamination](../tests/fixtures/contamination/README.md), [CPI](../tests/fixtures/cpi/README.md), [CPI error constants](../tests/fixtures/cpi_engine/README.md), [postnatal CPI](../tests/fixtures/cpin/README.md) and [independent model checks](../docs/VALIDATION.md).

`scripts/verify_r_equivalence.py` compares the two callers with their frozen references in the same runtime. `scripts/verify_five_modules.py` checks CPI, postnatal CPI and Contamination against upstream and analytical expectations for both marker types. The checks include unrounded values, tables and plots. Changes to a scientific script require review of its provenance, manifest and relevant regressions. Package identity, fixture equivalence and expert assessment on independent data address separate questions.

The module guides under `vendor/` describe the bundled implementations and link to the original projects. Consult the [NewPat user guide](../docs/USER_GUIDE.md) for installation and file locations. [Third-party notices and licenses](../THIRD_PARTY_NOTICES.md)
