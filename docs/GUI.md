# Desktop guide

Use NewPat to set up an experiment, follow its progress, read results and inspect alignments. Choose the British or Italian flag in the top bar to switch between English and Italian. NewPat remembers this choice when you reopen the application. The labels below use English.

This guide follows the [1.0.0 test candidate](RELEASE_1.0.0.md). For the published installers use the [0.9.100 desktop guide](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/GUI.md). The first demo has the same expected counts in both versions.

## Try the shared example

Open **Environment and help → Open demo**. If you have an edited draft, NewPat asks before replacing it. The **Review** step opens with three indexed BAMs, a synthetic FASTA and both marker panels already selected. Expand **Expected demo results**, then choose **Start experiment**. All inputs are included and the analysis runs locally. [Guida rapida in italiano](QUICKSTART_IT.md)

When **Activity** shows **Completed**, open **Experiments and results**, select the demo, then open **Results → DNP** and **Results → SNP**. Select each sample. In both analyses the table should have three sites per sample, with 100 reads per site. For `mother`, expect 96 REF and 4 ALT. For `father` and `child`, expect 50 REF and 50 ALT each. The guided demo runs just these two analyses.

To try contamination and the two CPI analyses, select **Environment and help → Save example data**. Pick a writable parent folder and follow the README inside the new `synthetic-trio` directory. Use the complete `synthetic-trio-v2` dataset for the 1.0 example. Its three loci are on an artificial `chr1`. The [example tables](USER_GUIDE.md#plan-an-analysis-with-the-example-tables) let you check the downstream results without calling the markers again.

The trio contains no X or Y sites. For fetal sex, use the [separate maternal examples](../tests/fixtures/fetal_sex/README.md). The `timing/` folder in the [example ZIP](../examples/newpat-synthetic-trio.zip) has a different purpose. It contains four contigs and 128 loci for comparing DNP and SNP timings.

### Check the downstream results

1. In a new experiment choose **Input files → Calling tables → DNP table**. Add the three files from `counts/dnp` with IDs `mother`, `father` and `child`.
2. Select **Contamination**, **Prenatal CPI** and **Postnatal CPI**. For `pair1`, assign `mother` as maternal cfDNA and `father` as father. For `trio1`, assign `mother`, `father` and `child` to their respective roles.
3. Use `frequencies/dnp.tsv` for population frequencies. Open **Additional panels and site selection**. For Contamination use `panels/dnp-full.tsv`. For prenatal CPI add `Full` with `panels/dnp-full.tsv` and `First` with `panels/dnp-first.tsv`. Leave the optional postnatal panel empty.
4. With the default settings and all loci included, start the experiment. Check the [expected values](USER_GUIDE.md#check-the-plan-and-the-results) for each family and selection. Repeat with **SNP table** and the corresponding `snp` paths.

The two prenatal selections overlap. The trio has three contributing sites, each with a paternity index of 2. Compare the postnatal CPI of 8 with the log₁₀(CPI) of about 0.903090 on the correct scale.

## Set up an experiment

1. Choose **New experiment** and give the experiment a name. Under **Input files**, choose BAM, CRAM or pileup files, calling tables, or a mix of these. For CRAM, select the local FASTA used when encoding the reads. NewPat builds a private CRAI for analysis. [IGV](#inspect-alignments-in-igv) prepares its own index for a coordinate-sorted CRAM. You can leave any existing index in place. When calling markers, select DNP, SNP or both in the marker section below. For BAM or CRAM inputs, supply the reference FASTA, the marker panel for each caller and a sample ID for each file. A multi-sample DNP step makes a separate pileup for each alignment.
2. Select the analyses. Contamination, prenatal CPI and postnatal CPI can each use a caller's count tables. For parentage analyses, identify each sample's role in its pair or trio and select population frequencies for the marker type. Use autosomal calling panels (chromosomes 1–22) for family members entering CPI. Assign X and Y in the [fetal sex section](#select-fetal-sex-inputs).
3. Use **Back** and **Continue** beside the step names to move between screens. The controls stay visible as you scroll through the parameters in a desktop window. Review the scientific parameters, sample list, execution settings and destination. Select **Record performance diagnostics** if you need timing and resource measurements. Choose **Start experiment** once. NewPat checks the configuration and runtime and starts the analysis when the checks pass. If a check fails, use the displayed message to correct the problem before trying again.
4. Open **Activity** to see the current phase, the sample when available, and the elapsed time. Recent activity lists changes as they happen. Expand **Technical log** for detailed messages. The DNA animation shows activity while the engine prepares. When a phase has measurable progress, the percentage refers to that phase. Stopping an analysis can take time while its processes exit.

If changing **Input files** would remove samples or settings, NewPat asks for confirmation. Cancel to keep the draft, or use mixed inputs to retain both types of files. Choosing a pileup in the file type list leaves the analysis unchanged until you add a new file. Adding an SNP pileup enables SNP calling. If DNP calling is already selected for BAM or CRAM samples, both callers remain selected. Removing the last pileup keeps that choice for the remaining alignments. Select **DNP only** to return to DNP calling alone.

For **Contamination** from imported counts, select the matching panel and check each [count table](INPUT_VALIDATION.md#file-requirements). Each file must contain `REF` and `ALT`, even when the panel lists both alleles. If NewPat reports a missing column, select a complete table from the original caller. In **Review**, verify the plan and check the sample list under each Contamination step. With Contamination alone, NewPat includes all samples selected for that marker. Prenatal CPI selects the alleged fathers. Postnatal CPI selects the members of each trio. Shared samples appear once per marker.

Switching from tables to mixed inputs and back keeps the prenatal CPI panels, their order and the names you chose. It also keeps a postnatal panel selected with **Browse**. In **Review**, check the files listed for each family and marker before starting.

### Choose how to index each BAM

Under **Samples → BAM indexes**, review each sample ID and BAM filename. The reference FAI and the internal pileup lookup serve separate purposes.

- Leave **Create a new index (recommended)** selected to build a temporary full-file index from the current BAM. There is no need to supply a BAI. DNPcall and SNPcall share the index within the experiment. NewPat ignores any existing indexes beside the BAM.
- To keep that index, check **Save a copy of the generated index** and select an existing writable folder outside the experiment archive. You can use the BAM folder if the name is free. Choose different folders for identically named BAMs. A successful analysis can still have an export error. Check the per-sample outcome and final path in Results. The copy survives cleanup. Request saving again if you repeat the experiment.
- **Use my .bai (advanced)** requires a specific BAI for the displayed BAM. A readable, outdated index can silently hide reads or make a covered region appear empty. Review the paths and confirm them for each experiment, including repeats. NewPat checks the index against the entire BAM before using it. This takes time and does not establish file provenance. Some valid layouts may be rejected. If verification fails or the selected file changes, choose a different BAI or explicitly return to creating a new index.

See [verification and file lifetime](RESOURCES.md#lifetime-of-private-alignment-indexes) for the checks and limits.

### Choose bundled panels

In **Input files**, open **Bundled panels**. A named reference fixes the assembly. For a custom FASTA, a pileup or imported tables, select the assembly matching your data. The lists and their population frequencies are available offline for GRCh37 and GRCh38. Choose an **Autosomal cutoff** separately for DNP and SNP. NewPat leaves that choice to you.

| Cutoff | Autosomal loci per marker type | DNP sums different from 1 | Of which above 1 | Absolute difference above 0.000001 |
| --- | ---: | ---: | ---: | ---: |
| 0.3 | 798 | 58 | 14 | 45 |
| 0.5 | 759 | 54 | 14 | 41 |
| 0.8 | 602 | 46 | 8 | 38 |

These counts apply separately to each assembly. The cutoff selects an autosomal list. Changing it leaves X and Y unchanged. For imported tables, the selected list also fills the relevant panel fields for Contamination and CPI. Confirm that the coordinates in your tables use the same assembly. When reusing imported counts, check the selected panel in **Review**. A previous list can suggest a different assembly. Its name alone cannot establish the reference used to produce the counts. Check the original source before proceeding.

For CPI, NewPat pairs the selected list with its frequency table. In **Analysis** or **Review**, choose **Review DNP frequencies** for a bundled or custom table. Rows with any difference from one, including rounding differences, appear in red. Each row gives the two original frequencies, their sum, the signed difference `REF + ALT − 1` and an explanation. Select **Sum above 1** to check those rows first. The preset warning gives both the total number of differences and the subset shown by **Absolute difference > 0.000001**.

**Confirm the bundled DNP frequencies.** Supply another table or confirm use of the original values in **Analysis**. A different preset or a fresh draft requires a new confirmation. NewPat preserves the supplied values. The Other read filter is independent of this check. Both CPI analyses accept an Other fraction of exactly 10% under the default settings.

For a new DNP CPI, the short PDF flags affected sites that actually contributed to the selected pair and panel or trio. The detailed PDF gives coordinates and signed differences even for discrepancies below the warning filter. In the prenatal analysis, check which sites contributed at the median and which contributed only elsewhere on the curve. A filtered or manually excluded site does not contribute to that result. Historical runs without these records cannot establish a zero count.

Use **Browse** to replace one file. Replacing the calling panel clears the previously paired bundled frequencies. Select matching frequencies for your custom panel. Files chosen with **Browse** stay selected when you change the preset, even when you picked a file from the bundled lists. NewPat also keeps the optional panels recorded in a reopened experiment. If a new preset conflicts with a known assembly or paired cutoff, check the selected files before confirming. The plan still requires compatible files. Choose **Use bundled file** beside a field to make it follow the preset again.

Give each named prenatal CPI panel a distinct name. Avoid commas, equal signs, double quotes and control characters. NewPat treats names such as `001` and `1` as different text. In PDF reports, a row number links shortened or masked names to the results table. Some characters appear as Unicode codes.

### Review read identity decisions

If a caller flags a read name, check the selected sample or family in the report. The summary distinguishes unavailable markers from markers where only an incomplete group was removed. The detailed report includes the affected positions and reasons. You can also open `read_identity.tsv` in the step results. These automatic decisions are listed separately from manual exclusions. For a report exceeding 20,000 decisions or 16 MiB of decision tables, NewPat reports the limit and leaves the original tables available for inspection.

For an excluded marker, the original SNP table can contain a zero placeholder. The detailed PDF marks its depth as unavailable and omits it from the chart. The total across all sites is unavailable if any site lacks a usable depth. A measured zero remains visible. Removing only an incomplete group preserves the remaining count.

### Select fetal sex inputs

To estimate fetal sex from a **maternal cfDNA BAM or CRAM**, add the alignment and its indexed reference, then select **Fetal sex** under **Analysis**. With several samples, choose the maternal sample. Use the selected branch’s autosomal panel. If both SNP and DNP branches are enabled, choose which supplies the autosomal counts. Select separate X and Y panels with markers previously validated for specificity. X follows the autosomal marker type and Y uses SNPs. Switching the autosomal type clears an incompatible X panel.

If you already have counts, choose **Calling tables** under **Input files**. Add each SNP or DNP file under its marker type and give tables from the same maternal cfDNA sample the same sample ID. Under **Analysis**, select **Fetal sex**, choose the maternal sample and assign its tables.

- Choose **Three regional tables** for one maternal table per region. Assign the autosomal table first. X uses the same marker type, and Y requires SNPs.
- With one DNP table and one SNP table, NewPat takes the autosomal and X loci from the DNP table and the Y loci from the SNP table. Other selected analyses can use the full tables.
- With separate autosomal and X DNP tables, assign each table to its region. NewPat takes the Y loci from the selected SNP table. If you also select a DNP parentage or contamination analysis and both maternal DNP tables are available to it, choose which one that analysis should use. [Worked examples](../tests/fixtures/fetal_sex/README.md)

When you disable **Fetal sex** or change the maternal sample, the regional X and Y tables stay reserved. To use a previously reserved imported table for another analysis, go to **Samples** and explicitly select **Also use this table in other analyses**. Tables linked to an archived calling step retain their original restrictions.

**Review** shows the marker used for each region. New analyses support DNP/DNP/SNP and SNP/SNP/SNP in autosomes/X/Y order. Both use the same five editable ratio thresholds. In **Parameters**, check the minimum numbers of informative autosomal sites (30), informative X sites (10) and included Y sites (10). These defaults apply after site filtering and manual exclusions. A retained Y site counts even when it has zero coverage.

Check the minimum autosomal fetal fraction for each marker type in **Parameters**. The defaults are 0.5% for DNP and 2% for SNP. For each informative autosomal site, the desktop calculates `200 × fetal_reads / (N_REF + N_ALT)` and takes the median of those percentages. Equality meets the minimum. The mean read count per site, `MFF_A`, still supplies the denominator for ratios A and B. These minima apply only to fetal sex.

The desktop and both reports compare ratios A, B and C to the saved limits using the read totals and site counts in the verified summary. For example, an exact ratio of 1/10 meets a maximum of 0.1. R can round the means during division or shorten the ratios when writing the table. The desktop and PDF mark approximations with ≈. If rounding would change the comparison with a threshold, they show the exact fraction and the comparison. If the desktop assessment differs from the native DNP classification after the minimum checks pass, the explanation identifies the original R result. The source files remain unchanged.

If a panel or table is missing, complete the selection or choose **Continue other analyses without fetal sex** when other analyses are selected. No missing region is interpreted as zero coverage. The fetal sex assessment does not change prenatal CPI.

**Reading the examples.** The two [maternal cases](../tests/fixtures/fetal_sex/README.md) have 16 informative autosomal sites each and only 6 or 4 informative X sites. Both give **Not assessable** with the 1.0 defaults, even though the native summary contains F or M. For SNP/SNP/SNP the native file always says **Not classified**. Read the desktop assessment with its saved criteria and check the original measurements in the [regional tables](RUNS.md#fetal-sex-records).

### Run more experiments

To return to an edited experiment in the same window, choose **Overview → Resume draft**. This returns you to the step you left. Closing the window discards the draft.

**New experiment** starts with the defaults in Preferences. If you have edited a draft, confirm before replacing it or cancel to keep your selections. **Run again** opens a fresh draft with an existing run's input files and settings. Review those paths and reapply any manual locus exclusions before starting it. See the [input and command reference](USER_GUIDE.md) for panel formats and sample roles.

Check the results folder in **Review** after verifying the plan. If the data or results folder changes, verify again before starting. This also applies when another window changes the folders.

You can submit another experiment while one is running. Each has its own progress, stop control and output directory. The desktop uses measured CPU and memory capacity to decide how many experiments it can prepare together. Additional experiments appear as **Queued** and can be cancelled from **Activity**. When inputs are ready, NewPat starts the calculation once both CPU and memory are available. An experiment can also wait specifically for those resources.

During DNP pileup preparation, a yellow notice in **Activity** explains a reduction from the planned to the assigned worker count. Opening the saved experiment shows how the BAMs were read. If you requested a worker count for DNP pileup or R calculation, the saved details show a yellow notice when the phase received fewer workers. The notice gives both counts and the recorded reason when available. A lower observed peak alone does not trigger a warning.

Desktop and CLI sessions of the same user share capacity on the same runtime. Experiments submitted together can start side by side. Each experiment keeps its initial allocation until it finishes. If a running experiment holds the full budget, the next one waits for it to finish. With unknown capacity, one experiment calculates at a time with a single worker. Concurrent experiments share storage bandwidth. Selecting both callers enables both analyses. Running them simultaneously within one experiment remains [experimental](RESOURCES.md#run-budget-and-workers).

Under **Parameters → Experiment resources**, you can set CPU, memory and worker limits for a run and save them in a profile. Finished and interrupted jobs move to **Finished this session**. **Remove from list** clears the card and its archive listing while preserving the files.

In the **Parameters** step, save a named profile to reuse your scientific settings and execution limits. Select and apply a profile to change those values on the current draft. Sample files, reference, panels and family roles belong to the experiment. You can replace or remove a saved profile and choose a default for new experiments in **Preferences**.

If a second window changed or removed the profile you are replacing, NewPat warns you before saving. Save under another name to keep your values separately, or reopen Preferences and check the current profile.

Named profiles have a **Profile** label to distinguish them from **General preferences**. When saving a name, repeated spaces count as a single space. NewPat asks before replacing an existing profile. If older profiles have the same displayed name, select the numbered entry you want and check its values before replacing it.

A profile stores the values for every module, even if you have switched it off. Complete or reset any unfinished fields before saving a profile. Only active modules contribute to the analysis plan.

In prenatal CPI and fetal sex, a blank minimum read count stays blank in a profile. If both fetal read filters are blank, the verified plan uses a minimum of two reads. Setting only a percentage applies only that percentage. Check both filters in **Review** after verifying the plan. A previously saved count of two remains explicit until you clear it and save the profile again. For prenatal CPI, also check the upper log₁₀(CPI) limit in the verified step.

## Choose a reference genome

For BAM or CRAM experiments and the **IGV viewer**, choose **GRCh37 / hg19**, **GRCh38 / hg38**, or a custom local reference. Use the exact FASTA used for alignment and panels designed for its coordinates. The analysis records the selected file. When reopening an experiment, IGV uses the reference recorded for that run.

For custom DNP or SNP lists, set **Declared assembly of custom lists** to the build supplied with the lists. A GRCh37 list requires a GRCh37 FASTA and a GRCh38 list requires a GRCh38 FASTA. Both builds support local registration and download. Changing the reference leaves your declaration in place. The same field applies to custom population frequencies. When you reuse counts, check the assembly inherited from the original calling experiment. To use another build, select compatible counts.

During preview, NewPat checks the declaration against the reference, the bundled files, unambiguous build labels in list filenames (such as `panel_hg38.tsv`) and complete coordinate matches to bundled lists. The check also covers external copies of the bundled frequency files. Repeated identical rows count as one site when matching a complete list. A conflict or a file change during verification blocks the preview. For **Other or unspecified**, verify the assembly with the provider. A few matching positions or a chromosome prefix cannot establish the build. Analyses using only count tables, including the review after calling, need no FASTA.

- **Use a local FASTA.** Select the build and register your local FASTA. For an uncompressed FASTA, NewPat can create a missing `.fai` beside it in a writable folder. For BGZF, NewPat verifies the `.fai` and `.gzi`. When either is missing or stale, it prepares and reuses a private compressed copy with both indexes. Keep the FASTA at its registered path so future experiments can reuse it. You can keep more than one file for the same assembly family. Use a custom reference for the bundled synthetic data or a reference with a different sequence dictionary. A local gzip FASTA or ZIP containing one FASTA can also be selected directly in the experiment or IGV. NewPat extracts and indexes a private copy under its reference catalog. That copy remains available if you move the archive. Inside a ZIP, include one FASTA with the extension `.fa`, `.fas`, `.fasta` or `.fna`, optionally gzipped. Store that member unencrypted using the ZIP Stored or Deflate method.
- **Obtain a standard reference.** Choose the build and start its UCSC download. The download screen reports progress and accepts cancellation through indexing. When it shows **Registering reference**, publication has started and the catalog update runs to completion. After verification and indexing, the reference is available locally for both experiments and IGV. Allow about 1 GB of network traffic and at least 4.5 GB of free disk space per build for preparation. With the reference installed, subsequent selections work offline.
- **Check the variant.** The downloadable presets are the UCSC initial hg19 and hg38 FASTA releases with `chr`-prefixed names. A BAM aligned against a numbered-contig GRCh37 FASTA, for example, should use that file. The original hg19 mitochondrial sequence also differs from the GRC GRCh37 sequence. Choosing a build preserves input coordinates. [UCSC assembly conventions](https://genome.ucsc.edu/FAQ/FAQreleases.html) · [UCSC hg19 downloads](https://hgdownload.soe.ucsc.edu/goldenPath/hg19/bigZips/initial/) · [UCSC hg38 downloads](https://hgdownload.soe.ucsc.edu/goldenPath/hg38/bigZips/initial/)

NewPat verifies the full contents of a registered FASTA and its indexes when you select it or validate an experiment that uses it. Opening the picker uses a shorter check for large FASTAs. If NewPat reports a changed reference, confirm that the FASTA and indexes belong together and register them again.

NewPat checks the reference sequence against every row of its FAI and, for BGZF files, the block offsets in its GZI. New desktop experiments with BAM or CRAM inputs record SHA-256 fingerprints for these files. Opening IGV from an experiment verifies the selected files against the recorded fingerprints. If an input fingerprint is missing, IGV displays a warning. Choosing a different reference manually opens a separate selection.

## Find or reopen results

In **Experiments and results**, search by experiment name, sample or start date. You can paste the displayed local date and time, search by local time alone (`11:00`), or enter a recorded ISO date (`2026-11-15`). Use the status and marker filters to narrow the list.

Open a result to see its summary, module tables, plots and original files. Changing a site filter takes you to the first page of matches. Wait for the table to refresh before changing pages. Export the original file to work with all rows and stored values. You can export a single file or a ZIP of the results.

As new results arrive, NewPat keeps the selected sample or family in view, even if the list changes order. Changing language keeps the same selection. If the selection is missing or matches several results, NewPat shows a message and returns to the summary. Select the result again there. A search stays with its original table.

### Review loci after calling

For a new experiment with calling and at least one subsequent analysis, select **Review loci after calling** in **Review**. By default the analyses run automatically. With the option selected, NewPat checks the full plan, runs the callers and saves the counts. You can close the application. Open the completed calling experiment in the archive and choose **Review loci and continue**. Check the original family assignments and settings. The second experiment uses the saved tables and requires no new calling. Keep those tables and the other inputs for the selected analyses available. Both ways of reopening the counts retain the original assembly when known. A different assembly or a change to the original sample identifiers requires a new experiment. When choosing Fetal Sex after a pause, the desktop restores the maternal autosomal, X and Y tables.

For an existing run without a pause, open the completed experiment and select **New analysis from calling tables**. Choose prenatal CPI, postnatal CPI, Contamination or Fetal Sex. NewPat uses the recorded tables for each sample and step. Extra copies in the results folder cannot replace them. With three separate maternal tables, you can share the verified autosomal table with another analysis while keeping X and Y separate. Assign the required samples and family roles. In **Review**, select **Choose a table and analysis**, then tick the SNPs or DNPs to exclude. You can also start a new experiment with existing count tables.

For a CPI, select the pair or trio and confirm **Apply to this family**. Other families keep their own selections, even if they share a parent. NewPat excludes the selected sites from every participating count table that contains them, including the maternal counts used to estimate fetal fraction. For Contamination or Fetal Sex, choose **Apply selection** to filter the chosen input table for that calculation. Add an optional reason for each exclusion. **Reuse exclusions for this sample** copies a selection only when you choose to do so for the same sample, marker and table contents in this draft. Check the exclusions in the review screen before starting. The short PDF counts each excluded locus once per result. The detailed PDF includes the analysis, family or sample, marker type, coordinates and any reason. NewPat preserves the original tables. To audit a completed selection, open **Settings used** and check the [saved counts and coordinates](RUNS.md#manual-exclusions). A new experiment starts with all loci included. If a selection removes every locus from a required fetal-sex region, NewPat identifies the empty region. Revise the selection or continue the other analyses without this step.

### Export a PDF report

Open an experiment and choose **Export PDF report**. Select the results to include by analysis, sample or family, marker and panel. NewPat appends each selection to one PDF in the order shown. Five selected results produce five separate summary pages in the same file.

Every PDF page carries a short result reference. For SNP and DNP genotyping, match this reference to the sample selector in **Results** or to the PDF selection list. Both identify the sample by ID and filename, with the region when recorded. This distinguishes files with the same name and separate autosomal, X and Y results from a single sample. The detailed report repeats the selection under **Data sources**. Names can include Unicode codes for characters outside the PDF font.

- **Summary report** gives each selected result one A4 page, identifies its samples and explains the outcome in everyday language.
- **Detailed report** starts each result on a fresh page and includes its recorded measurements, available graphs and source table excerpts. Each section takes the pages it needs. When NewPat can link an informative site to the archived marker, original BAM or CRAM alignments and reference, the section can also include a local IGV view with genomic coordinates. Output tables alone cannot reconstruct aligned reads. Original tables in the archive contain all rows.
- **Summary and details** places each result’s summary immediately before its detailed section.

Choose **Save PDF** once. If saving fails, keep the report dialog open. It preserves the selection and report format. Check the error, then retry with a writable destination. For a failed [integrity check](#result-integrity-on-reopening-and-export), first recover the verified original.

Reports use the local archive and the current interface language. The detailed CPI report retains the recorded index and the reference limits available for the run. The summary distinguishes evidence in favour of or against paternity, an inconclusive comparison and information missing from the archive. Genotype and contamination analyses report their own measurements.

The prenatal CPI chart in the detailed PDF marks the verified median read threshold with a ring. For more than 120 thresholds, the chart shows separate points and states how many are shown. It keeps both endpoints, the lowest and highest values, the median threshold when available and both sides of crossings at zero and the verified reference limits. If these points exceed the limit, the PDF explains why the graph is omitted. Open the [interactive chart](#inspect-prenatal-cpi-curves) to inspect all thresholds.

For prenatal and postnatal CPI, Contamination and Fetal Sex, NewPat checks the summary against the fingerprint recorded when the run finished. If a summary has changed or is missing, the results view names the affected file and the corresponding case cannot be exported. Older archives that lack a fingerprint remain readable, with a verification notice in both the results view and the PDF.

Open **Settings used → Resources by phase** in a saved experiment to see the run limits, the workers assigned to each recorded phase and the reason for a reduction when available. For DNPcall and SNPcall, the [acquisition method](RUNS.md#acquisition-records) distinguishes direct access to the original BAM from a scan or an indexed copy of selected reads. The observed peak counts simultaneous tasks or samtools processes. Peaks from different phases can occur at different times. **At least** marks a lower bound from partial records. A missing measurement stays unavailable. Opening these details reads saved logs and leaves the original inputs untouched.

If another window changes the archive while you are viewing an experiment, NewPat checks that the next request still refers to the same experiment in the same folder. If the selection has changed, select the experiment again from the archive before reading tables, reusing inputs or exporting results.

If you replace a calling experiment’s folder while reviewing loci, reopen the intended experiment in **Experiments and results** and choose **Review loci and continue** again. A card in **Activity** can only open its own experiment. If another experiment now occupies the folder, removing the old card leaves the new result visible.

Use **Open existing results** to add an existing run folder to the archive. NewPat records its location. **Remove from list** hides that experiment at that location and leaves its files on disk. You can register that folder again. A result hidden by an older version may reappear if the previous list recorded only its folder. Remove it again to hide that specific experiment.

If NewPat cannot read an imported experiment, you can still open the other entries. Check the drive and the folder permissions, then reopen the archive. If `run.json` is missing, you can remove the reference. If access is denied, NewPat keeps the reference so you can recover it when access returns.

Once NewPat accepts a request to close, a pending file check cannot start a new analysis. If a stop request fails, check **Activity** and retry before closing.

If NewPat closes during calculation, reopen the application and check the run status. **Needs verification** means NewPat cannot determine whether the underlying process is still active. Wait for confirmation before relaunching or removing the entry. Completed output from one step may be available while the overall experiment is still incomplete. The [run guide](RUNS.md) explains how to inspect the runtime.

<a id="read-cpi-and-cpin-plots"></a>

## Read the result summary

Select the marker branch and the sample, pair or trio in **Experiments and results**. The summary describes the selected analysis. Keep different panels or site selections separate when comparing estimates.

| Analysis | Summary |
| --- | --- |
| DNP and SNP genotyping | Called and unassigned genotypes for the selected sample. The original tables identify calls as `0/0`, `0/1`, `1/1` or `NA`. In the tables, `NA` means the program could not determine the value. These modules produce the inputs for the parentage analyses. |
| Prenatal CPI | The log₁₀(CPI) at the median fetal read threshold for the selected pair and panel. New results record the full-precision decision value in `Log10_CPI_medianFF` alongside the three-decimal `CPI_medianFF` used in earlier exports. |
| Postnatal CPI | One CPI and log₁₀(CPI) for the selected trio, with its contributing site count. Open the per-site table to inspect quality filters, genotype combinations and PI values. When no sites qualify, both index fields are unavailable. For a supported estimate, the reference band compares the recorded log₁₀(CPI) with the two saved numeric limits. A value exactly on a limit is marked as such. |
| Contamination | Mean contamination and number of informative sites for the selected sample. An unavailable estimate is distinct from a measured zero. |
| Fetal sex | The desktop reports **Not assessable** if the percentage cannot be calculated or a minimum is missed. Review the reasons and the measured values against the saved thresholds. When all minima are met, the ratios determine the result. Missing or discordant ratios give **Undetermined**. The original measurements remain in the site tables and summary. |

The results screen and both PDF formats show the same conclusion for each pair or trio. At the default settings a log₁₀(CPI) below −4 gives **PATERNITY EXCLUSION**, a value from −4 through +4 gives **INCONCLUSIVE**, and a value above +4 gives **PATERNITY ATTRIBUTION**. **CPI NOT CALCULABLE** includes the reason when the calculation had no usable result.

Under **Parameters**, prenatal and postnatal CPI each have two independent options, both off by default. **Exclusion at the lower bound** applies when log₁₀(CPI) equals a negative lower limit. **Attribution at the upper bound** applies when it equals a positive upper limit. Zero remains inconclusive. The reference band uses square brackets for limits included in the inconclusive interval and parentheses for limits outside it. For example, (−4, +4] means that −4 gives exclusion and +4 remains inconclusive. [Command-line settings](USER_GUIDE.md#configure-cpi-interpretation) NewPat compares the estimate before display rounding. Two numbers that look identical after rounding can fall on different sides of a limit.

New postnatal calculations check the position relative to the limits using the original decimal frequencies and eligible locus contributions. For instance, an exact product of 10,000 follows the +4 rule even when the sum of logarithms in R falls just above or below +4. A genuinely higher or lower product stays on its own side. Reopening an older experiment leaves its saved result intact.

NewPat reads the verified settings saved with the analysis. When the archived settings predate both options, NewPat keeps both limits inconclusive. If only one of the two options is recorded, the interpretation is unavailable. For an older prenatal summary too close to a limit to classify after rounding, NewPat checks the recorded median threshold and verified curve. If these cannot resolve the result it asks the operator to rerun the analysis.

If the CPI summary is missing or differs from its archived SHA-256 digest, the case is unavailable for reporting. Older summaries without a recorded digest carry a warning. If the summary is readable but the thresholds in `scientific-settings.json` are missing or cannot be verified, the archive and both PDF formats show the recorded index with a warning and omit the threshold-based interpretation.

### Result integrity on reopening and export

For new experiments completed by the desktop or CLI, NewPat keeps a receipt in the installation’s data directory. It links the experiment identity and parameters to the engine inventory, which contains SHA-256 digests of the scientific outputs. NewPat checks the recorded output bytes on reopening, when preparing a report and before saving the PDF. For a completed experiment with a receipt, NewPat also checks the results before publishing a ZIP. If verification fails, any existing ZIP is preserved. You can still save readable originals individually.

If verification fails, check the warning and the file it identifies. Original files that are still readable remain accessible. **Export PDF report**, **Review loci and continue** and **New analysis from calling tables** are unavailable while the archive has an integrity warning. Reopen the verified original with its data directory or rerun the analysis from the inputs. [What to back up](RUNS.md#back-up-and-reopen-an-experiment)

If a table changes while the experiment is open, a new page, filter or row request can return you to the archive. Reopen the experiment to check the results again. If verification fails, open the table under **Original files** for diagnostics. A warning stays visible in the table and row dialogs. Tables with a recorded digest are checked against it. Older tables without a digest are checked for changes in file identity, size and timestamps within the open session.

Archives created before receipts were introduced retain their existing verification information. NewPat checks recorded genotype-table digests before showing the caller’s counts. If a stored prenatal curve fails verification, other readable cases remain available. When saving a PDF, the desktop checks the selected cases again and verifies the recorded digests of the detail tables used in the report. A historical archive with no receipt cannot establish independent provenance for its inventory.

## Inspect prenatal CPI curves

The HOM table lists sites where the fetus is presumed homozygous. An empty HOM table can accompany a curve calculated using HET sites. Choose **Open HET sites** to inspect the corresponding table for the selected pair and panel. If NewPat cannot identify a unique HET file, check **Original plots and files**.

Select the pair and panel. Each point represents a minimum fetal read count (`Iteration`). The index series gives `log_CPI` on a base-10 logarithmic scale. The site-count series gives the number of matching (`NotMismatch`) and mismatching (`Mismatch`) sites with a valid paternal index. The HET and HOM columns identify contributors in each group.

When both site counts are present, NewPat opens the combined view with three overlaid series. Read log CPI in black on the left axis and site counts on the right. Green shows matching sites and dashed orange shows mismatches. Lines connect consecutive integer thresholds with recorded values. Across pages the plot keeps the same scale. Choose **Separate views** to inspect the index and site counts in separate panels.

The vertical red dashed line marks the rounded median fetal read count for the selected pair and panel. The analysis uses the eligible HET sites for this count. The fetal fraction percentage is a separate measurement. The line appears only when the archived threshold matches a row in the verified curve. On a multipage curve, select **Go to median** to reach that row.

Hover over or click a point to see its recorded values. With the keyboard, press **Tab** to focus the plot, use the arrow keys to move between points, **Home** or **End** to reach the ends of the page, and **Esc** to dismiss the details.

Choose **Export HTML chart** and save the file outside the experiment archive. Open it in a browser with JavaScript enabled, even offline. It includes all pages of the selected curve, opens with the three series combined and also allows separate views. NewPat omits sample names, panel labels and local paths. Share the file only with people authorised to see the results. A notice identifies older experiments that lack an integrity receipt.

Interactive files are limited to 20,000 rows and 16 MiB each. The plot and detail table display 1,000 rows per page. For larger files, open the original results table or PDF.

## Inspect a postnatal trio

Select the trio and panel. The summary records a single postnatal CPI, its base-10 logarithm and the number of contributing loci (`N_sites`). Open the site table to inspect each locus's genotypes, inclusion or exclusion reason and PI contribution. A trio with zero contributing sites has no numerical CPI.

The PDF summary shows the final log₁₀(CPI) and interpretation. If the original scale gives zero or infinity while log₁₀(CPI) is finite, the desktop and PDF use the logarithm and explain the limitation. The detailed PDF includes the table of individual locus contributions, including sites excluded by the analysis. One export can contain up to 20,000 postnatal site rows and 16 MiB of those tables across all selected trios. If a detailed export exceeds either limit, select fewer trios or open the original site tables.

Interactive charts and HTML export are available only for prenatal CPI. If a historical postnatal experiment contains threshold tables, open or download them from **Original files**.

## Inspect alignments in IGV

While the viewer loads, NewPat temporarily disables the source controls. Wait for loading to finish before adding or removing tracks. You can leave the viewer during loading.

The fastest way to see reads is to start with a covered site. In a result table with coordinates and available BAM and FASTA inputs, choose **View in IGV**. To open your own files, use **IGV viewer** and select the reference genome and its tracks. The information button beside the viewer title opens the official introduction in your system browser. Your local tracks stay in the NewPat window. [About IGV](https://igv.org/doc/webapp/)

When you open an alignment from a result, NewPat checks the recorded sample and path, file identity, size and timestamps. It checks the SHA-256 digest when the experiment recorded one. For large inputs recorded without a digest this is a metadata check only. If the alignment has changed or an older experiment lacks the necessary identity records, restore the original or choose a track manually in IGV. Choosing a replacement manually clears the archived sample label.

| Input | Matching index |
| --- | --- |
| Reference FASTA (`.fa` or `.fasta`) | Its `.fai`. The reference picker verifies or prepares both `.fai` and `.gzi` for BGZF. |
| Sample BAM | Automatic by default. You can explicitly select a BAI for the entire BAM, including regions outside the calling panel. |
| Sample CRAM | NewPat builds a private full-file CRAI |

For a plain FASTA or indexed annotation, place its matching index alongside the file or select it explicitly. The BGZF reference picker verifies or prepares the required index pair. In automatic mode NewPat reads small BAM tracks in full. For larger BAMs and all CRAMs, the installed runtime scans the coordinate-sorted alignment and builds a private, whole-file CSI or CRAI for this viewer session. Preparation can take time on large files. The same index can be reused for navigation and report figures while its source identity matches. You can open the reference on its own; add an alignment track to view sample reads. A reported contig length mismatch calls for checking which reference assembly was used for alignment.

To supply an index, enable **Use my .bai (advanced)** on the BAM track and choose the file. The viewer checks it against the entire BAM before opening the track. A stale BAI can hide some or all reads in a region. A failed check blocks loading, so correct the selection or turn off the option. Saved sessions with this explicit choice are checked again on load. The viewer never infers consent from the analysis, a nearby file or an older session’s index path alone.

Select a chromosome from the list of names in the loaded reference. If both `1` and `chr1` are present, each opens its own sequence and alignments. Enter a locus in the form `chromosome:start-end`, then choose **Go to region**. For example, `1:100000-101000` describes the interval only if the reference uses `1` as a contig name. Coverage depends on your sample. Select `X` by name when the reference labels it `X`. While a region loads, you can type the next interval. Press Enter to search or Esc to restore the current coordinates.

The whole-genome overview shows the chromosomes. Use **Zoom in** on a covered region to see individual reads. The previous-region and overview controls return to an earlier view or the whole genome. Saving the IGV session records the local file configuration and view. IGV reads large local inputs by range.

## Settings and diagnostics

**Preferences** covers language, reduced motion, folders, scientific defaults and resource settings. The catalog explains scientific parameters, constants and formulas. **Environment and help** provides checks and diagnostic export, even when an experiment fails before producing results. To locate a run, use its open-folder action. Save diagnostics outside all experiment folders, including those you imported from another location.

Select **Check environment** to run a fresh check. The previous result clears while the check runs. If the check fails, NewPat shows guidance in the selected language and retains the technical details. After changing the virtual machine settings, run the check again.

**Check for updates** checks the selected channel separately. A newer release may lack a package for your system or installation method. NewPat then looks for another compatible release newer than your installed version. If none is available, it reports that the channel has no compatible update.

You can check for new versions while analyses run. Wait for all analyses to finish, including queued jobs, before downloading or installing a package. During download, verification and installation, NewPat blocks new analyses. If the update stops before the installer starts, you can retry it or return to your experiment. A verified package waiting for your confirmation does not block analyses. If the client closes while an analysis is starting, wait for the runtime check to finish. See [run recovery](RUNS.md) to check or stop a pending calculation.

On Ubuntu, if guided installation is unavailable, the update panel displays a command you can copy. Wait for every analysis to end and close all NewPat windows before running it.

After an unexpected shutdown, the runtime may still be processing an experiment. If NewPat cannot confirm that it has finished, select **Check environment** and retry the update once the runtime is available and the experiment has stopped. NewPat checks the previous experiment twice before releasing its reservation.

Cancel before confirming installation to keep using the current version. Once you confirm, wait for the package check and the installer request. If NewPat asks you to close the window, close it once. If verification fails, follow the error message before trying again.

If the downloaded file has changed or is missing, download it again. If the update channel changed in another session, check the current channel in Preferences and search again.

NewPat scans all release pages before comparing compatible versions. After reading each new page, it checks that the last release on the previous page is still in the same position. If a page is too large it retries with fewer entries, keeping the original time limit. If the check times out, pages overlap, the previous page ends with a different release or the client cannot verify a manifest, availability remains unknown. Retry the check later.

If the request fails, expand **Technical details**. Check your connection if GitHub is unreachable. If GitHub limits requests, try again later. [Installation and updates](DISTRIBUTION.md#operation-and-updates)

A diagnostic export contains selected metadata and size-limited logs. Logs can include sample names and local paths. Review the archive before sharing. Keep the original data files at their recorded locations if you plan to reopen them in NewPat.

The desktop runs in WebView2 on Windows, WKWebView on macOS and WebKitGTK on Ubuntu. The application communicates with its engine through a local loopback service. You open the installed application directly.
