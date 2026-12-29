# NewPat documentation

Use the guides for the build you have installed. The demo checks the same DNP and SNP counts in both versions.

| Version | Where to start |
| --- | --- |
| **0.9.100 · published** | [Release notes](RELEASE_0.9.100.md) · [Guides at the published tag](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/README.md). Use the examples saved by your installation. |
| **1.0.0 · test candidate** | [What changes in 1.0](RELEASE_1.0.0.md) · [Verify the installed build](DISTRIBUTION.md#identify-an-installed-build) · [Try the v2 example tables](USER_GUIDE.md#plan-an-analysis-with-the-example-tables). The guides below describe this branch. |

<a id="installare"></a>

## Install NewPat

Choose your file in the [installer download table](../README.md#installers-by-platform), then follow the guide for your system to prepare the local environment that runs R and samtools.

| Platform | Guide |
| --- | --- |
| Windows 11 x64 or Windows 10 22H2 x64 (build 19045) | [Windows setup, WSL2 and the complete ZIP](WINDOWS_INSTALLER.md) |
| macOS 14 or later, Apple Silicon or Intel | [macOS packages and Lima](MACOS_INSTALLER.md) |
| Ubuntu 24.04, x86_64 | [Ubuntu package and Docker Engine](LINUX_INSTALLER.md) |

[System requirements and package formats](DISTRIBUTION.md) · [Check a Windows installation with synthetic data](WINDOWS_INSTALLATION_TEST.md)

## Check the examples in 1.0

| What to try | Instructions | What to expect |
| --- | --- | --- |
| DNPcall and SNPcall | [Open demo](GUI.md#try-the-shared-example) · [Apri demo](QUICKSTART_IT.md#apri-la-demo) | Three sites per sample and marker type, 100 reads per site |
| Contamination and both CPI modules | [Use the v2 trio](USER_GUIDE.md#plan-an-analysis-with-the-example-tables) · [Contaminazione e CPI](QUICKSTART_IT.md#provare-contaminazione-e-cpi) | Maternal mean 4%, median fetal fraction 8%, postnatal CPI 8 |
| Fetal sex | [Two separate maternal cases](../tests/fixtures/fetal_sex/README.md) · [Sesso fetale](QUICKSTART_IT.md#sesso-fetale) | Both have too few informative autosomal and X sites for the default desktop thresholds |

## Analyze samples

| To do this | Read |
| --- | --- |
| Choose an analysis from the files you have | [NewPat at a glance](../OVERVIEW.md) |
| Set up experiments, reuse a profile, explore plots or inspect alignments in IGV | [Desktop guide](GUI.md) |
| Assign maternal cfDNA counts or call markers for autosomes, X and Y | [Fetal sex inputs](GUI.md#select-fetal-sex-inputs) |
| Reuse calling tables and review exclusions | [Review loci](GUI.md#review-loci-after-calling) · [Saved selections](RUNS.md#manual-exclusions) |
| Choose input files, assign family roles or run a workflow from the terminal | [Input formats, commands and workflows](USER_GUIDE.md) |
| Understand a rejected input or an output warning | [Input and output validation](INPUT_VALIDATION.md) |
| Check a formula, default, constant or allowed parameter range | [Scientific catalog](SCIENTIFIC_CATALOG.md) |
| Locate a result, log, sample mapping or incomplete run | [Run folders and records](RUNS.md) |
| Preserve an experiment or investigate an unavailable PDF | [Backup and reopening](RUNS.md#back-up-and-reopen-an-experiment) · [Export a report](GUI.md#export-a-pdf-report) |
| Check CPU and memory allocations or investigate an interrupted process | [Resources and memory](RESOURCES.md) |
| Measure execution time and resource use | [Performance diagnostics](PERFORMANCE.md) |

## Development and verification

| To do this | Read |
| --- | --- |
| Find the source for a screen, a formula or a test | [Code guide](CODE_GUIDE.md) |
| Trace a workflow from the desktop client to the scientific engine | [Architecture](ARCHITECTURE.md) · [Workflow contract](WORKFLOW_CONTRACT.md) · [Engine interface](../engine/README.md) |
| Check a scientific module, its inputs and the evidence for its results | [Scientific components](../scientific/README.md) · [Scientific CI checks](CI_CD.md#scientific-checks) · [Validation worksheet](VALIDATION.md) |
| Review a change, qualify an installer set or publish an accepted release | [CI and packaging](CI_CD.md) · [Installer acceptance](INSTALLER_ACCEPTANCE.md) · [Publication procedure](../.github/RELEASE.md) |
| Record a first launch or scientific review against a specific build from 1.0.0 onward | [Observation forms](INSTALLER_ACCEPTANCE.md#candidate-observations) · [Remaining verification](ROADMAP.md#follow-up-verification) |
