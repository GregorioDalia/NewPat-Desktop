# Input files, commands and workflows

This guide covers the six modules in the [1.0.0 test candidate](RELEASE_1.0.0.md). For the published installers use the [0.9.100 command reference](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/USER_GUIDE.md). To run a first experiment from the desktop, use the [guided demo](GUI.md#try-the-shared-example) or the [guida rapida in italiano](QUICKSTART_IT.md).

<a id="comandi-diretti"></a>

## Choose your launcher

| Platform | How to start |
| --- | --- |
| Windows x64 | With the online setup, open **NewPat** from Start. With the complete ZIP, open `NewPat.lnk` in the installed `NewPat` folder. For commands, use `newpat.cmd` as shown below. [Windows guide](WINDOWS_INSTALLER.md) |
| macOS 14 or later | Open **NewPat** in Applications. For commands use `"/Applications/NewPat.app/Contents/Resources/NewPat.command"`. Select the installer for your Mac's processor. [macOS guide](MACOS_INSTALLER.md) |
| Ubuntu 24.04 x86_64 | Run `newpat` for the desktop, `newpat wizard` for the text menu, or `newpat --help` for commands. [Ubuntu guide](LINUX_INSTALLER.md) |

For a Windows setup installation, open PowerShell and set the launcher variable once for the examples in this guide:

```powershell
$appDir = (Get-ItemProperty -LiteralPath 'HKCU:\Software\NewPat\desktop' -Name app_dir).app_dir
$newpat = Join-Path $appDir 'newpat.cmd'
& $newpat --version
& $newpat --help
```

For a complete ZIP installation, open the installed `NewPat` folder in File Explorer. Open PowerShell **in that folder**, alongside `current.json` and `NewPat.lnk`, and run:

```powershell
$active = Get-Content -Encoding UTF8 -Raw -LiteralPath '.\current.json' | ConvertFrom-Json
$newpat = Join-Path $active.app_dir 'newpat.cmd'
& $newpat --version
```

Keep this PowerShell window open. The variable `$newpat` now points to the installed launcher, so you can change to the folder containing your data. Global options such as `--runs-dir`, `--execution-mode`, `--scientific-config` and `--dry-run` go before the module name. Each module has its own `--help`. A successful dry run writes a `planned` request. Use a fresh run name for the calculation or let NewPat generate one.

## Plan an analysis with the example tables

This example checks a plan for Contamination, prenatal CPI and postnatal CPI using the same DNP counts. In the 1.0 desktop, choose **Environment and help → Save example data**. In the resulting `synthetic-trio` folder, look for `synthetic-trio-v2` in the README and the three directories `counts`, `panels` and `frequencies`. The v2 trio uses three sites on an artificial `chr1`. The timing dataset and the earlier v1 trio use different references.

**Windows PowerShell.** After [setting the launcher](#choose-your-launcher), use `Set-Location -LiteralPath` with the full path to that `synthetic-trio` folder. Run this command in the same window.

```powershell
& $newpat --dry-run workflow analyze --caller tables `
  --dnp-table mother counts/dnp/mother.txt --dnp-table father counts/dnp/father.txt `
  --dnp-table child counts/dnp/child.txt --analyses "contamination,cpi,cpin" `
  --dnp-contamination-panel panels/dnp-full.tsv --dnp-popfreq frequencies/dnp.tsv `
  --dnp-cpi-cutoff Full panels/dnp-full.tsv --dnp-cpi-cutoff First panels/dnp-first.tsv `
  --pair pair1 mother father --trio trio1 mother father child
```

**macOS and Ubuntu.** In Terminal, change to the extracted `synthetic-trio` directory. Run the following block in Bash or Zsh. The shell expands `$PWD` before the macOS launcher switches to its own data directory. Keep the quotes around paths, including when a folder name contains spaces.

```bash
newpat_cli=newpat
if [ "$(uname -s)" = Darwin ]; then
  newpat_cli="/Applications/NewPat.app/Contents/Resources/NewPat.command"
fi
"$newpat_cli" --dry-run workflow analyze --caller tables \
  --dnp-table mother "$PWD/counts/dnp/mother.txt" --dnp-table father "$PWD/counts/dnp/father.txt" \
  --dnp-table child "$PWD/counts/dnp/child.txt" --analyses contamination,cpi,cpin \
  --dnp-contamination-panel "$PWD/panels/dnp-full.tsv" --dnp-popfreq "$PWD/frequencies/dnp.tsv" \
  --dnp-cpi-cutoff Full "$PWD/panels/dnp-full.tsv" --dnp-cpi-cutoff First "$PWD/panels/dnp-first.tsv" \
  --pair pair1 mother father --trio trio1 mother father child
```

### Check the plan and the results

Open the printed run folder. Expect `planned` in `run.json` and three steps in `work/engine-plan.json` in the order `dnp_contamination`, `dnp_cpi`, `dnp_cpin`. Only the prenatal step uses the two named selections. The plan creates no scientific results.

To calculate the results, remove `--dry-run` and repeat the command. With the bundled defaults, check these values in the [completed experiment](RUNS.md#outputs-by-analysis).

| Analysis | Expected result for these synthetic tables |
| --- | --- |
| Contamination | Three informative maternal sites and a mean of 4%. The father and child each have zero informative sites and an unavailable mean. |
| Prenatal CPI | For `pair1`, `Full` uses three sites and `First` uses one. Both yield 8% median fetal fraction. The rounded `CPI_medianFF` values on the log₁₀ scale are 0.903 and 0.301 respectively. Use `Log10_CPI_medianFF` for the value before display rounding. |
| Postnatal CPI | For `trio1`, three sites give CPI 8 and log₁₀(CPI) about 0.903090. |

Both prenatal selections and the postnatal trio fall inside the default inconclusive interval. The first site also belongs to `Full`. Compare the two selections separately. The contamination mean of 4% and median fetal fraction of 8% are different measurements.

For SNP counts, replace `dnp` with `snp` in the option names **and** file paths above. Keep the same IDs and roles. Expect the same values and the step IDs `snp_contamination`, `snp_cpi` and `snp_cpin`. For the sixth module, use the [separate fetal sex cases](../tests/fixtures/fetal_sex/README.md).

<a id="percorsi-e-cartelle"></a>

## File locations

| Installation | Default results directory |
| --- | --- |
| Windows, guided EXE | `%LOCALAPPDATA%\NewPat-Desktop\runs` unless changed in setup |
| Windows, complete ZIP | `runs\` under the active `NewPat` folder containing `current.json` |
| macOS | `~/Library/Application Support/NewPat-Desktop/runs` |
| Ubuntu | `$XDG_DATA_HOME/newpat-desktop/runs`, or `~/.local/share/newpat-desktop/runs` when the variable is unset |
| Source checkout | A `runs` directory next to the checkout, unless the workspace or results directory is overridden |

Use the run's open-folder action to find an experiment if a custom directory was selected. Keep data and results in writable locations separate from the installed program. On Windows the runtime uses fixed local drives. On macOS the paths must be accessible to Lima. On Ubuntu they must be accessible to the local Docker Engine.

On Windows and Ubuntu, relative CLI paths resolve from the current directory. The [macOS launcher](MACOS_INSTALLER.md#command-line-and-diagnostics) starts the client in its own `data` directory. Pass absolute paths on macOS, including for configuration and output locations. On all platforms, paths **inside** a BAM list resolve from the directory containing the list.

<a id="input-dei-cinque-moduli"></a>

## Input formats and examples

### Bundled marker panels in the desktop

The [desktop panel selector](GUI.md#choose-bundled-panels) provides GRCh37 and GRCh38 files offline. Each marker type has autosomal lists at cutoffs 0.3, 0.5 and 0.8, with a matching population frequency table for each list. The cutoff selects the autosomal loci only. The X lists for DNP and SNP and the shared SNP Y list are separate.

For a DNP population table, choose **Review DNP frequencies**. NewPat highlights all nonzero differences in red, including differences due to decimal precision. Check the original values, the signed difference and the rows whose sum exceeds one. A separate filter counts differences greater than 0.000001 in absolute value. [Counts by cutoff](GUI.md#choose-bundled-panels) apply to each assembly. The original frequencies are used unchanged after you confirm the warning for a bundled DNP table. You can also supply your own frequencies. **Use bundled file** restores a single file.

Match DNP and SNP list coordinates to the reference used for alignment. In the [desktop reference catalog](GUI.md#choose-a-reference-genome), both GRCh37 / hg19 and GRCh38 / hg38 accept a local FASTA or a UCSC download. Declare the build of custom lists when known. The desktop checks for conflicts during preview. Verify unfamiliar lists with their provider. Count tables alone require no reference FASTA.

The command line takes explicit file paths. Supply your matching panel and frequency files to the corresponding workflow options.

### DNPcall

For double-nucleotide polymorphism (DNP) calling, supply one or more BAM or CRAM alignments, the reference FASTA and a DNP panel. You can mix BAM and CRAM in one experiment. Use repeated `--bam` arguments or `--bamlist` with one file per line and no header.

| File | What to provide |
| --- | --- |
| Reference FASTA | Pass the sequence file to `--reference` with a matching `.fai` alongside it. BGZF also requires a `.gzi`. The [desktop reference catalog](GUI.md#choose-a-reference-genome) can import gzip or ZIP and prepare private BGZF indexes if missing or mismatched. |
| CRAM | Select the local FASTA used for encoding. NewPat supplies it to samtools for every decoding step, including target selection. Both callers verify available `@SQ M5` tags against local sequence digests before acquisition. |
| Alignment indexes | By default each experiment builds its own [private indexes](RESOURCES.md#lifetime-of-private-alignment-indexes). DNPcall and SNPcall can share an index during that experiment. Adjacent indexes remain optional and unchanged. NewPat uses BAI or CSI for BAM and CRAI for CRAM. [IGV](GUI.md#inspect-alignments-in-igv) builds a separate CRAI for a coordinate-sorted CRAM. |

For `workflow analyze`, choose at most one option per BAM sample ID. You may repeat the options for different samples. Without either option, NewPat generates a fresh temporary index and ignores existing files next to the BAM.

- `--save-index Mother DIR` saves the generated whole-file index after a successful analysis. Select a writable directory outside the experiment archive. For `Mother.bam` the copy is `Mother.bam.bai` or `Mother.bam.csi` according to the actual format. If the name is taken, choose a different folder. A later write failure is recorded separately from analysis success. Use a copy only with its original, unchanged BAM.
- `--use-bai Mother FILE.bai --confirm-external-bai` selects an external index for this invocation. Even a readable index may omit reads if built for an older BAM. NewPat checks the entire BAM before admitting the BAI. Verification takes time, cannot establish provenance and can reject other index layouts. A failed check stops the experiment. Reselect the file or omit the option to generate a fresh index.

For the desktop controls, see [Choose how to index each BAM](GUI.md#choose-how-to-index-each-bam).

The reference dictionary is generated once per reference version in an experiment. DNPcall produces one seven-column pileup per sample. It can use the private index to retrieve just the reads overlapping the panel, including in serial mode. If the temporary selection would be too large, NewPat scans the original alignment. With one eligible, coordinate-sorted BAM, chromosome workers read the original file directly using the experiment’s index. They keep the same panel and scientific settings. If the overlap or depth checks require a single scan, NewPat reads the original BAM in order.

The DNP panel contains five space- or tab-separated fields per line, with an optional header: `chr pos1 pos2 REF ALT`. Use adjacent positions (`pos1 >= 2` and `pos2 = pos1 + 1`) and two-base alleles made of A, C, G or T. The reference and alignment must agree on the assembly and the names of target contigs. For chromosomes 1–22, X and Y, the panel can use either spelling, such as `1` or `chr1`. Repeated loci with the same alleles are counted once and logged. Conflicting alleles at the same locus stop the analysis.

```powershell
& $newpat dnp-call --bam ".\sample.bam" --reference ".\genome.fa" --panel ".\dnp-panel.txt"
```

### SNPcall

For single-nucleotide polymorphism (SNP) calling, supply a SNP panel and either a BAM or CRAM alignment with its indexed local reference, or a single-sample pileup. Supply either four tab-separated columns (`chr`, `pos`, `ref`, `alt`) or three (`chr:pos`, `ref`, `alt`). Both layouts accept an optional header. In the three-column header, name the coordinate column `pos`. For human chromosomes 1–22, X and Y, NewPat matches names with or without the `chr` prefix to the selected reference or imported pileup. Other contig names must match exactly. At each coordinate, supply distinct reference and alternate bases. NewPat keeps the first of any identical duplicates, logs the repeated rows and rejects conflicting alleles. The chromosome name excludes whitespace and colons. For the three-base window, positions range from 2 through 2147483646.

Import one pileup per sample. Use a tab-separated file with the same number of fields on every row, QNAME (read names) in column seven, and no header. NewPat accepts trailing fields when the layout identifies a single sample, for example `--output-extra FLAG` or `--output-extra FLAG,POS,MAPQ`. If NewPat reports an ambiguous layout, regenerate the pileup from one BAM with `samtools mpileup --output-QNAME --no-output-ins --no-output-del` and omit extra fields. For multiple samples, generate each pileup from its own BAM and submit the files together using `workflow snp-batch`. Acquisition filters come from the command that generated the pileup. For BAM or CRAM input NewPat generates the pileup with read names. Both callers default to 2147483647 reads per BAM per position, passed to samtools as `-d 0`.

```powershell
& $newpat snp-call --pileup ".\sample.pileup" --panel ".\snp-panel.tsv"
```

For new BAM and CRAM runs, DNPcall and SNPcall exclude supplementary alignments by default (flag mask 3844) and avoid counting overlapping mates twice. An explicit saved mask is preserved. If the read name is ambiguous, check the [read identity warning](INPUT_VALIDATION.md#read-identity-in-dnpcall-and-snpcall). NewPat omits a repeated group only if it cannot cover that marker and both flanks. Otherwise the affected marker has `GT=NA` for that sample. Open `output/read_identity.tsv` in the affected step to see the positions, reasons and actions.

If you use an exported DNP or SNP count table again, **keep the optional `read_identity` column**. It carries the exclusion reason even when the table travels alone. The affected site is omitted only for the relevant sample, pair or trio. A missing genotype by itself does not establish a read identity problem. See [how unavailable markers affect calculations](INPUT_VALIDATION.md#how-unavailable-markers-affect-calculations).

SNPcall can retrieve the reads overlapping the panel using the same private alignment index as DNPcall. Chromosome workers read eligible BAMs directly. A single worker can scan selected reads or the original alignment. See [resource settings](RESOURCES.md) and [acquisition records](RUNS.md#acquisition-records) for details.

`SNPcall_output.txt` records coordinates and alleles, `N_REF`, `N_ALT`, `N_Other`, `total_count`, the REF fraction among REF and ALT counts, natural-log genotype likelihoods (`GL0`, `GL1`, `GL2`), the assigned genotype (`GT`), indel discard counts and ratios, and paired `combined_bases` and `combined_counts` fields. `GT` can be `NA` when informative observations are absent or the other-base filter fails.

### Contamination

Give `--input` once per individual count table or `--input-dir` for recursive discovery of TXT and TSV files. The latter excludes the selected panel; use explicit inputs if the folder also contains summaries or unrelated tables.

Supply a matching coordinate panel and one tab-separated count table per sample. Each table needs unique coordinates (`chr`, `pos` for SNP or `chr`, `pos1`, `pos2` for DNP), both `REF` and `ALT`, and nonnegative integer counts in `N_REF`, `N_ALT` and `N_Other`. Enter two distinct alleles, one per field, using one A/C/G/T base for SNP or two for DNP. The panel only selects sites. If the error names a missing allele column, obtain a complete table from the original caller.

The other-base filter uses `N_Other / (N_REF + N_ALT + N_Other)`. The per-site estimate uses unexpected counts divided by `N_REF + N_ALT`. Check the number of informative sites alongside the mean and standard deviation. A fraction of `0.025` represents 2.5%.

```powershell
& $newpat contamination --input ".\sample-counts.txt" --panel ".\dnp-panel.txt"
```

In each SNP or DNP branch, NewPat uses the selected families to decide which samples to analyze for contamination. Prenatal CPI selects the alleged father. Postnatal CPI selects the mother, alleged father and child. When families share a sample, NewPat estimates it once and displays it under each applicable role in the desktop results and PDF. With Contamination alone, NewPat analyzes all selected samples. The resulting per-sample tables are retained in the archive. In readable individual tables, `Sample` identifies the analyzed sample. An input column with the same name, including a different capitalization, keeps its canonical values under an `Input_` prefix and a numeric suffix if needed.

New CPI analyses check that each calling panel supplying a selected family contains only autosomal markers (chromosomes 1–22). This also applies to optional prenatal cutoff lists and postnatal marker lists. The error identifies the file, row and locus before calling starts. When using previously computed count tables, CPI records excluded non-autosomal coordinates in its scientific output.

### Prenatal CPI

Supply maternal cell-free DNA and alleged-father count tables, pair assignments and population allele frequencies. Count tables contain coordinates, `REF`, `ALT`, `N_REF`, `N_ALT`, `N_Other` and `total_count`. Population tables have the same marker coordinates and the columns `Ref_f.pop` and `Alt_f.pop`. Each locus is unique and both frequencies must be finite and in (0, 1]. Check warnings about frequencies that do not sum to one.

Use `cpi.min_fetal_reads` for an absolute minimum count and `cpi.min_fetal_percent` for a percentage of maternal REF + ALT reads. When both are set a site must meet both. When neither is specified the minimum is two reads. A percentage alone starts the CPI curve at one read. [Prenatal settings and output](../scientific/vendor/NEWPAT/CPI_from_cffDNA/README.md)

Set `cpi.min_coverage` to require a minimum total read count in each parent. The default has no minimum beyond positive coverage. The maximum fraction of Other reads is 0.10 by default and applies separately to each parent. Enable `cpi.include_homozygous_child` to include presumed homozygous fetal sites in the CPI. This experimental option is off by default. Its contribution is recorded separately and stays constant across the curve. Fetal fraction uses the putative heterozygous fetal sites. [Worked SNP and DNP examples](../tests/fixtures/prenatal_cpi/README.md)

With the default prefixes, `--pairs A1:A1` selects `MotherA1.txt` and `FatherA1.txt` in the input directory. Separate multiple pairs with commas. For an individual CPI run, choose at most one panel-selection method: `--panel PATH`, repeated `--cutoff LABEL PATH`, or `--cutoff-map "LABEL=PATH,LABEL2=PATH2"`. Omitting these uses available sites. Repeated `--cutoff` arguments also work for paths containing commas or equals signs. `--err-const` accepts a finite run-specific error constant in (0, 1].

```powershell
& $newpat cpi --input-dir ".\pairs" --pairs "A1:A1" --popfreq ".\population.tsv"
```

The desktop [prenatal CPI plot](GUI.md#inspect-prenatal-cpi-curves) opens with log₁₀(CPI) and both site-count series overlaid when all three are available. The red vertical line marks the archived rounded median fetal read count for the eligible HET sites, when it matches a verified threshold. **Export HTML chart** saves all three series for offline inspection in a browser. The file contains results even though sample names and paths are omitted. Share it only with authorised recipients.

### Postnatal CPI

The desktop labels this analysis **Postnatal CPI**. The CLI command and configuration prefix are `cpin`. Supply the mother, alleged father and child tables, trio assignments and population frequencies. Use three distinct samples per trio, the same coordinate scheme as the frequency table, and both REF and ALT alleles in an optional postnatal CPI filter panel. With the default prefixes, `--trios A:A:A` selects `MotherA.txt`, `FatherA.txt` and `ChildA.txt`. Separate multiple trios with commas. All four compatible mother–child genotype combinations are enabled by default. You can exclude combinations individually or require a minimum total coverage in each trio member. The output contains one CPI and log₁₀(CPI) per trio and a table with the decision for every evaluated site. [Postnatal settings and site rules](../scientific/vendor/NEWPAT/CPI_postnatal/README.md)

```powershell
& $newpat cpin --input-dir ".\trios" --trios "A:A:A" --popfreq ".\population.tsv"
```

Only prenatal CPI supports interactive charts and HTML export. Historical postnatal threshold tables remain available under **Original files**.

See [input validation](INPUT_VALIDATION.md) for file checks and warnings, and the [scientific catalog](SCIENTIFIC_CATALOG.md) for formulas, thresholds and settings.

### Configure CPI interpretation

For prenatal (`cpi`) and postnatal (`cpin`) analyses, `log_cpi_lower` and `log_cpi_upper` default to −4 and +4. The [desktop and PDF](GUI.md#read-the-result-summary) treat equality at either limit as inconclusive by default. These two independent settings change the interpretation of exact values and leave the calculated CPI unchanged.

| Setting | Effect when `true` |
| --- | --- |
| `log_cpi_exclude_at_lower` | Exclusion at the exact lower limit when that limit is negative. |
| `log_cpi_include_at_upper` | Attribution at the exact upper limit when that limit is positive. |

During postnatal validation NewPat checks the threshold position using the original decimal inputs and the eligible contributions. If that check changes the position relative to a limit, `Summary_Postnatal_CPI.txt` carries the decision values and records the original R logarithm in `Log10_CPI_native` for the affected row. An existing summary without the extra column remains readable.

For DNP analyses with contributing sites where REF + ALT differs from 1, each affected pair and panel or trio has a `*_DNP_frequency_usage.tsv` table. `Frequency_delta` is REF + ALT − 1. For a prenatal curve, `Used_at_median` separates sites contributing at the median from those contributing only at other thresholds.

For example, preview prenatal settings with an inconclusive interval of (−3, +2]. A log₁₀(CPI) of −3 gives exclusion and +2 remains inconclusive.

```powershell
& $newpat --set cpi.log_cpi_lower=-3 --set cpi.log_cpi_upper=2 `
  --set cpi.log_cpi_exclude_at_lower=true --set cpi.log_cpi_include_at_upper=false settings cpi
```

To use these settings in an analysis, put the same `--set` options before the `cpi` command or `workflow analyze`. For postnatal CPI use the `cpin.` prefix.

## Inspect and set scientific parameters

`settings` displays effective settings and constants. `parameters` explains the scientific parameters, rules and input preparation. A JSON configuration can contain overrides for one or more modules. Repeated `--set module.key=value` arguments take precedence over the JSON configuration. NewPat records the effective settings with the results.

```powershell
& $newpat settings cpin
& $newpat parameters snp-call --section preparation --lang en
& $newpat settings --export ".\settings.json"
& $newpat --scientific-config ".\settings.json" --set cpin.min_coverage=20 settings cpin
```

<a id="risultati-e-analisi-in-sequenza"></a>

## Build a workflow

With `workflow analyze`, choose the callers and the downstream analyses for each marker type. DNPcall and SNPcall produce independent count tables. Contamination, prenatal and postnatal CPI read the selected caller's tables directly. Each branch uses its own panel and population frequencies.

In this example the same two BAMs feed both callers. The DNP counts go to prenatal CPI and the SNP counts go to Contamination. Family roles refer to the IDs declared by `--sample`.

```powershell
& $newpat workflow analyze --caller both `
  --sample Plasma ".\plasma.bam" --sample Father ".\father.bam" `
  --reference ".\genome.fa" --dnp-panel ".\dnp-panel.txt" --snp-panel ".\snp-panel.tsv" `
  --dnp-analyses cpi --snp-analyses contamination `
  --pair Family1 Plasma Father --dnp-popfreq ".\dnp-frequencies.tsv"
```

Use `--pair ID MATERNAL_CFDNA FATHER` for prenatal CPI and `--trio ID MOTHER FATHER CHILD` for postnatal CPI. Assign the roles explicitly for each family. If both branches use a pair or trio, its sample IDs must be present in both. The shared `--analyses` option sets the downstream analyses for all selected branches; `--dnp-analyses` and `--snp-analyses` select individual branches. Each prenatal or postnatal CPI branch needs its corresponding frequencies.

**Presets.** `workflow dnp-contamination`, `workflow dnp-cpi` and `workflow dnp-contamination-cpi` use the DNP counts for their downstream stages. An optional `--snp-panel` adds SNP calling on the same BAMs. `workflow snp-batch` accepts multiple BAM or CRAM files (or a list of their paths) or multiple existing pileups. Use `workflow analyze` for explicit sample IDs and branch-specific choices.

```powershell
& $newpat workflow dnp-contamination --bam ".\a.bam" --bam ".\b.bam" `
  --reference ".\genome.fa" --panel ".\dnp-panel.txt"
& $newpat workflow snp-batch --bam ".\a.bam" --bam ".\b.bam" `
  --reference ".\genome.fa" --panel ".\snp-panel.tsv"
```

<a id="utilizzo-di-tabelle-già-disponibili"></a>

## Reuse existing count tables

To inspect new calls before the downstream analyses, select **Review loci after calling** at the final wizard step. In the archive choose **Review loci and continue**. This creates a separate experiment that reuses the saved counts. Review each pair or trio separately. When the same sample participates in multiple calculations, you can explicitly copy exclusions for identical input counts in the current draft. Each optional reason is included in the detailed PDF.

For existing inputs, choose **Calling tables** or open a completed experiment and choose **New analysis from calling tables**. [Review exclusions](GUI.md#review-loci-after-calling) before starting. At the command line, use `workflow analyze --caller tables`. Supply `--dnp-table ID PATH` and/or `--snp-table ID PATH` for the branches being analyzed. Define the sample pairs or trios as for a BAM or CRAM workflow. Supply the matching contamination panel explicitly for each imported branch that needs one. See the [complete example](#plan-an-analysis-with-the-example-tables).

For a standalone DNP run, use `output/individual_outputs/`. For a composite run, locate the caller step in `output/workflow/workflow-state.json` and open its individual [output tables](RUNS.md#outputs-by-analysis). Use the sample map to preserve identities and record where each table came from.

## Fetal sex from maternal cfDNA

In the desktop wizard, choose **Fetal sex** and the maternal cfDNA BAM or CRAM. The autosomal panel of the selected SNP or DNP branch supplies chromosomes 1–22. Choose separate panels for X and Y. X uses the autosomal marker type and Y requires SNPs. The same combinations apply to imported tables. NewPat runs each regional panel with the corresponding caller on the same maternal sample and reuses the autosomal counts. The X and Y panels must contain markers previously validated for specificity. With **both** autosomal branches enabled, choose which one supplies Fetal Sex.

SNP panels accept four tab-separated columns (`chr`, `pos`, `ref`, `alt`) or three (`chr:pos`, `ref`, `alt`). DNP calling panels take five columns (`chr`, `pos1`, `pos2`, `ref`, `alt`). The header is optional. For human chromosomes 1–22, X and Y, NewPat matches either spelling (for example `1` or `chr1`) to the reference or imported pileup. It records identical duplicates in the input-validation log and reports conflicting alleles before calling.

```powershell
& $newpat workflow analyze --caller snp --sample Mother ".\maternal.bam" `
  --reference ".\genome.fa" --snp-panel ".\autosomal-snps.tsv" `
  --fetal-sex Mother --fetal-autosomes SNP --fetal-x SNP ".\x-snps.tsv" --fetal-y SNP ".\y-snps.tsv"
```

With two existing tables, pass the maternal sample ID, the combined autosomal/X DNP table and the Y SNP table in that order. NewPat assigns DNP rows to regions using the chromosome column, then applies the scientific filters.

```powershell
& $newpat workflow analyze --caller tables --fetal-sex Mother ".\maternal_DNP.txt" ".\maternal_Y.txt"
```

For three regional count tables, supply the autosomal, X and Y files by name. The coordinate columns identify the marker type in each table.

```powershell
& $newpat fetal-sex --autosomes ".\maternal_autosomes.txt" --x ".\maternal_X.txt" --y ".\maternal_Y.txt"
```

In new DNP/DNP/SNP and SNP/SNP/SNP experiments the desktop checks the [three site minima](GUI.md#select-fetal-sex-inputs) and the autosomal fetal fraction after filtering and manual exclusions. For each retained informative autosomal site, calculate `200 × fetal_reads / (N_REF + N_ALT)`. The median of these site percentages must reach 0.5% for DNP or 2% for SNP by default. You can set each minimum separately. These thresholds apply only to fetal sex. An unavailable fraction or an unmet minimum gives **Not assessable**.

`MFF_A` remains the arithmetic mean of non-maternal reads per informative autosomal site. The three ratios are `A = MFF_X / MFF_A`, `B = MFF_Y / MFF_A` and `C = MFF_Y / MFF_X`. With the default thresholds, the female pattern requires A ≥ 0.5, B ≤ 0.1 and C ≤ 0.1. The male pattern requires A < 0.5, B ≥ 1 and C ≥ 2. A missing ratio or disagreement gives **Undetermined**.

Read `Fetal_sex_summary.txt` as the **native engine output**. It records F, M or Undetermined for DNP/DNP/SNP and **Not classified** for the other combinations, including SNP/SNP/SNP. The 1.0 desktop and PDF apply the recorded minima and ratio thresholds for both supported combinations. The [two worked cases](../tests/fixtures/fetal_sex/README.md) show how to check the native tables and the desktop assessment separately.

## Text wizard and troubleshooting

Launch `wizard` from your platform's command line for the guided text menu. The numbered choices cover individual modules, compound workflows, configuration, the last run, help, environment checks and updates. The wizard supports arrow keys, Enter and the displayed shortcut keys. In text prompts the literal tokens `:indietro`, `:vuoto` and `:annulla` mean back, clear an optional value and cancel. Configure persistent defaults in the settings menu. Each analysis has its own sample IDs, family roles and run name.

Before starting, review the input files, settings and destination. The performance diagnostics option adds measurements for that run. Ctrl+C requests a stop and keeps the available logs. For a partially prepared Windows installation, open the setup log at `.runtime\installer\setup.log` under the application folder. For a failed run, open its HTML report and execution log; workflow steps also have their own status and command logs. Use `doctor --runtime` to check the engine and `self-test` to run the bundled numerical examples.

[Reading results](RUNS.md) · [Resource settings](RESOURCES.md) · [Performance diagnostics](PERFORMANCE.md) · [Reporting a validation case](VALIDATION.md)
