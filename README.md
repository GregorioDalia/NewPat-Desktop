<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/branding/newpat-logo-dark.svg">
  <img src="assets/branding/newpat-logo.svg" alt="NewPat" width="335">
</picture>

# NewPat

NewPat is a desktop application for research on genetic markers and parentage. It calls genotypes at sites in a supplied SNP or DNP panel, estimates contamination and fetal sex, and calculates prenatal and postnatal combined paternity indices. In the desktop window you can set up an experiment, inspect read alignments in IGV, and export tables, plots and PDF reports.

Analyses run on your computer. NewPat packages R and samtools with the scientific engine. After you prepare the runtime, you can analyze local files offline. A command-line interface supports scripted runs using the same inputs and settings.

**Which version are you using?** The downloads below are for **0.9.100**, the stable release. Use its [published guides](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/README.md) with those installers. This branch documents **1.0 in development**. See the [draft release notes](docs/RELEASE_1.0.0.md) for changes and outstanding checks.

## Download

Choose your installer in the table below. For the newest version, GitHub provides the [latest stable release](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest), the [Windows online setup](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest/download/NewPat-Setup.exe) and the [matching SHA-256 checksums](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest/download/SHA256SUMS).

<details>
<summary>Finding an installer in the Assets list of another release</summary>

Use the version number from the tag in place of `<version>`. The complete Windows archive is `NewPat-<version>-Windows-complete.zip`. On macOS, choose `NewPat-<version>-macos-arm64.pkg` for Apple Silicon or `NewPat-<version>-macos-x86_64.pkg` for Intel. On Ubuntu, choose `newpat-desktop_<version>_amd64.deb`. Verify the file against `SHA256SUMS` from that same release.

</details>

## Installers by platform

| System | Download for NewPat 0.9.100 | How to install |
| --- | --- | --- |
| Windows 11 x64 or Windows 10 22H2 x64 (build 19045) | [NewPat-0.9.100-Windows-complete.zip](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-0.9.100-Windows-complete.zip) | [Extract the ZIP and run `1_INSTALL.cmd`](docs/WINDOWS_INSTALLER.md#complete-zip-installation) |
| Same Windows versions, online setup | [NewPat-Setup.exe](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-Setup.exe) | [Run the guided setup](docs/WINDOWS_INSTALLER.md#guided-setup) |
| macOS 14 or later, Apple Silicon (M-series) | [NewPat-0.9.100-macos-arm64.pkg](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-0.9.100-macos-arm64.pkg) | [Open the Apple Silicon package](docs/MACOS_INSTALLER.md#install-and-start) |
| macOS 14 or later, Intel | [NewPat-0.9.100-macos-x86_64.pkg](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-0.9.100-macos-x86_64.pkg) | [Open the Intel package](docs/MACOS_INSTALLER.md#install-and-start) |
| Ubuntu 24.04 LTS, x86_64 | [newpat-desktop_0.9.100_amd64.deb](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/newpat-desktop_0.9.100_amd64.deb) | [Install the DEB with APT](docs/LINUX_INSTALLER.md#install-and-start) |

The Windows ZIP contains the application and scientific runtime for 0.9.100. The online setup downloads the stable application package available when you run it.

[SHA-256 checksums for 0.9.100](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/SHA256SUMS) · [Release notes](docs/RELEASE_0.9.100.md) · [All files for 0.9.100](https://github.com/GregorioDalia/NewPat-Desktop/releases/tag/v0.9.100)

## What you can analyze

The following input options and results apply to the 1.0 development branch.

| Analysis | What to supply | What you get |
| --- | --- | --- |
| **DNPcall** | One or more BAM or CRAM alignments, an indexed reference FASTA, and a double nucleotide polymorphism (DNP) panel | Allele counts and genotypes per sample, summary tables and plots |
| **SNPcall** | A single nucleotide polymorphism (SNP) panel, plus a BAM or CRAM with an indexed FASTA or a pileup with base qualities and read names | Allele counts, genotype likelihoods, genotypes, indel statistics and plots |
| **Contamination** | SNP or DNP count tables with `REF` and `ALT` in each file, plus a matching coordinate panel | Per-site contamination estimates and a summary per sample |
| **Prenatal CPI** | Count tables for maternal cell-free DNA and the alleged father, sample pairings, and population allele frequencies | Fetal fraction and CPI, a curve across read thresholds, and separate contributions from putative heterozygous and optional homozygous fetal sites |
| **Postnatal CPI** | Mother, alleged father and child count tables, sample trios, and population allele frequencies | One CPI per trio, its base-10 logarithm and a table of included and excluded sites |
| **Fetal sex** | Maternal cfDNA from one sample, with DNP or SNP markers on autosomes and X, and SNPs on Y | Regional counts, available ratios, three site tables and a classification status |

For [fetal sex](docs/GUI.md#select-fetal-sex-inputs), choose DNP/DNP/SNP or SNP/SNP/SNP for autosomes, X and Y in the desktop wizard. A combined autosomal/X DNP table plus a Y SNP table also works. The desktop checks the filtered site counts and the median autosomal fetal fraction before interpreting the three ratios. The default minimum fraction is 0.5% for DNP and 2% for SNP.

The desktop includes GRCh37 and GRCh38 panels with matching population frequencies. You can replace individual files. Review the warning before using the bundled DNP frequencies, which are still under evaluation.

DNPcall and SNPcall can share alignments and feed separate analyses. For parentage, assign each family role explicitly and supply the matching population frequencies. Choose **Review loci after calling** to save counts and pause before downstream analyses. To reuse counts, open the completed experiment and select **New analysis from calling tables**. You can [exclude loci for the new calculation](docs/GUI.md#review-loci-after-calling) while preserving the original tables.

## Run your first experiment

**Try the demo.** Open **Environment and help → Open demo**. NewPat opens a draft for three simulated samples with DNP and SNP selected. Review the settings and choose **Start experiment**. Open **Experiments and results** when it finishes. Each caller should report three loci per sample, with 100 reads per locus. [Guida rapida in italiano](docs/QUICKSTART_IT.md) · [English desktop walkthrough](docs/GUI.md#try-the-shared-example)

Choose **Save example data** to get the files and instructions that match your installation. The published 0.9.100 package includes `synthetic-trio-v1`. The 1.0 branch uses `synthetic-trio-v2` with three sites on `chr1` for the autosomal CPI checks. Save each dataset in its own folder. [1.0 example ZIP](examples/newpat-synthetic-trio.zip) · [SHA-256 checksum](examples/newpat-synthetic-trio.zip.sha256) · [Try the example tables](docs/USER_GUIDE.md#plan-an-analysis-with-the-example-tables)

**Use your own files.** Open **New experiment**, select the sample BAM or CRAM files, the exact reference FASTA used for alignment and the panel for each caller. Review the configuration and start the experiment. You can reopen the results in the desktop window or read `run-report.html` in the run folder. [Choosing a reference genome](docs/GUI.md#choose-a-reference-genome) · [Reading run results](docs/RUNS.md)

For a DNP run from PowerShell, [locate the installed launcher](docs/USER_GUIDE.md#choose-your-launcher) for the ZIP or guided setup. Set `$newpat` as shown there and substitute your file paths.

```powershell
& $newpat dnp-call --bam "C:\Data\sample.bam" `
  --reference "C:\Data\genome.fa" --panel "C:\Data\dnp-panel.txt"
```

[Input formats and CLI examples](docs/USER_GUIDE.md) · [Code guide](docs/CODE_GUIDE.md) · [All guides](docs/README.md)

## Scientific methods

The calling and parentage modules use methods from [DNPcall](https://github.com/fravasini/DNPcall) and [NEWPAT](https://github.com/lpistacchia/NEWPAT). For the underlying methods, see [Pistacchia et al., *Bioinformatics Advances* (2025)](https://doi.org/10.1093/bioadv/vbaf209) on calling double-nucleotide polymorphisms and [D’Atanasio et al., *Genome Research* (2026)](https://doi.org/10.1101/gr.281702.125) on noninvasive prenatal paternity testing.

## License

NewPat is distributed under [GPL-3.0-or-later](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES.md) for the licenses and attributions of bundled components.
