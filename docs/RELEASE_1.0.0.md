# NewPat 1.0.0

**Test candidate.** The client and package identify this version as 1.0.0. [0.9.100](RELEASE_0.9.100.md) remains the published version. [Identify the candidate](DISTRIBUTION.md#identify-an-installed-build) by source commit and package checksum.

In 1.0 you can pause after DNPcall or SNPcall, review individual sites and use the same counts for different analyses. Each calculation records its own sample roles, exclusions and settings. The desktop supports both GRCh37 and GRCh38, shows how the resources were allocated and checks archived results again before preparing a report.

## Moving from 0.9.100

| If you use… | What to check in 1.0 |
| --- | --- |
| The guided demo | Save `synthetic-trio-v2` in a fresh folder. Keep its alignments, reference, panels, frequencies and counts together. All three sites on its synthetic `chr1` are eligible for CPI. The separate timing workload is unchanged. [Check the examples](README.md#check-the-examples-in-10) |
| BAM or CRAM alignments | Select the exact reference used for your alignments. By default NewPat builds private alignment indexes and leaves adjacent indexes untouched. For each BAM, you can [save a copy or select a BAI for verification](GUI.md#choose-how-to-index-each-bam). The desktop can prepare a local FASTA from gzip or a ZIP with one FASTA. The CLI takes an indexed sequence file. [Reference guide](GUI.md#choose-a-reference-genome) |
| Previously generated counts | Choose **New analysis from calling tables**. Check sample IDs, family roles and the sites selected for each calculation. The original counts remain available. **Run again** starts with all sites included. [Review loci](GUI.md#review-loci-after-calling) |
| Imported Contamination tables | Each SNP or DNP count table must contain both `REF` and `ALT`. If either column is missing, obtain a complete table from the original caller. The panel only selects sites. [Input requirements](INPUT_VALIDATION.md#file-requirements) |
| Saved results | Preserve the experiment folder, original inputs and installation data directory. New experiments keep a separate integrity receipt outside the results ZIP. [Backup and reopening](RUNS.md#back-up-and-reopen-an-experiment) |
| macOS Terminal | Pass absolute paths to the installed launcher. The [example command](USER_GUIDE.md#plan-an-analysis-with-the-example-tables) expands paths before the launcher changes directory. |

## Reading the results

- **Prenatal and postnatal CPI** use autosomes 1–22. For a new calculation from alignments, supply autosomal calling panels for the family members. When reusing counts, inspect the recorded non-autosomal exclusions. The prenatal summary adds `Log10_CPI_medianFF` before display rounding. The earlier `CPI_medianFF` field keeps three decimals.
- **CPI interpretation** uses the verified settings saved with the run. By default, log₁₀(CPI) values exactly at −4 and +4 are inconclusive. For prenatal and postnatal CPI you can now choose exclusion at the negative lower limit and attribution at the positive upper limit independently. An older rounded summary can require a new run when the saved curve cannot resolve a boundary. [Reading results](GUI.md#read-the-result-summary)
- **Postnatal thresholds** follow the selected rule for an exact product at a limit even if summing logarithms introduces a tiny numerical difference. Near values on either side retain their own classification. Existing archives keep their original interpretation.
- **DNP frequency reporting** identifies deviations from REF + ALT = 1 among contributing sites for each CPI result. The short PDF reports the count and the detailed PDF lists the positions and signed deviations. Prenatal results distinguish sites used at the median from those used only at other thresholds.
- **Contamination** uses the selected family roles in each marker branch. Check the sample and number of informative sites alongside its mean. A sample with no informative sites has no estimate.
- **Fetal sex** in the desktop wizard uses DNP/DNP/SNP or SNP/SNP/SNP in autosomes/X/Y order. The default minimum counts after filtering are 30 informative autosomal sites, 10 informative X sites and 10 included Y sites. The median autosomal fetal fraction must reach 0.5% for DNP or 2% for SNP by default. Change these thresholds independently. They apply only to fetal sex. [Regional inputs](GUI.md#select-fetal-sex-inputs)
- **Interactive HTML** combines three prenatal curves and marks median fetal reads with a red vertical line. Only prenatal CPI supports interactive HTML export. For postnatal CPI the report shows the final log₁₀(CPI) and its interpretation per trio. The detailed PDF includes individual locus contributions.

When checking fetal sex, compare the [native output and desktop assessment](../tests/fixtures/fetal_sex/README.md) separately. For both reference cases, the default site minima lead to **Not assessable**. The original measurements and native classification remain in the output files.

## Running and reviewing experiments

**Panels and frequencies.** The desktop includes 30 panel and frequency files for GRCh37 and GRCh38. Replace individual files as needed. For custom lists, declare the assembly and use the matching FASTA. The six original DNP population frequency tables ship unchanged and require confirmation. [Check the highlighted rows](GUI.md#choose-bundled-panels) for signed differences from one. The application preserves the supplied values.

**Review after calling.** Open the saved calling experiment and choose **Review loci and continue** to restore its planned analyses. Exclusions apply to one pair or trio for CPI and to the chosen sample and analysis otherwise. The detailed report includes optional reasons.

**Resources.** The desktop and CLI coordinate CPU and memory across experiments. Automatic mode can use several workers within a module. Running DNPcall and SNPcall simultaneously in one experiment remains experimental. Check the [resource limits](RESOURCES.md) and [measured performance](PERFORMANCE.md) for the actual workload.

**Recovery and reporting.** [Inspect an interrupted experiment](RUNS.md#inspect-an-incomplete-run) before starting a replacement. If an archive fails verification, the desktop keeps readable originals accessible and withholds report and calling-table reuse actions. A PDF save error leaves the selection and format in the open dialog for another attempt. Runtime and update errors include guidance in the selected language.

**Scripted analyses.** Named prenatal site selections now work in both marker branches of `workflow analyze`. [Try the example with existing counts](USER_GUIDE.md#plan-an-analysis-with-the-example-tables).

## Qualification still open

The current icon and the original frequency tables are retained. The fetal sex site minima remain configurable pending experimental assessment. Agree on the evaluation criteria for the [family WGS comparisons](VALIDATION.md#reproducible-comparisons-for-family-wgs-cases) before inspecting study results.

Before qualifying the complete installer set, complete the [candidate checklist](ROADMAP.md#select-the-build-for-testing). The [acceptance record](INSTALLER_ACCEPTANCE.md#candidate-observations) separates 15 desktop scenarios and seven mandatory upgrade routes from the six module reviews. The final installer tests, performance comparisons on target machines and validation on representative data remain open.
