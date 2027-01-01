# Input and output validation

The desktop client, terminal menu and CLI use the same Python validation library. The engine repeats the relevant checks against the files visible in the container before invoking R. These checks establish that the files can be interpreted by the requested analysis. The analyst selects the appropriate genome assembly, samples, biological roles and population frequencies.

## Original files and working copies

The engine mounts original inputs read-only. Any normalization happens in the run or step's `work` directory and retains the link to the source. For example, an SNP allele supplied as `g` is written as `G`. Conflicting alleles at the same calling-panel coordinates stop the analysis. The engine preserves the reported counts and frequencies.

## File requirements

The desktop preview reports count table errors and invalid population frequencies in the selected interface language. Use the filename and row number, when supplied, to check the original table. For a duplicate maternal marker, compare both reported rows. A failed preview leaves the input files unchanged and creates no experiment.

Tables must use the documented delimiters and column layout. Text files use UTF-8. Required headers must be present and column names must be nonempty and unique. Each row must have the declared number of columns. CLI numeric parameters use a decimal point. CPI frequency files also accept a decimal comma as specified by the R input format. [User guide](USER_GUIDE.md)

| Input | Checks |
| --- | --- |
| DNPcall panel | Five space- or tab-separated fields, optional header `chr pos1 pos2 ref alt`. Adjacent positions starting at 2 or above and two distinct two-base A/C/G/T alleles. |
| SNPcall panel | Four tab-separated fields (`chr,pos,ref,alt`) or three (`pos,ref,alt` with `pos=chr:position`). Both layouts accept an optional header. Use positions 2 through 2147483646 inclusive, chromosome names without spaces or colons and distinct single-base A/C/G/T alleles. |
| SNPcall pileup | One sample per file with seven samtools fields (chromosome, positive position, reference, nonnegative depth, bases, qualities and QNAME) and optional trailing fields. Each position may occur only once per chromosome, including equivalent names such as `1` and `chr1`. All rows must use the same width. After the three common fields, a layout divisible into multiple equal sample groups of at least three fields is ambiguous and rejected. For example, 7, 8 and 10 columns are accepted, while 9 and 11 are ambiguous. An empty imported pileup is rejected. |
| Position panels for Contamination and CPI | Match the number of fields to the header on every row, including any annotation columns. In a headerless panel, supply the coordinates alone or add both alleles in REF, ALT order. Postnatal CPI also requires the alleles. |
| Contamination count tables | For standalone Contamination, avoid hidden filenames and the reserved stem `summary`. Each tab-separated table must contain `chr`, `pos` (SNP) or `pos1` and `pos2` (DNP), `REF`, `ALT`, `N_REF`, `N_ALT` and `N_Other`. Use unique loci, positive ordered positions and finite nonnegative integer counts. Each allele must contain one A/C/G/T base for SNP or two for DNP. `REF` and `ALT` must differ ignoring case. The panel selects sites and cannot supply missing alleles. |
| prenatal/postnatal CPI count tables | The same coordinates, alleles and counts as for Contamination, plus `total_count`. The total must be a nonnegative integer or a supported missing value at an uncovered site. The preview and R reader both preserve identifiers beginning with `#` as data. |
| prenatal/postnatal CPI frequencies | Marker type compatible with the count tables, unique loci, at least one data row, and finite `Ref_f.pop` and `Alt_f.pop` in (0, 1]. |
| Fetal sex | One maternal cfDNA sample. Each regional table needs `chr`, `pos` for SNP or `pos1,pos2` for DNP, `REF`, `ALT`, `N_REF`, `N_ALT`, `N_Other` and `total_count`. REF and ALT must differ ignoring case. Each allele must contain exactly one A/C/G/T base for SNP or two for DNP. Counts must be nonnegative integers. The total must cover their sum. Each region needs at least one locus. |

Calling panels accept either spelling of chromosomes 1–22, X and Y (for example `1` or `chr1`) when the match is unambiguous. NewPat normalizes allele case and keeps the first occurrence of an identical marker, recording `input.duplicate_marker`. Conflicting REF or ALT values at the same coordinates cause an error identifying the rows. Count tables and CPI frequencies still require unique loci.

For prenatal and postnatal CPI, a duplicate locus such as `1:100` and `chr1:100` within one count or frequency table is rejected even without a panel. NewPat aligns panel and frequency names with the counts in temporary files. If selected samples mix spellings for one autosome at distinct loci or across tables, NewPat uses the `chr` spelling for that autosome in the staged data. It copies unchanged count tables byte for byte and records the source and prepared checksums in `input-validation.json`. NewPat preserves allele and frequency values and keeps assembly-specific accessions distinct.

For either CPI, a population table can omit both allele columns. If it supplies them, include exactly one `REF` and one `ALT`. NewPat accepts mixed case in these two headers and in the bases. The alleles must be distinct A/C/G/T sequences of the marker length and agree in order with the selected samples and allele-bearing panels at shared coordinates. NewPat checks the available tables and panels in the preview and checks the actual counts before running each CPI. It normalizes header spelling in a working copy when needed. It never swaps frequencies. If the file contains only `Ref_f.pop` and `Alt_f.pop` beside the coordinates, confirm their orientation against the source before analysis.

In CPI count and frequency tables, equivalent positive integer positions such as `100000`, `100000.0` and `1e5` identify the same site. This applies to both positions of a DNP. The native reader requires positions below 2⁵³ to keep adjacent coordinates distinct. Use integer digits for panel positions.

Population frequencies and Contamination counts use tabs between columns. CPI also accepts space-separated count tables. If a family analysis shares a count table with Contamination, use tabs for that sample. The preview checks both formats for shared files. In a prenatal pair, only the paternal counts go to Contamination unless another selected analysis also sends the maternal sample there. Double quotes around a field are allowed. NewPat decodes these fields in a temporary copy before passing the table to R. Fields cannot contain embedded tabs, line breaks or NUL characters. In Contamination and both CPI workflows, `" chr2 "`, `"chr2"` and `chr2` identify the same chromosome. NewPat trims outer spaces from chromosome names in working copies and records both checksums for normalized tables.

Use ASCII digits without grouping separators for positions, counts and frequencies. For example, enter `20` instead of `2_0`. CPI frequency tables also support the decimal comma and scientific notation.

For BAM and CRAM, the engine checks the local reference FASTA, its indexes and the alignment dictionaries. Each target must be present at the matching length. CRAM requires the original reference for all its contigs. Available `@SQ M5` digests are checked against the local reference. A multi-sample DNP step also requires identical complete ordered alignment dictionaries. A valid target can have zero coverage. A missing target stops the analysis.

The desktop, CLI and engine check sequence names, lengths, byte offsets and line widths in the FAI against the FASTA. They also verify the GZI block offsets for BGZF files. Rebuild the indexes after changing the reference, including a change between LF and CRLF line endings. During one Linux engine run, callers share the verification only while the reference and every index remain unchanged.

The desktop checks the layout when it registers a reference or previews an unregistered FASTA. For a registered reference, each preview reads the complete FASTA and its indexes and compares their SHA-256 digests with those recorded in the catalog at validation. Older entries without a layout check still require that check. Before starting a reviewed analysis, the desktop compares the full digests again with those from the preview. The engine verifies the layout independently.

Each experiment builds its own private alignment indexes from the input files. The callers ignore adjacent indexes when selecting reads. A later step can share an index only within the same experiment and for the same input identity. Reference, header and panel checks still apply.

For [IGV](GUI.md#inspect-alignments-in-igv), NewPat prepares a separate CRAI for a coordinate-sorted CRAM. Imported pileup validation checks file structure. It cannot reconstruct acquisition settings or validate the full encoded base grammar. An empty panel or frequency table is invalid. A header-only count table can represent a case with no sites in some analyses. Fetal sex requires rows for every region.

For [fetal sex](GUI.md#select-fetal-sex-inputs), select DNP/DNP/SNP or SNP/SNP/SNP in autosomes/X/Y order in the desktop. A combined DNP input must include both autosomes and X and is paired with Y SNP counts. The workflow trims outer spaces from chromosome names before selecting regions from registered samples and writes the reviewed names to working copies. For standalone tables, supply chromosome names without padding. A Y locus with zero coverage differs from a missing Y region. When preparing DNP caller output with zero reads and an `NA` total, the workflow writes zero to the working copy and records `fetal_sex.no_retained_reads`. If manual exclusions remove the last locus of a required region, adjust the selection or continue with the other analyses without calculating fetal sex.

When choosing a human reference, use the FASTA used for alignment and panels in the same coordinate system. The optional downloads are the UCSC hg19 and hg38 FASTAs. A BAM aligned to another distribution of GRCh37 or GRCh38 can have different contig names or sequences. Selecting an assembly in the catalog leaves the input coordinates unchanged. The synthetic trio includes its own reference. [Reference selection and import](GUI.md#choose-a-reference-genome)

Prenatal and postnatal CPI distinguish physical files, including aliases and hard links. Plans use explicit sample IDs. Standalone family IDs are local to each role. A postnatal CPI selection such as `A:A:A` therefore requires three distinct files.

Contamination computes the REF fraction from `N_REF` and `N_ALT`. A supplied numeric `ratio_REF_ALT` must be finite and within [0, 1]. A discrepancy from the count-derived value generates a warning. Sites with neither REF nor ALT reads are excluded. Prenatal and postnatal CPI require positive frequencies and a `total_count` equal to `N_REF + N_ALT + N_Other`. They accept an `NA` total at a locus where all counts are zero. For Contamination a discordant total produces a warning. A REF/ALT population-frequency sum that differs from one by more than the absolute tolerance of `1e-6` generates a warning. The review and validation use the supplied decimals for both the range and the sum. A deviation of exactly `0.000001` is within tolerance. The frequencies retain their supplied values.

The [desktop DNP frequency review](GUI.md#choose-bundled-panels) shows every nonzero deviation from one, including differences within the warning tolerance. The signed difference is `REF + ALT − 1` for the two population frequencies. This value and the proportion of Other reads in an individual sample are separate checks.

`work/input-validation.json` records warnings, normalizations and checksums of the original and normalized panels. In a plan, each step owns its `work` directory. Warnings also appear in the log. Errors identify the file and, where possible, the row or column. After correcting an input, start a new run so the failed run remains available.

Prenatal CPI panel names are text identifiers. Commas, equal signs, double quotes and control characters are reserved. Both CPI modules match chromosome aliases such as `2` and `chr2` between panels and frequencies even when no corresponding count row survives. Missing required frequency rows still fail validation.

## Output checks and numerical quality

Standalone analyses and plans verify expected files, schemas, sample correspondence and applicable scientific settings before reporting success. Distinguish expected missing values from numerical problems.

| Condition | Handling |
| --- | --- |
| An estimate is `NA` with no informative sites, or standard deviation is `NA` with one site | Expected in these cases. |
| Contamination | Per-site fractions must be finite and in [0, 1]. The count, arithmetic mean and sample standard deviation must agree with the site table for each sample. Require `NA` when the mean or standard deviation is undefined. |
| Prenatal and postnatal CPI | Require unique, valid autosomal coordinates within each site table. Prenatal HET read counts must reproduce the number of contributing sites at each curve threshold. |
| Prenatal CPI at an Other fraction limit of 1 | If a shared paternal site has only Other reads, R can report a missing candidate count. NewPat reconciles that count from the filtered shared coordinates only when the maternal count agrees and the zero denominator is confirmed. The site remains unassigned. The native summary is preserved in the step’s work directory when corrected. |
| DNP read name repeated at a single pileup position | `output.repeated_qname` identifies the sample and number of affected rows. Check the warning before interpreting counts, genotypes or dependent results. |
| Unexpected missing estimate in other modules | `output.missing_estimate` warning. |
| Nonfinite estimates in other modules, including with zero sites | `output.nonfinite` warning. |
| Blank or nonnumeric text in a required numeric field | Output validation error. |
| Fetal sex | Check one summary row for the maternal sample, the three site tables, the marker-dependent status and the recorded settings. The counts of total, covered and included Y sites must match the site table and the recorded zero-coverage policy. [Result formats](RUNS.md#fetal-sex-records) |
| SNP log likelihoods | Phred zero can yield `-Inf` from `log(0)`. `NaN` and `+Inf` are rejected in GL columns. |

SNPcall retains textual contig identifiers, so `01` and `1` identify distinct contigs. Counts and coordinates must match the panel. Valid genotype values are `0/0`, `0/1`, `1/1` or `NA`. The DNP genotype summary must agree with the individual tables on samples, loci, alleles and calls. Quality warnings preserve the original values from R. A Contamination estimate does not trigger an extra CPI filter.

Each module must write `output/scientific-settings.json` with the requested values and distributed registry. Missing/extra parameters, type errors or mismatches prevent successful completion. The prenatal summary records the marker, active fetal-read thresholds and error constant. The postnatal summary records the marker, minimum coverage, enabled genotype combinations and mismatch probability. Standalone analyses write `work/scientific-validation.json`. Plan steps record `artifacts.quality_warnings` in `workflow-state.json`.

[Scientific catalog](SCIENTIFIC_CATALOG.md) · [Runs and results](RUNS.md) · [Domain validation worksheet](VALIDATION.md)

### DNP read identity under review (CON-16)

A read normally spans multiple positions. The warning concerns a name
appearing more than once **at the same position in one sample**. The DNP
compatibility path keeps that sample together. Independent samples can
still be partitioned. The warning neither filters observations nor changes
the calling threshold. No read names are included in the warning.

The synthetic regression in `tests/test_native_r_qname.py` holds the BAM
and the original site's pileup rows fixed. Adding a neighboring site can
change the number of counted observations. At the default threshold the
fixture moves from one Other observation in ten (`NA`) to one in eleven
(`0/0`). With distinct names the original site's result is unchanged.
This test records the historical discrepancy.

#### Experiment on selective exclusion

`tests/test_native_r_qname_evidence.py` uses synthetic BAMs and the native
callers. It requests flag mask `3844`, overlap removal and minimum base
quality 13 for both workflows. These are experimental settings. The test
does not change the application defaults or introduce a read filter.

For one repeated name, a complete record plus a partial record can produce
exactly the same seven-column pileup as two complementary partial records.
The test compares the pileup bytes before running controls in which the
record identities are distinct. Only the complete record can contribute.
The design crosses six count mixtures with each position in a three-base
SNP or four-base DNP window, including both flanks.

| Comparison with omitting the named records | SNP | DNP |
| --- | ---: | ---: |
| Genotype changes when one complete record contributes | 15 of 18 | 20 of 24 |
| Count changes when one complete record contributes | 18 of 18 | 24 of 24 |
| Identical result fields when a required position is absent for that name | 18 of 18 | 24 of 24 |

The cases deliberately exercise boundaries. The counts above do not estimate
frequency in field data. At one locus, losing a single ALT changes 92 REF
and 8 ALT (`0/1`) to 92 REF and 7 ALT (`0/0`). In another, the genotype stays
`0/1` while the counts change. A control on adjacent targets shows why any
exclusion must be local to a sample and a marker window.

The agreed policy for implementation is to mark an unresolved marker
`NA`, report the reason and exclude its evidence from dependent analyses
for that sample. Other markers remain eligible. Changing only the GT field
leaves counts available to those analyses. A separate reason must distinguish
this case from existing missing genotypes. A repeated name with at least one
required position absent is a candidate for local exclusion under the
complete-window rule. The experiment covers simple aligned bases, without
insertions or deletions. It cannot validate general removal by read name.
