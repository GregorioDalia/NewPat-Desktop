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

By default each experiment builds its own private alignment indexes from the original files. The callers ignore adjacent indexes unless you explicitly select a BAI for a BAM. A selected BAI must pass a [whole-file check](RESOURCES.md#lifetime-of-private-alignment-indexes) before any coverage estimate or calling step. A missing, changed or unverifiable BAI stops the analysis. A later step can share an index only within the same experiment and for the same input identity. Reference, header and panel checks still apply.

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
| DNP or SNP read identity | `output.read_identity` reports unavailable markers per sample, the subset with missing names and the other markers where incomplete groups were omitted. Historical runs may have only a DNP row count (`output.repeated_qname`). |
| Unexpected missing estimate in other modules | `output.missing_estimate` warning. |
| Nonfinite estimates in other modules, including with zero sites | `output.nonfinite` warning. |
| Blank or nonnumeric text in a required numeric field | Output validation error. |
| Fetal sex | Check one summary row for the maternal sample, the three site tables, the marker-dependent status and the recorded settings. The counts of total, covered and included Y sites must match the site table and the recorded zero-coverage policy. [Result formats](RUNS.md#fetal-sex-records) |
| SNP log likelihoods | Phred zero can yield `-Inf` from `log(0)`. `NaN` and `+Inf` are rejected in GL columns. |

SNPcall retains textual contig identifiers, so `01` and `1` identify distinct contigs. Counts and coordinates must match the panel. Valid genotype values are `0/0`, `0/1`, `1/1` or `NA`. The DNP genotype summary must agree with the individual tables on samples, loci, alleles and calls. Quality warnings preserve the original values from R. A Contamination estimate does not trigger an extra CPI filter.

Each module must write `output/scientific-settings.json` with the requested values and distributed registry. Missing/extra parameters, type errors or mismatches prevent successful completion. The prenatal summary records the marker, active fetal-read thresholds and error constant. The postnatal summary records the marker, minimum coverage, enabled genotype combinations and mismatch probability. Standalone analyses write `work/scientific-validation.json`. Plan steps record `artifacts.quality_warnings` in `workflow-state.json`.

[Scientific catalog](SCIENTIFIC_CATALOG.md) · [Runs and results](RUNS.md) · [Domain validation worksheet](VALIDATION.md)

### Read identity in DNPcall and SNPcall

For new BAM or CRAM analyses both callers explicitly request `--ff 3844`.
This excludes unmapped, secondary, quality-failed, duplicate and supplementary
alignments. Saved explicit masks such as `1796` retain their value. Both
callers require overlap correction and a positive base-quality threshold
(default 13) when generating the pileup. These settings cannot reconstruct
observations that were removed before a pileup was imported.

The same name at successive positions is normal. A collision requires a name
to occur more than once at a **single position in a sample**. Each affected
marker is evaluated independently, including its flanking bases. If that
name misses a required position, omit the incomplete group only in this
window. If it covers the window, the marker is unavailable for that sample.
A missing name (`*` in column seven) at positive depth in generated data
also makes the marker unavailable. A zero-depth row has no observations.

For imported SNP pileups, repeated valid names receive the same local
treatment. A missing identifier, incorrect number of observations, qualities
or names, duplicate position or truncated row is an input error. Supply
compact indel annotations (signed lengths, without the inserted or deleted
sequence, using `--no-output-ins --no-output-del`). Read start and end marks
are accepted. A deletion placeholder in the bases column at positive depth
is a real observation.

When there are decisions, `output/read_identity.tsv` records the sample
alias, chromosome, marker endpoints (identical for SNP), affected position,
reason (`repeated_qname` or `missing_qname`) and action (`exclude_group` or
`exclude_marker`). Repeated identical decisions at a position are recorded
once. The file contains no read names. The output validator checks each
decision against the sample and panel, records the file digest and requires
`GT=NA` and zero allele counts for unavailable markers. Use the explicit
reason to distinguish these rows from ordinary missing genotypes.

DNPcall and SNPcall append a final `read_identity` column only to individual
count tables with decisions. Each value is `NA` or one or more
`position:reason:action` entries separated by `|`. For example,
`49:repeated_qname:exclude_group|50:missing_qname:exclude_marker` identifies
two decisions in the same window. The marker exclusion takes precedence.
NewPat checks the column against the caller's decision file. On import it
checks positions, actions, reasons and consistency with the counts. Keep
the column when moving a table to another analysis. Older tables without
this evidence still work, but a missing annotation cannot be recovered
from a missing genotype or from zero counts.

### How unavailable markers affect calculations

A group omission alone leaves the marker eligible under the usual filters.
A marker exclusion has the same numerical effect as omitting that site
from the following calculations.

| Analysis | Scope of the omission |
| --- | --- |
| Contamination | Only the affected sample. Omit the site from the informative count, mean and sample standard deviation, even if zero fractions are included. |
| Prenatal CPI | The affected pair if either member is affected. Omit the site before estimating the fetal fraction and computing the curve. Evaluate other pairs separately. |
| Postnatal CPI | The affected trio if any member is affected. Evaluate other trios separately, including those sharing a parent. |
| Fetal sex | The affected sample and region. Omit the site from sums and denominators even when zero-coverage Y sites are included. |

A count of eligible sites can be zero. Undefined estimates are `NA`.
For fetal sex, a region left without usable evidence by these exclusions
has no estimate. An ordinary uncovered Y site remains subject to the
zero-coverage setting. For annotated DNPcall tables, a genuinely uncovered
row with `GT=NA`, three zero allele counts and `total_count=NA` receives
the existing no-retained-reads warning and a total of zero in the private
fetal sex working copy. That conversion never applies to excluded markers.

The downstream decision file uses the sample identifier of the analysis.
Manual review is recorded separately. If a reviewed site also has an
identity decision, both reasons remain available and the site is omitted
only once.

The adjacent DNP regression in `tests/test_native_r_qname.py` keeps the
original site's pileup fixed. Historically adding a neighbor changed one
Other observation in ten (`NA`) to one in eleven (`0/0`). With independent
windows the original site has eight REF and one Other (`NA`) in both cases.
A repeated name alone no longer forces an entire sample into one DNP block.

#### Experiment on selective exclusion

`tests/test_native_r_qname_evidence.py` uses synthetic BAMs and the native
callers. It requests flag mask `3844`, overlap removal and minimum base
quality 13 for both workflows. The explicit test settings match the new
acquisition defaults.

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

The experiment covers simple aligned bases, without insertions or deletions.
It cannot validate general removal by read name.

#### Limits of local exclusion (CON-16 A)

The decision unit is **one sample, one marker window, one observed name**.
A complete window includes the two flanks and the one SNP or two DNP bases.
For a well-formed pileup with usable names, consider the set of positions
at which each repeated name occurs after acquisition filters.

* If the set lacks even one required coordinate, no assignment of those
  observations to individual records can span the window. All observations
  for that name can be ignored **in that window only** under the current
  complete-window rule. Count distinct coordinates, including actual deletion
  observations. An excess of observations elsewhere cannot fill a gap.
* If the name occurs at every required coordinate, the pileup alone can hide a
  complete record. Do not select a copy by order or quality or discard the group
  on the assumption that it cannot contribute. An unresolved collision makes
  the marker unavailable for that sample, even if other reads look usable.
* Evaluate different names separately. A gap for one name cannot resolve
  another name. Normal use of the same name at successive coordinates does
  not by itself establish a collision. A pileup cannot certify the original
  record identities when they were lost upstream.

For example, even full coverage with one observation per position cannot
distinguish a continuous record from disjoint fragments carrying the same
valid name. The rule detects observable ambiguity in the supplied pileup.

##### Evidence from synthetic controls

The window experiment in `tests/test_native_r_qname_windows.py` uses one
complete REF and two unpaired ALT records. Each position of each ALT is
at Q12 or Q13 with a Q13 cut, giving four ordered choices per position.
BAQ is disabled to keep the scores exact. A separate control uses Q14.
The earlier experiment retains BAQ. Both use mask 3844 and overlap
removal. The native callers receive the distinct-name BAM. Renaming only
the identifiers in their pileup must reproduce every row from a second
BAM with collapsed names. The production callers also run directly on
that second BAM. The test derives decisions from raw positions and names
independently of R, and compares the resulting calls and reported events.
For SNP it replays the named rows in import mode with a reversed panel.

| Ordered support patterns | SNP | DNP |
|---|---:|---:|
| All patterns | 64 | 256 |
| Same name repeated at a position | 37 | 175 |
| Of those, at least one required coordinate missing | 18 | 110 |
| Of those, all coordinates present | 19 | 65 |

Of the 108 patterns without a same-position collision, 6 SNP and 14 DNP
patterns assign complementary fragments to the same valid name with exactly
one observation at every position. They yield the same visible evidence as a
spanning record. The production check compares them with that control. This
is a limit of the seven-column input, not a way to verify the identity of
the original records. An unavailable name (`*`) is distinguishable and is
never combined this way.

In all 128 collisions with a gap, every output field except site identifiers
matched the control without the two records. All 84 fully covered collisions
made the corresponding marker unavailable. Among fully covered collisions,
3 SNP and 10 DNP **distinct pileup patterns** each admitted both zero and one
complete ALT, giving different genotypes. The 13 classes describe
indistinguishable inputs. For example, SNP supports `111` and `010` give
the same multiplicities (1, 2, 1) as `110` and `011`. Only the first pair has
a full ALT. The matrix exhausts this two-record model only. It provides no
estimate of how often real samples contain such records.

Additional controls cover two simultaneous names, three copies at one position
and two adjacent targets sharing a repeated coordinate. Removing the name
globally would lose one ALT at the second target. The 28 one-base insertion
and deletion cases cover every anchor, with and without a gap. All 14 with a
gap reproduced the indel control exactly. For a complete record, an event
on a flank can affect the denominator of the indel fraction even when allele
counts and GT agree. A deletion anchored on the left flank can reach a central
base. Treat a deletion placeholder in the bases column at positive depth as an
observation when deciding whether the window has a gap.

##### Regression controls for missing names and zero depth

Local Linux checks on the caller code at `aac359a` with samtools 1.25 and
R 4.5.0 reproduced the following issues with BAQ enabled under both 1796
and 3844. A separate acquisition control showed one observation for the
overlapping pair with either mask. Changing the mask removed the supplementary
alignment from the primary/supplementary pair. Both primaries with a shared
name survived in the deliberately duplicated case. Neither mask resolves the
two issues below.

1. **Unavailable name at positive depth.** A literal `*` in column seven
   supplies no identity. With one REF, let one anonymous record supply only
   the left flank and another supply the remainder. The pileup contains just
   one `*` name per row. Both BAM workflows joined the partial records into
   a spurious ALT (GT `0/1` instead of `0/0` with distinct names). The
   anonymous pileup is also consistent with one complete ALT. A test for
   duplicate names within a row alone misses this case. Imported SNP pileups
   already reject missing identifiers. Never use an unavailable name as a
   grouping key or as evidence for safe omission.
2. **Depth zero.** Rows with depth zero and three `*` placeholders contain
   no observations. When all four DNP positions were filtered to zero, DNP
   reported one discarded indel and a fraction of 1. The uncovered control
   reported both as `NA`. Allele counts and GT agreed. SNP matched the
   uncovered control on every non-coordinate field. Exclude depth-zero placeholders
   before grouping. Retain the distinct meaning of a deletion at positive depth.

The SNP import checks in `tests/test_snp_engine.py` distinguish a final-flank
collision from missing names, inconsistent cardinalities, duplicated rows and
truncation under LF, CRLF and no final newline. Valid collisions reach the caller. Structural errors stop preparation.
Reimporting the intact distinct-name SNP rows without a final newline and
with a higher acquisition threshold reproduced the full table. The
DNP reader checks in `tests/test_native_r_dnp_reader.py` verify that a last
row with repeated names survives the block reader fallback, and reject a
missing final field. A newly generated chromosome fragment must end on a
complete line before the engine can append another fragment. A changed
file, a missing sample or an incomplete map transfer stops processing.
An unsupported but complete row restarts the independent reader for that
sample. These checks do not validate arbitrary pileup grammars.
