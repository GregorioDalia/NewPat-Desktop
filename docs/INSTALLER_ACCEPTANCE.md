# Installer acceptance for research releases

Acceptance identifies a specific source commit, installer build and set of package checksums for Windows x64, Ubuntu 24.04 x86_64, macOS Intel and macOS Apple Silicon. Record automated checks, observations on actual devices and scientific domain validation separately.

## Research distribution

A research release requires successful applicable CI and installer checks, matching package identities and a reviewed account of source changes and evidence. From 1.0.0, installed upgrade trials are mandatory. The other desktop scenarios allow explicit deferral. A stable release is the official distribution channel. It does not, by itself, establish fitness for any specific scientific or clinical use.

Use a successful **Installers (review build)** with a passing `installer-required` job. Build the integrated source commit or merge its release branch so that the exact built commit remains an ancestor of `main`. Collect the EXE, DEB, both PKGs, installer set evidence and scientific archive identities from the same run. Keep the build ID and checksums. See the [release procedure](../.github/RELEASE.md) for verifying and publishing the reviewed bytes.

Numeric builds from 1.0.0 onward require **schema 9** on both distribution channels. Keep historical records in their original schema. The [candidate observations](#candidate-observations) below replace the two Mac status fields, the fixed list of six deferrals and the single pending domain status of schema 7.

| Acceptance field | Evidence to record |
| --- | --- |
| `version`, `source_commit`, `build_run_id`, `publication_channel` | Candidate version, exact commit, build and intended channel. |
| `installer_manifest_sha256`, `scientific_archive_sha256` | Installer manifest and common scientific archive digests. |
| `windows_installer_sha256`, `linux_installer_sha256`, `macos_arm64_installer_sha256`, `macos_x86_64_installer_sha256` | The four installer identities. |
| `windows_zip_sha256`, `windows_payload_sha256` | The Windows complete ZIP and the payload used by the guided installation. |
| `decision`, `scope`, `review` | Reviewed `accepted-for-research` decision, reviewer, UTC date and HTTPS evidence. The scope from 1.0.0 is `research-use`. Historical records retain `pre-1.0-research`. |
| `observed_baseline` | Actual observed commit and evidence, labeled `historical-platform-evidence`. |
| `observed_baseline.source_comparison_scope`, `reviewed_source_changes` | `reviewed-operative-changes-with-versioned-scientific-models-v1` and ordered path plus before/after hashes, using null for additions/removals. |
| `qualification_evidence_sha256`, `linux_clean_install_check_sha256` | Permanent candidate evidence and the Ubuntu clean-install report for 0.9.99 onward, including releases from 1.0.0. Earlier records with an Ubuntu upgrade check use `linux_upgrade_check_sha256`. |
| `macos_arm64_scientific_archive_sha256`, `macos_arm64_runtime_image` | In schema 9, the native archive and immutable image from the Apple Silicon installer. The shared archive describes AMD64. |
| `scientific_equivalence` | Caller reference commit, report path, report digest and immutable image ID. |
| `scientific_analysis_qualification` | Upstream NEWPAT commit, path/hash for `five-module-qualification.json` and the same immutable image ID. |
| `desktop_validation`, `domain_validation` | In schema 9, separate lists of observations for each device scenario and each scientific module. |

The caller report covers 17 cases against the frozen 0.8.5 DNP implementation and SNPcall 2.0 for SNP. It compares exported tables, unrounded R values and plot checks, including serial/parallel rendering. For 0.9.10 the downstream report uses frozen NEWPAT commit `c753afc4be62dfc0b81b8cb683a6e850516f5ffd`, independent analytical fixtures and explicit numerical tolerances. Its 86 R runs include 16 upstream comparisons and 54 batch runs for 2/3/5 families or samples, both marker types and serial/auto/two-worker configurations. Verify included sources, helpers, fixtures, sample identities, effective settings, preserved inputs and worker budgets. The aggregate result is in `scientific-equivalence-check.json`. The two report identities also appear in `release-provenance.json`.

Starting with 0.9.10, acceptance also verifies the archived `native-r.json` against the suite sources and scientific manifest at the build commit. A missing report, an incomplete or failed suite, or mismatched source digests blocks acceptance.

## Candidate observations

For an Italian checklist organized by platform, see the [1.0.0 field test guide](COLLAUDO_1.0_IT.md).

Start from the installer set and numeric run ID of one full review build from 1.0.0 onward. Use a separate form for each machine, scenario or scientific review. Keep working files outside the repository. The maintainer can assemble these forms from the testers' reports.

| Desktop scenario | Installation to exercise |
| --- | --- |
| `windows_10_zip_first_launch`, `windows_11_zip_first_launch` | Complete ZIP on Windows 10 22H2 x64 and Windows 11 x64, respectively. |
| `windows_10_bootstrap_first_launch`, `windows_11_bootstrap_first_launch` | Online EXE on each Windows version. Check the actual downloaded payload. A reused EXE may have selected an earlier stable release. |
| `ubuntu_first_launch` | Ubuntu Desktop 24.04 x86_64 with the reviewed DEB. |
| `macos_arm64_first_launch`, `macos_x86_64_first_launch` | macOS 14 or later with the native Apple Silicon or Intel PKG. Record the guest and R architectures and the Rosetta setting in the report. |
| `macos_arm64_reinstall_removal`, `macos_x86_64_reinstall_removal` | Reinstall and remove each native package. Verify retained runs, data and unrelated resources. |
| Six [Windows and Ubuntu scenarios](#recording-desktop-tests) | Windows 11 guided setup and Ubuntu 24.04 DEB, including clean setup, coexistence, repair and removal. |

For each first launch, record the initial environment, installation, ordinary account launch, runtime preparation, diagnostics, self-tests, known outputs and reopening. Use the procedures below. Keep CI fixtures, preview packages, earlier installations and source runs separate from these observations.

For a domain review use the module key `dnp-call`, `snp-call`, `contamination`, `cpi` (prenatal), `cpin` (postnatal) or `fetal-sex`. Record the reviewer, protocol, data scope, criteria, expected and observed results. Only the domain reviewers can supply the scientific judgment. Automated comparisons never fill these entries.

### Installed upgrade trials

Schema 9 replaces the unreleased schema 8 draft. Regenerate draft forms against the reviewed installer set. In addition to the 15 scenarios above, submit one or more successful observations for **each** of these seven routes. Neither deferral nor a Windows Server fixture qualifies.

| Checks | Versioned update file to measure |
| --- | --- |
| `windows_10_zip_upgrade`, `windows_11_zip_upgrade` | Complete ZIP |
| `windows_10_bootstrap_upgrade`, `windows_11_bootstrap_upgrade` | Downloaded Windows payload ZIP. Also record the reusable EXE with the candidate form. |
| `ubuntu_upgrade` | Ubuntu 24.04 DEB |
| `macos_arm64_upgrade`, `macos_x86_64_upgrade` | PKG for the installed architecture |

1. Use isolated accounts and synthetic data. For **1.0.0**, install the exact candidate first and exercise an update to a separately built higher version such as 1.0.1. For **every subsequent review**, start from an installed version at or above 1.0.0 and update to the exact candidate. Compare numeric components. Include a skipped patch when available. Keep both source IDs, installer sets, package digests and build references in the reviewed report.
2. Open the installed GUI. Select non-default preferences, a reference, a completed local experiment, an imported experiment and one experiment already blocked by integrity checks. Identify immutable original files in each. Record the **before** snapshot.
3. Start the update from the GUI. Record the transport as `published` for the official feed or `staged` for a controlled prepublication trial. In the latter case use an isolated test environment with the [reviewed delivery inputs](#prepare-a-staged-trial) and record the setup and target hashes in the report. Never substitute the application, the package verifier or the OS installer. A staged trial makes no claim about public delivery.
4. Interrupt before activation, for example by cancelling the verified update. Reopen the previous version and record the **recovered** snapshot. Check the original version, commit, retained files and activation state. Retry from the GUI and complete the update, including an OS prompt, manual PKG step or reboot when applicable. Reopen from the normal shortcut. Record the **after** snapshot from the newly active installation.
5. Verify the selected preferences and reference, reopen the local and imported results, then check that the previously blocked result still cannot be reused or exported. An unsuccessful, incomplete or unmeasured trial must stay in the draft. A pass requires all seven observation flags, an unchanged aggregate of the four files and a real change of version, commit and versioned package.

Capture once per phase. This example uses a Windows ZIP. Replace all paths with measured files, changing the active manifest and update package for the final phase. Keep the four retained files fixed. Use `macos-manifest.json` on macOS and `installer-manifest.json` elsewhere.

```bash
python .github/scripts/upgrade_snapshot.py --check windows_11_zip_upgrade \
  --manifest /active/app/.distribution/installer-manifest.json \
  --update /checked/NewPat-1.0.0-Windows-complete.zip \
  --local-result /local/output.txt --imported-result /import/output.txt \
  --blocked-result /blocked/output.txt --reference /inputs/reference.fa \
  --output /review/before.json
```

Use **the same pair of builds** for all seven routes. The candidate file options always refer to the **reviewed build**, including when it is the starting version. Supply the other installer set and its run ID independently. For 1.0.0 this is the newer target from a second successful full review build. Keep its evidence available through publication. For later versions use an earlier accepted release from 1.0.0 onwards. Its published `installer-set-check.json` and committed acceptance record remain usable after the CI artifacts expire.

```bash
python .github/scripts/release_acceptance.py \
  --installer-set /candidate/installer-set-check.json --run-id BUILD_RUN_ID \
  --companion-set /other/installer-set-check.json --companion-run-id OTHER_RUN_ID \
  --form windows_11_zip_upgrade \
  --upgrade-snapshots /review/before.json /review/recovered.json /review/after.json \
  --package-file /candidate/candidate.zip --installed-manifest /candidate/installer-manifest.json \
  --output /review/windows-upgrade.json
```

Measure the three phases separately and retain the actual installed candidate manifest before replacing it. The import checks the two versions, commits, route-specific package hashes and recovery of the original version. A change to retained files can be recorded as a failure and blocks a pass. Complete the transport, individual checks and result yourself. Use the same `--companion-set` and `--companion-run-id` arguments when assembling or checking a draft containing upgrade forms. Regenerate older drafts missing `upgrade_companion`. The tools cannot grant a pass.

### Prepare a staged trial

Check each installer set against its original review run. Place the six target files (EXE, payload, complete ZIP, DEB and both PKGs) in one directory and allow space for a separate copy. Use the actual numeric run IDs.

```bash
python .github/scripts/stage_upgrade.py \
  --start-set /start/installer-set-check.json --start-run START_RUN_ID \
  --target-set /target/installer-set-check.json --target-run TARGET_RUN_ID \
  --packages /target/packages --channel testing --output /review/new-trial
```

The command verifies all six copies using the publication code. It writes four update manifests and `trial.json` with the build identities and feed hashes. **Record the printed SHA-256 separately on the review machine** and substitute that value for `HASH` below. Never derive the expected value from the delivered copy. Recreate any earlier trial missing the per-architecture starting archive identities.

### Launch the installed GUI for a staged trial

Use a reviewed source checkout outside the installation and the delivery folder. Run with a dedicated, unprivileged test account, a prepared starting installation and an initially empty update cache. Keep the staged files private and separate from user data. The helper is external to the installed package. It runs the installed GUI with a session-only local transport. Only the repository, release list and tag responses are simulated. The client reads the pinned manifests, verifies the downloaded package and uses its normal confirmation and OS handoff. No public release, HTTP mirror or permanent feed setting is needed.

On Ubuntu 24.04 run the following command.

```bash
/usr/bin/python3.12 -I -B .github/scripts/launch_upgrade_trial.py \
  --app /opt/newpat-desktop --trial /review/new-trial --sha256 HASH
```

On either Mac architecture use the installed interpreter and close the app before installing the verified PKG.

```bash
resources=/Applications/NewPat.app/Contents/Resources
"$resources/python/bin/python3.12" -I -B .github/scripts/launch_upgrade_trial.py \
  --app "$resources/app" --trial /review/new-trial --sha256 HASH
```

On Windows 10 or 11, select **one** starting installation. For an unpublished bootstrap build, install the reviewed EXE with `/NEWPATPACKAGE=`, `/NEWPATVERSION=`, `/NEWPATSOURCE=`, `/NEWPATSHA256=` and `/NEWPATSIZE=` set to the absolute payload path, version, commit, ZIP digest and byte count from the reviewed starting build. Omit `/NEWPATUPDATE=1` on first installation. Opening the bootstrap without these arguments retrieves the latest public stable build.

```powershell
# ZIP installation. Substitute the actual ZIP root.
$appDir = (Get-Content -Raw -Encoding UTF8 -LiteralPath 'D:\NewPat\current.json' | ConvertFrom-Json).app_dir
# For a bootstrap installation use the following line instead.
# $appDir = (Get-ItemProperty -LiteralPath 'HKCU:\Software\NewPat\desktop').app_dir
powershell.exe -NoProfile -File .github\scripts\launch_upgrade_trial.ps1 -App $appDir -Trial D:\Review\new-trial -Sha256 HASH
```

Select the staged channel in the GUI. Cancel before activation, close the GUI, check recovery, then repeat the bench command for the retry. A verified file may be reused from the cache. After confirming the handoff let the installer finish, then reopen **from the normal shortcut** and check the active installation again. An exit code of 85 signals handoff to the Windows worker, not completion. If the bench, package checks or activation fail, keep the observation incomplete. This exercise cannot verify public GitHub delivery.

### Collect and check forms

Run the following commands from the source checkout using Python 3.12. Replace `BUILD_RUN_ID` and the paths with the actual values. This example measures the Windows ZIP and reads the manifest from the installed application.

```bash
python .github/scripts/release_acceptance.py \
  --installer-set /path/to/installer-set-check.json --run-id BUILD_RUN_ID \
  --form windows_11_zip_first_launch --package-file /path/to/candidate.zip \
  --installed-manifest /path/to/app/.distribution/installer-manifest.json \
  --output /path/to/windows-trial.json
```

The file options are optional. For guided Windows setup use the EXE with `--package-file` and the downloaded payload with `--payload-file`. Ubuntu uses the same manifest name as Windows. For a Mac use the PKG and the installed `.distribution/macos-manifest.json`. A mismatch stops the command. To document an unsuccessful installation, generate the form without the mismatched file options and enter the actual values, leaving unavailable identifiers empty. For a pass, every measured identifier must match the candidate. Never copy expected hashes into observation fields.

Complete the empty fields, including physical RAM in MiB, logical CPU count and OS build for desktop trials. Use UTC timestamps in `YYYY-MM-DDTHH:MM:SSZ` format between build creation and acceptance review. Set the result to `passed`, `failed` or `not-assessable`. Supply a durable HTTPS reference to a reviewed, sanitized report without credentials or a query string. Keep personal data, local paths, private logs, genomic data and access tokens out of all public fields.

Assemble a new pending draft with one `--attach FORM REPORT` per observation in the same command. Each report must be a nonempty regular file. The tool records the SHA-256 of those bytes without uploading the file or copying its path. Verify that each link identifies the same bytes and supports the stated outcome. The tool does not retrieve the links or assess report content.

```bash
python .github/scripts/release_acceptance.py \
  --installer-set /path/to/installer-set-check.json --run-id BUILD_RUN_ID \
  --attach /path/to/windows-trial.json /path/to/reviewed-report.pdf \
  --output /path/to/candidate-acceptance.json
python .github/scripts/release_acceptance.py \
  --installer-set /path/to/installer-set-check.json --run-id BUILD_RUN_ID \
  --check-observations /path/to/candidate-acceptance.json
```

The second command checks the observation fields and build identity and prints statuses only. It accepts incomplete work and cannot authorize publication. Commands that write files refuse to overwrite an existing file.

### Review the decision

- Each desktop scenario starts as `[{"status":"not-performed"}]`. All seven installed upgrade scenarios must pass, on both channels. The other 15 desktop scenarios require passing observations or an explicit deferral such as `[{"status":"deferred","reason":"Online setup still selects the previous stable release"}]`. A deferral carries no evidence and leaves the scenario outstanding.
- Each module starts as `[{"status":"pending-domain-researchers"}]`. Pending reviews may remain open for research distribution. A reviewed result applies only to its stated protocol and data.
- For a given check, retain distinct reports for separate observations. A failed or unassessable result blocks acceptance even alongside a pass. Preserve the history, investigate the discrepancy and review the resolution before submitting a fresh decision. A new build needs its own record.
- Complete the remaining release fields separately. The publisher includes the observation statuses in `release-provenance.json`. Report details and reasons for deferral remain in the reviewed acceptance record.

## Recording desktop tests

For each actual test record UTC time, tester, OS/build, CPU architecture, account type, initial WSL/Docker/Lima state, version, commit, package hash, commands or GUI steps, expected result and observed result. Keep installer logs, runtime state and analysis reports. Share synthetic or authorized inputs only. Review local names and paths in logs before sharing. Mark a scenario passed only after all its steps and output checks succeed.

| Scenario | Procedure and pass criteria |
| --- | --- |
| `windows_clean_wsl` | On a clean Windows 11 x64 device without configured WSL, Docker Desktop, Python or scientific tools, run the EXE, authorize prerequisites, complete any reboot and use the normal shortcut. Verify readiness, diagnostics, self-tests, six modules, composed workflows and another launch after reboot. Results and logs must be accessible from the regular account. |
| `windows_stable_coexistence` | Verify the candidate creates its own application, data, preferences and WSL registration under a fresh account. Repeat with unrelated user files present and verify their contents are intact. |
| `windows_reinstall_removal` | Use the Windows cases below. Reinstallation preserves selected paths and user files. Optional removal acts only on verified owned resources and preserves all data and runs. |
| `ubuntu_clean_dependencies` | On Ubuntu Desktop 24.04 x86_64 without Docker/Compose, install with APT. Record resolved dependencies. Arrange authorized socket access, sign back in if needed, run setup, diagnostics, self-tests and six-module workflows as the regular account. Reboot and repeat launch. Check file ownership and service access. |
| `ubuntu_existing_docker` | With a preconfigured system Docker and unrelated workloads, record before/after endpoint, versions and configuration. Preparation reuses the compatible local daemon and leaves repositories, global context and unrelated containers/images intact. |
| `ubuntu_reinstall_removal` | Save a run and sentinel file, reinstall the same DEB, repeat launch/diagnostics, and remove `newpat-desktop` with APT. Check that app and shortcut are removed while data, runs, preferences and unrelated Docker resources remain. |

Schema 1 required all six scenarios. Historical schema 7 records explicitly defer all six, record domain validation as pending and keep separate `macos_validation` entries for the two architectures. An individual automated check establishes only the specific behavior it exercised.

The Windows Server 2022 compiled installer fixture writes `windows-installer-fixture-check.json`. Its schema is separate from the installed acceptance record. Version 3 of the fixture report is required from 1.0.0. A single compiled setup processes synthetic payloads in sequence (0.9.99 → 0.9.100 → 1.0.0 → 1.0.1 → 1.0.10). Each replaced version must appear in repair backups. The check also verifies the displayed version, retained setup bytes, reboot exit code and preservation of user data.

Separate Windows tests exercise the update handoff and ZIP installation. The active ZIP must remain at 1.0.0 while 1.0.1 awaits a reboot. Resume must activate exactly the recorded version and source. The jump to 1.0.10 must preserve the interrupted experiment and its output. A subsequent downgrade to 1.0.1 must be refused. These checks use test doubles for system prerequisites and runtime preparation. Record production setup, WSL and Smart App Control observations only on the target systems.

### Windows path, repair and removal cases

Use a disposable installation with synthetic data and known sentinel files.

- Choose custom fixed-disk paths, including spaces and non-ASCII names. Verify defaults in later sessions and successful analyses. Reject overlapping roots, unsuitable system directories, UNC/network/removable locations and junctions.
- Reinstall into a recognized directory. Verify the inventory, selective backup of replaced or locally edited components, retention of unrelated files and preservation of data and results.
- Select an unrelated nonempty application directory. Verify any suggested empty child requires confirmation. A refusal, occupied child or failed check must leave existing files intact.
- Test a manually removed owned WSL registration. Setup may recreate it only in an empty verified destination; it must preserve the previous receipt and refuse an occupied location. Also verify ordinary reuse of a coherent existing registration.
- Change the WSL destination and verify a separate environment and preservation of the previous one. Change data and results destinations and confirm existing files stay in place while new runs use the new destination.
- Exercise default removal retaining runtime/cache, optional verified cleanup across current and previous recorded destinations, and cancellation before cleanup. Include an ownership/integrity failure and a partial removal failure on a test device. Check logs, remaining files and safe recovery. Confirm sentinel files, other WSL installations, Docker Desktop and user data are intact.

### Application, analyses and updates

Verify saved defaults survive reopening, run-specific overrides reach the summary and `run.json`, and new samples, CPI relationships and run names are requested each time. Exercise cancel, explicit reset, invalid preferences, missing references and a summary submitted without positive confirmation. CLI path overrides take precedence in that session; direct commands remain independent of wizard defaults. Opening help should not start diagnostics. Exercise the explicit environment check separately.

With ordinary system protections enabled, test download, setup, prerequisite elevation, launch and uninstall on Windows. Record browser, SmartScreen, Smart App Control or antivirus messages separately. On Ubuntu include private inputs readable only by the user. On every platform exercise external input locations, spaces, non-ASCII characters and custom results paths. Include a DNP-from-BAM case using an indexed FASTA, a DNP → Contamination chain, SNP, CPI and the other planned cases using known numerical outputs. Verify inputs are unchanged, runs have unique directories, existing run names are protected, and invalid/cancelled runs retain meaningful diagnostics.

For later NewPat releases, test upgrades with two identified builds of the new installation line. Record starting version, channel, proposed release, download hash and end state. Stable excludes prereleases; testing can include approved stable and testing releases. Drafts, CI artifacts, older versions and mismatched manifests must not be offered. Startup notification is initially off and, if enabled, must not download or install anything by itself. Check offline handling, corrupted or incomplete downloads, deferral and explicit confirmation. Windows and Ubuntu have separate download and install confirmations; macOS users open the verified PKG after closing the client. Check active sessions, Ubuntu APT/Polkit and terminal fallback, user data preservation, post-upgrade readiness and the runtime identity in both old and new run records.

### macOS and resource management

Record Intel and Apple Silicon separately, including OS, hardware/RAM, Lima, Rosetta where relevant and PKG digest. Test Finder installation, Gatekeeper prompts, first launch, runtime preparation, analysis, reopening, reinstall and removal. Validate original display names in results, duplicate sample basenames in different directories, `sample-map.tsv`, `run-report.html`, canonical outputs, family relationships and numerical values.

For WSL/Lima, test proposed configuration changes, cancel, backups, unrelated settings, concurrent edits, active-analysis locks and restart confirmation. WSL shutdown affects the account's distributions. Ubuntu settings should apply to NewPat containers. Distinguish a confirmed OOM from a termination of unknown cause.

### Runtime field trials

Use an isolated test account, synthetic data and a recoverable test installation only. Run these probes with Python 3.12 from the reviewed checkout. Use a completed numerical output from an earlier synthetic run as the unchanged control. Keep the same file and package for the whole trial. Choose fresh report names. The JSON files are diagnostic observations. Review them alongside GUI messages, UTC times, OS build, package identity and actual results before drawing conclusions. A successful command can record a timeout or a risk.

#### I14 · Windows 11 and WSL2

The settings dialog allows 30 seconds for the engine after a restart. Starting an analysis allows 240 seconds. Measure the engine separately from the shutdown, which has its own budget. In PowerShell, set the two paths below to the active installation directory containing `.distribution` and an immutable output. The probe checks the registered distribution against the installed configuration. It runs only the NewPat engine readiness command, with the longer timeout. It never requests WSL shutdown.

```powershell
$project = 'D:\Trial\active-app'
$control = 'D:\Trial\completed\output.txt'
py -3.12 .github/scripts/runtime_trials.py --case wsl-cold --project $project --result $control --output cold-1.json
```

1. Start with all distributions stopped. Record the first cold start, then repeat from the same initial state with fresh filenames. Repeat with `--case wsl-shared` when NewPat is stopped and a second disposable distribution is running. Keep an idle session open there. Check the other distribution stays running. Do not shut down a shared machine.
2. Separately test **Environment** in the GUI. Compare the preview, cancellation and confirmed restart. Preserve the resource backup. Use the confirmed restart only on an isolated host where all affected sessions may be stopped. Check the sharing warning and the actual resulting limits. On a timeout save the exact message and time, then immediately run `--case wsl-retry` and repeat the environment check. Record the delay until recovery and reopen the same control output. Restore the original settings after the trial.
3. A ready engine after 30 seconds but within 240 is evidence of a timing gap. Confirm a premature warning only if the GUI also reports failure and a subsequent check succeeds without repair. Separate persistent failures and changed allocations from slow starts. If the second distribution unexpectedly stops during the probe, investigate before continuing.

#### I15 · macOS Apple Silicon and Intel

Use a dedicated VM on each architecture. Do not deliberately interrupt a production analysis. The probe checks ownership, queries the activity lock without waiting and counts NewPat containers using their label and name. It does not start a stopped VM, stop containers or perform maintenance.

```bash
project='/Applications/NewPat.app/Contents/Resources/app'
control="$HOME/Trial/completed/output.txt"
python3.12 .github/scripts/runtime_trials.py --case lima-active --project "$project" --result "$control" --output active.json
```

1. Establish an idle baseline and verify the completed result. Start one long synthetic analysis normally. Capture `lima-active` while the GUI holds the session lock. The command requires exactly one NewPat container. An ordinary cancellation and clean exit serve as the control trial.
2. For a separate trial, repeat the active measurement with a fresh report. Reproduce abnormal client exit in the isolated account during the synthetic run. Immediately repeat the command using `--case lima-after-exit --previous active.json --output exit.json`. Repeat at 30 and 120 seconds with distinct outputs. Record whether the original container disappeared, survived while the lock was held, or survived with the exclusive lease available.
3. If the probe reports `residual-with-free-lease`, **do not stop or remove the VM**. Save the observation and wait for the test work to finish. A transition, an unrelated container or an inaccessible guest is inconclusive. Use a new post-exit snapshot to confirm the guest is idle before proceeding.
4. Once a post-exit sample confirms `no-residual-container`, reopen normally and inspect the interrupted run, its diagnostic state, the previous completed output and the ability to launch a fresh synthetic experiment. With the GUI still open and no active job, repeat using `--case lima-reopened --previous exit.json --output reopened.json`, replacing `exit.json` with that idle sample. Compare the control digest and confirm that incomplete outputs cannot be exported as verified results. The probe does not assess report contents or confirm a recovery by itself.

## Submit the acceptance record

Open the summary of the successful full installer build and download `acceptance-for-review.json` from `newpat-acceptance-template-<attempt>`. Check that its version, source commit and run ID identify the build you reviewed. The template starts with a pending decision, an unset channel and empty review and scientific report details. Complete those entries from the evidence for this build.

If you need to regenerate the template, use the installer set from that same build:

```bash
python .github/scripts/release_acceptance.py \
  --installer-set /path/to/installer-set-check.json \
  --run-id BUILD_RUN_ID \
  --output /path/to/candidate-acceptance.json
```

Complete and review the record using evidence from the candidate. Once the source is integrated, submit `.github/release-acceptance/vVERSION.json` in a separate acceptance-only pull request. After merge, successful verification on `main` can trigger publication of that accepted build. Historical records retain their own schemas and scope. The [domain validation record](VALIDATION.md) is separate from technical release acceptance.
