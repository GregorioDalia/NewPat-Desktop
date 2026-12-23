# Verification priorities

NewPat development centers on the reproducibility of research results and the operation of the local analysis environment.

| Area | What to verify |
| --- | --- |
| Scientific results | Compare tables, counts and unrounded values with declared reference results. Record input data, settings and acceptance criteria for representative cases. |
| Workflow integrity | Trace sample identities, family roles and effective settings to the correct outputs. Check records after cancellation, failure and recovery. |
| Performance | Use identical inputs and resource limits. Measure BAM acquisition, R calculation and full elapsed time separately. Compare scientific results before interpreting a timing difference. |
| Platform support | Exercise installation, launch, update and recovery on Windows, Ubuntu, and both Apple Silicon and Intel Macs. Associate each observation with its package and system. |
| Desktop usability | Walk through sample selection, validation, progress, results and diagnostic export in the supported interface languages. Check that error messages identify the next action. |

## Published in 0.9.100

NewPat 0.9.100 was published on 28 November 2026. Installer build #120 supplied the Windows complete ZIP and online setup, native packages for Apple Silicon and Intel Macs, and the Ubuntu AMD64 package. The acceptance record identifies the distributed source commit (`9bdfcc6`), package hashes and checks performed. [Release and downloads](https://github.com/GregorioDalia/NewPat-Desktop/releases/tag/v0.9.100) · [Installer build #120](https://github.com/GregorioDalia/NewPat-Desktop/actions/runs/46177708909) · [Acceptance record](https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v0.9.100/desktop-acceptance.json)

The Windows 11 and Apple M1 field measurements used build `864020e`. The release notes identify the shared scientific engine, the guest allocations and the desktop changes made after those measurements. The acceptance record lists deferred Windows and Ubuntu desktop scenarios and pending domain review. It records no final-build Lima VM test on either Mac architecture. [Field measurements](RELEASE_0.9.100.md#field-measurements)

## Follow-up verification

The [1.0 draft notes](RELEASE_1.0.0.md) describe the behavior implemented on the integration branch. Use the [installed observation forms](INSTALLER_ACCEPTANCE.md#candidate-observations) to record checks against the final installer set. Historical timings and CI results keep their original scope.

| Area | What to check next |
| --- | --- |
| Native macOS runtime | Exercise first launch and analysis from the candidate PKG for each Mac architecture. Record the guest, R and samtools architectures. On Apple Silicon verify the ARM64 path with Rosetta disabled. |
| Automatic resources | Check the automatic allocation against the CPU and RAM available inside Lima, the input workload and the demands of other experiments. Measure acquisition and R processing separately. On Windows 11 and Apple Silicon, compare peak memory, effective worker overlap and wall time against the baseline for that platform. |
| Performance qualification | Compare future builds with 0.9.100 using the same synthetic 1-, 2- and 4-BAM suite and a representative multi-BAM workload on the same physical Mac. Fix inputs, settings and VM allocation. Report repeated end-to-end and phase times, observed workers, peak memory and scientific agreement. Use the Mac baseline to set an improvement target before tuning. [Mac benchmark](MACOS_INSTALLER.md#compare-worker-settings-on-an-apple-silicon-mac) |
| Scientific qualification | Review all six modules against reference results and representative cases. For prenatal and postnatal CPI retain coverage of the revised models. For fetal sex check DNP/DNP/SNP and SNP/SNP/SNP from alignments and tables, including the combined autosomal/X DNP input with Y SNP counts. Check the regional minima, the median autosomal fetal fraction at each marker-specific threshold, missing regions and endpoint cases. Compare results with known cases and across both marker sets where both are assessable. Check legacy records separately. Apply the existing filters to the supplied specificity-validated sites. Compare all four output tables for each published maternal example. [Postnatal CPI references](https://github.com/lpistacchia/NEWPAT/tree/97c4eb5f7a901d0435b950c3e2a52a8bd7eae9d4/CPI_postnatal/examples) · [Fetal sex references](https://github.com/lpistacchia/NEWPAT/tree/dde1a759e4b994a42ec9c9651f896394c546b109/Fetal_sex/examples) |
| Installation and experiment recovery | Qualify direct downloads, first launch and recovery of a NewPat session. Verify that completed, interrupted and active experiments remain distinguishable after an application or VM restart. |

Check the [CPI boundary rules](GUI.md#read-the-result-summary) in the archive and PDF for prenatal and postnatal results. The default inconclusive interval includes −4 and +4. Test all four combinations of endpoint settings with exact values and values on either side of each limit. Check older rounded summaries separately.

For Contamination, [check imported SNP and DNP counts](INPUT_VALIDATION.md#file-requirements) with `REF`, `ALT` or both missing. Even with a complete panel, NewPat must identify the file and missing columns before estimating contamination.

### Decisions awaiting domain review

| Topic | What remains to decide |
| --- | --- |
| Postnatal CPI at a threshold | Agree on the interpretation when the exact product is on a threshold but the recorded sum of logarithms is just above or below it. A rounded display value alone cannot establish equality. Keep genuinely distinct values on their respective sides of the limit. [Boundary review](https://github.com/GregorioDalia/NewPat-Desktop/issues/111) |
| DNP population frequencies | Verify the flagged REF and ALT sums before distribution, especially sums above one. Keep original frequencies and review the signed deviations separately from the Other read filter. |
| Representative data | When the synthetic family datasets are ready, agree on expected results and acceptance criteria per condition. Include known mixtures, related and unrelated comparisons, low fetal fractions, controls and contamination. Record the observed coverage in the [validation worksheet](VALIDATION.md). |

Scientific reference implementations, analytical test cases and domain review serve different purposes. Record which comparison you performed and the evidence it supports. For an issue, include the software version, platform, expected behavior, observed behavior and the smallest input that reproduces it. The package acceptance process records which checks ran on an installer and which observations came from a physical device.

[Scientific components](../scientific/README.md) · [Technical and domain validation](VALIDATION.md) · [Performance measurements](PERFORMANCE.md) · [Installer acceptance](INSTALLER_ACCEPTANCE.md)

### Select the build for testing

Before starting the full installer build, record the decisions and evidence for the same source revision.

| Item | Evidence to retain |
| --- | --- |
| Postnatal CPI interpretation | Record the agreed equality rule and compare the desktop and PDF at both limits, including custom limits and archived results. |
| Panel and frequency review | Confirm the original DNP files or record the replacements. If an input changes, update the catalog hashes, recheck all three cutoffs in both assemblies and reconcile the [English](GUI.md#choose-bundled-panels) and [Italian](QUICKSTART_IT.md#scegliere-i-pannelli-predefiniti) counts. |
| Scientific comparisons | Agree on the expected results and acceptance criteria for each [representative condition](VALIDATION.md#reproducible-comparisons-for-family-wgs-cases). Record results only after the actual run. |
| Application identity | Confirm the icon and the numeric version in both the client and package metadata. Match the versioned release notes and distribution inventory to the chosen source. Keep stable download links on the published release. |
| Examples and guides | [Check the six modules](VALIDATION.md#check-all-six-modules-with-the-examples) and run the [documentation and package checks](../.github/RELEASE.md#finalize-documentation-for-each-release). |
| CI and source revision | Record the full commit and successful required check, including both macOS client architectures. Linux ARM64 scientific checks and the macOS ARM64 client cover different execution environments. |

Use the [review build procedure](../.github/RELEASE.md#1-build-the-candidate) to identify the installer run, attempt and package digests. If the source changes, review the affected evidence before selecting the replacement build.

## Final installer checks

Install on a fresh account, launch through the normal shortcut, complete the demo, reopen it and verify its counts. Record the application, data and runtime paths locally. Record the package checksum and source commit in the review. Exercise the ZIP and EXE separately on Windows 10 and 11. Check the payload the EXE actually downloaded. On Ubuntu check the regular account's access to Docker and the saved files. On each Mac architecture record the native guest and scientific image. Repeat the checks against the downloadable release assets when publishing.
