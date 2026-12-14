# NewPat 1.0.0

**Draft for review.** These notes describe the 1.0 development branch. The published installers still deliver [0.9.100](RELEASE_0.9.100.md). The working tree can report that same version during development. Identify a review build by its source commit and package checksum.

## Moving from 0.9.100

| If you use… | What to check in 1.0 |
| --- | --- |
| The guided demo | Save a fresh copy of the bundled examples in an empty location. The trio now uses `chr1` so all three sites are eligible for CPI. Keep the v2 alignments, reference, panels, frequencies and counts together. The separate timing workload is unchanged. |
| BAM or CRAM alignments | Select the exact reference used for your alignments. NewPat builds private alignment indexes and leaves adjacent indexes untouched. The desktop can prepare a local FASTA from gzip or a ZIP with one FASTA. The CLI takes an indexed sequence file. [Reference guide](GUI.md#choose-a-reference-genome) |
| Previously generated counts | Choose **New analysis from calling tables**. Check sample IDs, family roles and the sites selected for each calculation. The original counts remain available. **Run again** starts with all sites included. [Review loci](GUI.md#review-loci-after-calling) |
| Imported Contamination tables | Each SNP or DNP count table must contain both `REF` and `ALT`. If either column is missing, obtain a complete table from the original caller. The panel only selects sites. [Input requirements](INPUT_VALIDATION.md#file-requirements) |
| Saved results | Preserve the experiment folder and the installation's data directory. Some checks on reopening and PDF export require a separate receipt. A results ZIP alone does not include that receipt. [Run records](RUNS.md#manual-exclusions) |

## Reading the results

- **Prenatal and postnatal CPI** use autosomes 1–22. For a new calculation from alignments, supply autosomal calling panels for the family members. When reusing counts, inspect the recorded non-autosomal exclusions. The prenatal summary adds `Log10_CPI_medianFF` before display rounding. The earlier `CPI_medianFF` field keeps three decimals.
- **CPI interpretation** uses the verified settings saved with the run. By default, log₁₀(CPI) values exactly at −4 and +4 are inconclusive. For prenatal and postnatal CPI you can now choose exclusion at the negative lower limit and attribution at the positive upper limit independently. An older rounded summary can require a new run when the saved curve cannot resolve a boundary. [Reading results](GUI.md#read-the-result-summary)
- **Contamination** uses the selected family roles in each marker branch. Check the sample and number of informative sites alongside its mean. A sample with no informative sites has no estimate.
- **Fetal sex** in the desktop wizard uses DNP/DNP/SNP or SNP/SNP/SNP in autosomes/X/Y order. The default minimum counts after filtering are 30 informative autosomal sites, 10 informative X sites and 10 included Y sites. The median autosomal fetal fraction must reach 0.5% for DNP or 2% for SNP by default. Change these thresholds independently. They apply only to fetal sex. [Regional inputs](GUI.md#select-fetal-sex-inputs)
- **Interactive HTML** combines three prenatal curves and marks median fetal reads with a red vertical line. Only prenatal CPI supports interactive HTML export. For postnatal CPI the report shows the final log₁₀(CPI) and its interpretation per trio. The detailed PDF includes individual locus contributions.

## Running and reviewing experiments

The desktop includes panels for GRCh37 and GRCh38. Each regional list can be replaced independently. Bundled DNP population frequencies remain under review and require confirmation. Inspect rows highlighted in red to see the difference between the sum of the two allele frequencies and one. Choose **Review loci after calling** to pause and reopen a saved calculation. Exclusions apply to one pair or trio for CPI and to the chosen sample and analysis otherwise. The detailed report includes optional reasons.

The desktop and CLI coordinate CPU and memory across experiments. Automatic mode can use several workers within a module. Running DNPcall and SNPcall simultaneously in one experiment remains experimental. Check the [resource limits](RESOURCES.md) and [measured performance](PERFORMANCE.md) for the actual workload.

The archive distinguishes active, completed and interrupted experiments. [Recovery instructions](RUNS.md#inspect-an-incomplete-run) explain how to inspect a run before stopping it. For scripted work, [try the example with existing counts](USER_GUIDE.md#plan-an-analysis-with-the-example-tables). Named prenatal site selections now work in both marker branches of `workflow analyze`.

## Qualification still open

The [verification plan](ROADMAP.md#follow-up-verification) separates installed trials from scientific review. Outstanding work includes testing the final packages on target machines, measuring simultaneous callers there and validating representative datasets. The [acceptance record](INSTALLER_ACCEPTANCE.md#candidate-observations) records each outcome for the specific build. These notes confer no release approval.
