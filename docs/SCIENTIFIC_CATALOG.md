# Scientific parameter catalog

The catalog documents public arguments, calculation rules and input preparation for the six R programs distributed with NewPat. It is available in English and Italian without starting the scientific runtime or opening samples. In the terminal menu, choose **7 → 6** (Help and information → Scientific catalog), then a module and section. **L — Language** changes the language of the catalog view.

```sh
newpat parameters cpi --lang en
newpat parameters dnp-call --section rules --lang en
newpat parameters snp-call --section preparation --lang en
newpat parameters fetal-sex --section preparation --lang en
newpat parameters --json
```

In a source checkout use `python -m newpat`. The packaged Windows wrapper and macOS command launcher accept the same arguments. JSON includes both languages. The `--lang` and `--section` options control text display. [Platform launchers](USER_GUIDE.md)

## Reading an entry

| Section | What it describes |
| --- | --- |
| Public R arguments | Required and optional arguments, native defaults and mappings to CLI and engine request fields. |
| Internal R rules | Formulae, filters, format assumptions and presentation rules. |
| Input preparation | Adapter transformations, their scope and relevant dependency defaults. |

A **direct** mapping passes the native meaning through. An **adapted** mapping prepares the representation required by R, such as a CPI sample directory. NewPat **manages** destinations when it assigns fixed names and paths within a run.

For an actual run, consult its `run.json` and `work/effective-scientific-settings.json`. The catalog distinguishes R defaults from client defaults. Imported pileups may have been produced with unknown acquisition settings. CPI panels called *cutoffs* select coordinates by membership. Their names do not impose numerical thresholds on samples.

`newpat settings` lists configurable parameters, ranges, model constants and cross-parameter constraints. Global options `--scientific-config PATH` and `--set module.parameter=value` apply validated overrides. [User guide](USER_GUIDE.md)

Global scheduling options precede the analysis command. `--execution-mode auto` lets the run's resource budget and work determine concurrency. `--execution-mode serial` runs one compute process at a time. `--max-workers` caps the automatic pool. Nested pools remain serial. DNP accepts `--parallel` for CLI compatibility. The global policy controls the actual number of workers.

DNP defaults are `--dnp-block-mib 32` and `--dnp-block-loci 64`. These targets describe raw input and loci per block. An indivisible group can exceed them. R memory depends on the expanded observations. Samples and blocks share a task queue. `work/dnp-blocks.json` records the resulting blocks and workers. The [input and output checks](INPUT_VALIDATION.md) describe preparatory validation separately from the scientific rules.

## Reading the desktop results

DNPcall and SNPcall count REF, ALT and other reads and assign a genotype at each locus. A genotype of `0/0` means two reference alleles. A genotype of `NA` means the caller could not assign a genotype there. The genotype alone gives no paternity classification.

| Desktop result | How to read it |
| --- | --- |
| Contamination | The results table stores the mean across informative sites as a proportion. The desktop displays it as a percentage (for example, `0.04` appears as `4%`). Read it together with the informative site count. With no informative sites the estimate is `NA`. An estimated zero with informative sites is a possible numerical result. |
| Prenatal CPI | For the selected pair and panel, `Log10_CPI_medianFF` records the log₁₀(CPI) at the rounded median fetal read threshold before display rounding. The earlier `CPI_medianFF` field retains three decimals. The desktop and PDF use the same verified thresholds. At default settings both −4 and +4 belong to the inconclusive range. |
| Postnatal CPI | One result per trio. Read the CPI together with its base-10 logarithm, contributing site count and selected mother–child genotype combinations. The site table records each PI and the reasons for exclusion. As for prenatal CPI, the [inconclusive interval](GUI.md#read-the-result-summary) includes both limits by default. Each endpoint can be configured independently. A trio with no eligible sites has no calculable index. |
| Fetal sex | For new DNP/DNP/SNP and SNP/SNP/SNP experiments, the desktop compares the filtered site counts with `min_autosomal_sites` (30), `min_x_sites` (10) and `min_y_sites` (10). The Y count is `N_Y_sites_used`, including any retained zero-coverage sites. The [same five threshold settings](USER_GUIDE.md#fetal-sex-from-maternal-cfdna) apply to both patterns. The autosomal median of `200 × fetal_reads / (N_REF + N_ALT)` must reach `min_dnp_fraction_percent` (0.5%) or `min_snp_fraction_percent` (2%), according to the autosomal marker. These settings affect only the desktop sex assessment. The [engine fields](RUNS.md#fetal-sex-records) retain the original classification. |

Both CPI analyses use only primary autosomes 1–22. Use autosomal calling and selection panels in a new family workflow. For imported counts, check excluded loci separately. Prenatal CPI lists ineligible coordinates in `CPI_excluded_non_autosomal.tsv` and the X subset in `CPI_excluded_X.tsv` when present. The prenatal HET site table gives the fetal read count at each locus so you can identify the sites contributing at a given threshold. The postnatal site table marks X with `excluded_chromosome_X` and other ineligible contigs with `excluded_non_autosomal`. The original calling tables retain all loci for other analyses.

**Population allele frequencies** are supplied in a per-locus input table for each CPI marker type. `Ref_f.pop` and `Alt_f.pop` give the REF and ALT frequencies in the selected population. The catalog entry `(0, 1]` documents the allowed values. Each must be finite, greater than zero and at most one. At loci with an obligatory paternal allele, its frequency is the denominator of the site paternity index. For a heterozygous mother and heterozygous child in postnatal CPI, the denominator is the sum of the two frequencies. A zero frequency would make that division undefined. The frequencies in the demo were assigned for its simulated loci. For an analysis, record the population table and its source. [CPI input checks](INPUT_VALIDATION.md#file-requirements)

**Frequency checks and CPI decisions.** The original population values remain unchanged. For DNP, the engine records every contributing locus with a nonzero signed difference `Ref_f.pop + Alt_f.pop − 1` per pair and panel or trio. For prenatal results, the table identifies the contributors at the median. For postnatal results, the engine verifies the position relative to the decision limits and zero from the original decimal factors. The [output fields](USER_GUIDE.md#configure-cpi-interpretation) preserve the R logarithm when this verification changes the position.

**Manual exclusions** are applied before the selected calculation. For a CPI, each selected locus is removed wherever present in the pair or trio, including the maternal sample. Other families retain the original counts, even when they share a relative. For Contamination and Fetal Sex a selection applies to one sample in that analysis. Check the [saved exclusions](RUNS.md#manual-exclusions) separately from the eligibility rules in the per-site results.

## Provenance

Each run records the effective settings in `scientific-settings.json`. R writes numeric values with up to 17 digits to preserve their value when read back. Compare the stored values before rounding for display.

Every module entry identifies the R source path, SHA-256 and reviewed line ranges across the script. Preparation entries identify adapter sources and their hashes. CI checks both sets of references in the checkout, including the Dockerfile that pins samtools. The engine rechecks available embedded sources in the installed image. Client-only and build-only files are checked during CI.

The client ships a local catalog. To query the copy packaged with the engine, run the following inside the scientific image.

```sh
python3 /opt/newpat/engine/main.py catalog cpi --json
```

The engine identity includes catalog and plan-validator hashes. These identify the reviewed files. Numerical tests and domain validation address correctness. The [workflow contract](WORKFLOW_CONTRACT.md) explains typed links between analyses and the distinction between plan validation and execution.
