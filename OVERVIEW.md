# NewPat at a glance

Choose an analysis from your starting files. This table covers the [1.0.0 test candidate](docs/RELEASE_1.0.0.md). For an installation from the published downloads, see the [0.9.100 overview](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/OVERVIEW.md).

To try NewPat with the bundled samples, open **Environment and help → Open demo**. [Guida rapida in italiano](docs/QUICKSTART_IT.md) · [English demo instructions](docs/GUI.md#try-the-shared-example)

| Starting material | Action | Result |
| --- | --- | --- |
| Aligned reads in BAM or CRAM files | Run DNPcall or SNPcall with the reference FASTA and the appropriate marker panel | A count table and genotypes for each sample |
| A single-sample pileup with read names | Run SNPcall with the SNP panel | SNP counts, likelihoods and genotypes |
| SNP or DNP count tables with both `REF` and `ALT` | Run Contamination with a matching coordinate panel | Per-site estimates and a per-sample summary |
| Maternal cfDNA and alleged-father counts | Assign a prenatal pair and supply population frequencies | Fetal fraction estimates and a combined paternity index |
| Mother, alleged father and child counts | Assign a postnatal trio and supply population frequencies | Per-site and combined paternity indices |
| Maternal cfDNA alignment or counts for autosomes, X and Y | Choose **Fetal sex** and select a marker set for that sample | Regional counts, available ratios, three site tables and the classification status |

Both callers can share BAM or CRAM files and the exact local FASTA. Use the bundled GRCh37 or GRCh38 panels or supply your own. Check the highlighted REF + ALT sums and confirm your choice before using the bundled DNP frequencies. To calculate a CPI, choose the analysis, assign the family roles and supply matching frequencies.

For [fetal sex](docs/GUI.md#select-fetal-sex-inputs), choose DNP/DNP/SNP or SNP/SNP/SNP for autosomes, X and Y in that order. A combined autosomal/X DNP table plus a Y SNP table also works. The desktop checks the filtered site counts and median autosomal fetal fraction before interpreting the three ratios. [Compare the two worked cases](tests/fixtures/fetal_sex/README.md) with their original tables.

Choose **Review loci after calling** to save counts and pause before downstream analyses. To reuse counts, open a completed experiment and select **New analysis from calling tables**. [Review the loci](docs/GUI.md#review-loci-after-calling) before starting. Exclusions affect the selected calculation and leave the source tables intact.

To compare runs, save a named parameter profile and reuse it when setting up another experiment. Each experiment keeps its own input selection, progress and results. Open **Experiments and results** for the tables, or use **View in IGV** on a covered site to inspect its reads when the BAM or CRAM and reference are available. [Results and run records](docs/RUNS.md)

[Check example results](docs/USER_GUIDE.md#check-the-plan-and-the-results) · [Installation](docs/DISTRIBUTION.md) · [Input formats and command-line examples](docs/USER_GUIDE.md) · [All guides](docs/README.md)
