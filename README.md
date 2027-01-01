<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/branding/newpat-logo-dark.svg">
  <img src="assets/branding/newpat-logo.svg" alt="NewPat" width="335">
</picture>

# NewPat

NewPat is a desktop application for genetic marker and parentage research. It calls SNPs and DNPs, estimates contamination and fetal sex, and calculates prenatal and postnatal combined paternity indices (CPI). Inspect reads in IGV, compare results and export tables, plots and PDF reports.

Analyses run locally using the bundled R and samtools environment. After setup you can work offline with local inputs. A [command-line interface](docs/USER_GUIDE.md) supports scripted analyses.

| Version | Start here |
| --- | --- |
| **0.9.100 · stable** | [Download an installer](#installers-by-platform) · [Published guides](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/README.md) · [Guida rapida in italiano](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/QUICKSTART_IT.md) |
| **1.0.0 · test candidate** | [What changes](docs/RELEASE_1.0.0.md) · [English desktop guide](docs/GUI.md) · [Guida rapida in italiano](docs/QUICKSTART_IT.md) · [Identify a review build](docs/DISTRIBUTION.md#identify-an-installed-build) |

The installers below deliver the stable application. The analysis options and examples on this branch describe 1.0, which still requires [installer testing and scientific review](docs/ROADMAP.md#follow-up-verification).

## Download

Choose your installer in the table below. For the newest version, GitHub provides the [latest stable release](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest), the [Windows online setup](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest/download/NewPat-Setup.exe) and the [matching SHA-256 checksums](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest/download/SHA256SUMS).

<details>
<summary>Finding an installer in the Assets list of another release</summary>

Use the version number from the tag in place of `<version>`. The complete Windows archive is `NewPat-<version>-Windows-complete.zip`. On macOS, choose `NewPat-<version>-macos-arm64.pkg` for Apple Silicon or `NewPat-<version>-macos-x86_64.pkg` for Intel. On Ubuntu, choose `newpat-desktop_<version>_amd64.deb`. Verify the file against `SHA256SUMS` from that same release.

</details>

## Installers by platform

| System | Download for NewPat 0.9.100 | How to install |
| --- | --- | --- |
| Windows 11 x64 or Windows 10 22H2 x64 (build 19045) | [NewPat-0.9.100-Windows-complete.zip](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-0.9.100-Windows-complete.zip) | [Extract the ZIP and run `1_INSTALL.cmd`](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/WINDOWS_INSTALLER.md#complete-zip-installation) |
| Same Windows versions, online setup | [NewPat-Setup.exe](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-Setup.exe) | [Run the guided setup](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/WINDOWS_INSTALLER.md#guided-setup) |
| macOS 14 or later, Apple Silicon (M-series) | [NewPat-0.9.100-macos-arm64.pkg](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-0.9.100-macos-arm64.pkg) | [Open the Apple Silicon package](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/MACOS_INSTALLER.md#install-and-start) |
| macOS 14 or later, Intel | [NewPat-0.9.100-macos-x86_64.pkg](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/NewPat-0.9.100-macos-x86_64.pkg) | [Open the Intel package](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/MACOS_INSTALLER.md#install-and-start) |
| Ubuntu 24.04 LTS, x86_64 | [newpat-desktop_0.9.100_amd64.deb](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/newpat-desktop_0.9.100_amd64.deb) | [Install the DEB with APT](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/LINUX_INSTALLER.md#install-and-start) |

The Windows ZIP contains the application and scientific runtime for 0.9.100. The online setup downloads the stable application package available when you run it.

[SHA-256 checksums for 0.9.100](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/SHA256SUMS) · [Release notes](docs/RELEASE_0.9.100.md) · [All files for 0.9.100](https://github.com/GregorioDalia/NewPat-Desktop/releases/tag/v0.9.100)

## What you can analyze

Start from [aligned reads or existing count tables](OVERVIEW.md). For BAM or CRAM, select the exact reference used for alignment. The desktop can prepare a local FASTA from gzip or a ZIP with one FASTA. Match the reference and the panel coordinates to the same assembly.

| Analysis | What to supply | What you get |
| --- | --- | --- |
| **DNPcall** | One or more BAM or CRAM alignments, a reference FASTA, and a double nucleotide polymorphism (DNP) panel | Allele counts and genotypes per sample, summary tables and plots |
| **SNPcall** | A single nucleotide polymorphism (SNP) panel, plus a BAM or CRAM with a reference FASTA or a single-sample pileup with base qualities and read names | Allele counts, genotype likelihoods, genotypes, indel statistics and plots |
| **Contamination** | SNP or DNP count tables with `REF` and `ALT` in each file, plus a matching coordinate panel | Per-site contamination estimates and a summary per sample |
| **Prenatal CPI** | Count tables for maternal cell-free DNA and the alleged father, sample pairings, and population allele frequencies | Fetal fraction and CPI, a curve across read thresholds, and separate contributions from putative heterozygous and optional homozygous fetal sites |
| **Postnatal CPI** | Mother, alleged father and child count tables, sample trios, and population allele frequencies | One CPI per trio, its base-10 logarithm and a table of included and excluded sites |
| **Fetal sex** | Maternal cfDNA from one sample, with DNP or SNP markers on autosomes and X, and SNPs on Y | Regional counts, available ratios, three site tables and a classification status |

- **Panels.** Use the [bundled GRCh37 or GRCh38 files](docs/GUI.md#choose-bundled-panels) or your own panels and matching frequencies. Check REF + ALT before confirming the bundled DNP frequencies. The CPI reports flag contributing sites whose frequencies do not sum to one.
- **Families.** Assign the sample roles for each pair or trio. For CPI from alignments, use autosomal panels (chromosomes 1–22). For [fetal sex](docs/GUI.md#select-fetal-sex-inputs), choose DNP/DNP/SNP or SNP/SNP/SNP for autosomes, X and Y in that order.
- **Reusing counts.** DNPcall and SNPcall can share alignments. Choose **Review loci after calling** to pause before the downstream analyses. To start from completed calls, use **New analysis from calling tables**. [Review exclusions](docs/GUI.md#review-loci-after-calling) for each family or sample. NewPat keeps the original tables.

## Run your first experiment

1. Open **Environment and help → Open demo**. Review the three simulated samples, then choose **Start experiment**.
2. In **Experiments and results**, check both **DNP** and **SNP**. Each should show three sites per sample. At every site expect 96 REF and 4 ALT reads for `mother`, and 50 REF and 50 ALT for each of `father` and `child`.
3. To test Contamination and both CPI modules, use **Save example data** and follow the README in the saved folder. [Expected results for the v2 trio](docs/USER_GUIDE.md#check-the-plan-and-the-results) · [Esempio in italiano](docs/QUICKSTART_IT.md#provare-contaminazione-e-cpi)
4. For fetal sex, use the [separate maternal examples](tests/fixtures/fetal_sex/README.md). The demo trio contains only autosomal sites. The maternal examples illustrate why the desktop can report **Not assessable** even when the native table contains F or M.

Use the files saved by your installation. Keep `synthetic-trio-v1` from 0.9.100 and `synthetic-trio-v2` from this branch in separate folders. The v2 trio uses three sites on an artificial `chr1`. [1.0 example ZIP](examples/newpat-synthetic-trio.zip) · [SHA-256 checksum](examples/newpat-synthetic-trio.zip.sha256)

**For your own data**, choose **New experiment** and review the [inputs](docs/USER_GUIDE.md#input-formats-and-examples) and [reference](docs/GUI.md#choose-a-reference-genome). Read the results in the desktop or open `run-report.html` in the run folder. [Back up an experiment](docs/RUNS.md#back-up-and-reopen-an-experiment) before moving it.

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
