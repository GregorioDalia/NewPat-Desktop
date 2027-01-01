# Continuous integration and release builds

The repository separates source verification, installer construction and publication. A green source CI run identifies the checks that passed for that revision. Release acceptance and verification bind the distributed packages to their source and scientific image.

| Workflow | Trigger | Result |
| --- | --- | --- |
| [CI](https://github.com/GregorioDalia/NewPat-Desktop/blob/main/.github/workflows/ci.yml) | Pull request, push to `main`, or manual dispatch | Required checks for the changed files, with dedicated Linux jobs for documentation and release acceptance |
| [Native scientific parity](https://github.com/GregorioDalia/NewPat-Desktop/blob/main/.github/workflows/native-scientific-parity.yml) | Called by source CI for relevant changes, by the installer workflow, or manually | Compares the scientific tests on native Linux AMD64 and ARM64 runners. A qualifying release-branch PR also produces an Apple Silicon package preview. |
| [Installers (review build)](https://github.com/GregorioDalia/NewPat-Desktop/blob/main/.github/workflows/windows-installer.yml) | Manual dispatch on a reviewed release revision | Full installer set and its qualification by default, or a Windows ZIP for local testing on request |
| [Prepare or publish verified release](https://github.com/GregorioDalia/NewPat-Desktop/blob/main/.github/workflows/publish-windows-release.yml) | Manual dispatch on `main` | Verified draft, publication of a verified draft, or combined preparation and publication |
| [Publish accepted release](https://github.com/GregorioDalia/NewPat-Desktop/blob/main/.github/workflows/publish-accepted-release.yml) | Successful qualifying CI push on `main` | Selection of acceptance-only changes and publication of the identified accepted build |
| [Published runtime security report](https://github.com/GregorioDalia/NewPat-Desktop/blob/main/.github/workflows/security-monitoring.yml) | Scheduled or manual dispatch | Reports completed scans for triage, including scans with findings. An incomplete scan fails the monitoring job and available diagnostics are retained. |
| [Upstream dependency report](#upstream-dependency-monitoring) | Weekly, manual or push touching watched paths | Compares the selected source pins with public release metadata and retains review candidates and missing evidence. |

The [dependency review](https://github.com/GregorioDalia/NewPat-Desktop/issues/108) and `docs/DEPENDENCIES_1.0.md` in the source checkout record the current choices and the evidence still needed for a change.

## Source verification

CI checks a development branch when it has an open pull request. Each update evaluates the full difference between the PR base and the proposed merge. A new commit can replace an earlier CI run on the same PR. After integration, each push to `main` gets its own run for the full interval from the previous main revision to the new one. Two consecutive merges can therefore finish independently. The `required` check enforces the jobs selected for each revision.

For source changes, the `changes` job runs `python3.12 .github/scripts/verify_release_source.py --delta-only` before the platform jobs. This compares the checked-out Git commit with the observed baseline from the latest applicable acceptance record, using the same rules as the full installer build. Changes limited to guides, image notices or acceptance records keep their dedicated checks.

The three Linux caller benchmarks linked from the [performance guide](PERFORMANCE.md) and the Apple Silicon timing reference each have a separate SHA-256 digest. Updating a distributed report requires reviewing its exact path and Git contents. The source check grants no build or publication authorization.

| Example change | Checks selected |
| --- | --- |
| Desktop stylesheet, web wordmark or translations | Linux client and browser tests, native Windows and macOS client checks |
| Playwright test dependency (`.github/gui-test-requirements.txt`) | Linux browser interactions and focused Windows and macOS client checks |
| Desktop reference registration, FASTA download or browser application logic | Client checks plus the DNP/SNP synthetic workflow |
| Caller, scientific scripts, analysis plan, scheduler or runtime used by the calculations | Full scientific qualification, plus other affected layers |
| Native test runner, its discovered scientific tests, or the engine entry point in the image | Compare AMD64 and ARM64 results for the proposed merge revision and verify that revision in the required check |
| An edit to a recognized guide | Linux documentation checks |
| A new guide added to the installer file list (`distribution-files.txt`) | Linux and Windows checks, plus packaging checks |
| An acceptance record only | Linux acceptance verification and the required gate |
| Recognized guides and acceptance records together | Linux documentation and acceptance checks, with automatic publication reserved for an acceptance-only push to `main` |

The classifier combines requirements for mixed changes. A graphical change added to a PR that already changes an algorithm still requires the scientific checks. A manual CI run selects all integration layers. Installer construction is a separate manual operation.

When a change consists entirely of recognized guides, CI runs the `documentation` job on Linux. It checks repository links and heading anchors, parses CLI examples in the current user guides and validates the documented workflow plan. The package check resolves local links in every shipped Markdown file against the installer inventory. A directory link needs at least one distributed file beneath it. The check compares the selected bytes with small archives created by the Windows package builders.

The full CI script suite also compares the [PowerShell and Bash example arguments](USER_GUIDE.md#plan-an-analysis-with-the-example-tables) and builds the plan from the extracted trio ZIP in dry-run mode. Changes to `LICENSE` or `THIRD_PARTY_NOTICES.md` trigger scientific qualification. CI also checks both files inside the built image against their source hashes.

An unavailable comparison or an unfamiliar workflow change receives conservative coverage. Changes to core CI, its selector or installer construction retain applicable integration levels. Changes limited to the manual publisher activate its fast and packaging checks. Changes to automatic publication select the complete integration matrix. A simultaneous scientific change requires scientific checks.

A change limited to `.github/release-acceptance/vVERSION.json` uses `acceptance` and `required` on Linux. The job fetches bounded textual evidence to verify the build, source, completed platform jobs, four package digests, common manifest, historical baseline and scientific reports. A mixed change checks the affected acceptance records alongside the applicable source checks. Missing or mismatched records fail verification.

From 1.0.0, schema 9 requires seven installed upgrades alongside the native Apple Silicon scientific identity and [candidate observations](INSTALLER_ACCEPTANCE.md#candidate-observations). CI and the publisher check both endpoints on both release channels. For the first forward trial they verify the second manual build and its evidence. For subsequent releases they read the earlier acceptance from Git. The reviewer verifies the linked reports and actual installation outcomes.

The Linux pytest job runs 20 Chromium scenarios in Italian and English across five simulated package formats. It exercises stable and testing catalogues with 300 and 1,001 releases, a corrupted download, retry, cache reuse and invalidation of a stale offer after overlapping pages. The [staged bench](INSTALLER_ACCEPTANCE.md#launch-the-installed-gui-for-a-staged-trial) uses the same local transport. The browser checks stop before the OS installer runs and cannot count as installed observations.

| Area | Coverage and interpretation |
| --- | --- |
| Client and workflow contracts | CLI, wizard and GUI interactions, inputs, planning, preferences, cancellation, updates and result records. Validate device-specific installation separately. |
| Resources and performance | WSL/Lima configuration, previews and backups, interprocess locks, effective limits, observed workers, optional timing and input/output integrity. Shared runners do not enforce large-BAM performance thresholds. Exit code 137 alone cannot establish OOM. |
| Presentation | Sample mapping, original names, HTML and TSV, canonical exports and PDF text. Manual usability tests cover rendering on the final device. |
| Windows | Prerequisites, staged embedded Python, bootstrap, layout, repair/removal, Inno fixture and signature inventory. |
| Ubuntu | APT dependencies, fresh installation, non-root analyses and reinstall/removal. |
| macOS | Native Intel and ARM64 packages, launchers, Lima transport and configuration. Runtime tests on actual VMs require the separate jobs described below. |
| Scientific engine | Native tests cover six modules including Fetal Sex. The historical five-module comparison keeps its own reference set. Domain review on representative data is separate. |
| Documentation | Repository Markdown links, assets and anchors are checked offline. External site availability and scientific claims need separate review. |

### Python build and test dependencies

For the full Python suite, install `python -m pip install -e '.[dev]'` with Python 3.12 in a clean virtual environment. CI installs the same tool versions from `.github/quality-requirements.txt`. A policy test compares all pins with the development extra and the build backend. The browser interaction checks also require `.github/gui-test-requirements.txt` and a supported browser.

The Python suite builds a wheel in a temporary directory with the pinned backend, without downloading packages. It compares all application files in `distribution-files.txt` and the license texts byte for byte, and checks the package version, license expression and dependency metadata. Platform installers have separate checks.

## Scientific checks

The shorter DNP/SNP workflow uses the three BAMs in the [offline synthetic trio (ZIP)](../examples/newpat-synthetic-trio.zip). It goes through desktop plan preparation and the execution engine. For each caller it compares the chromosome, coordinates, alleles, counts and genotype at three loci per sample with the [18 expected rows](../tests/fixtures/synthetic-trio-v2/expected.tsv). The [input checksums](../tests/fixtures/synthetic-trio-v2/inputs.sha256) identify the exact BAMs, reference, indexes and panels used in the comparison. This catches broken input handling while keeping the independent upstream comparisons available for scientific changes.

The same rapid check runs two small cases from the existing engine fixtures in the candidate image. DNP sample A has 20 ALT reads and one Other read at positions 230–231 and must return `1/1`. The two SNP sites have one Other read among seven and six total reads, respectively. Both must return the literal `NA` at the default 10% Other threshold. The check compares coordinates, alleles, counts and genotypes for all five additional rows against the versioned tables. The three-sample desktop demo still has its original 18 expected rows.

`scripts/verify_r_equivalence.py` compares 17 caller cases against frozen references, the frozen 0.8.5 DNP implementation and SNPcall 2.0 for SNP, producing `r-equivalence.json`. The comparisons cover exact scientific tables and unrounded R results. Plot checks cover content, dimensions, histograms and rendering across serial and parallel modes of the candidate.

`scripts/verify_five_modules.py --image IMAGE --full` compares Contamination, prenatal CPI and postnatal CPI with the upstream NEWPAT snapshot `c753afc4be62dfc0b81b8cb683a6e850516f5ffd` and independent analytical expectations. Its `five-module-qualification.json` covers 86 runs, including 16 upstream comparisons and 54 batch cases. Batches exercise 2/3/5 families or samples, both SNP/DNP marker types, and serial, automatic and two-worker execution. Upstream numerical tolerances are absolute and relative `1e-11`; sample, pair and trio identities must match exactly.

The routine caller check runs only the candidate on the bundled inputs. Independent analytical expectations for the downstream modules also exist in `tests/fixtures/five_modules` in the source checkout. The [validation guide](VALIDATION.md) lists the additional model checks. The seven-check scientific qualification and the current release acceptance schema still require the pinned upstream comparisons. For a change to a scientific model, record the input, expected result, units or scale, missing-value behavior, and the reason for the changed expectation alongside its test. Validate a new or corrected module against its author’s example before using that example as a regression reference. A future change to the release evidence contract needs explicit coverage of the current cases and a versioned verifier that can still read historical records.

The container supplies R, samtools, model scripts, adapters and orchestration. The client verifies contracts. Scientific scripts used for execution come from the image. The final-image checks exercise synthetic read mixtures, FASTA changes, analytical CPI and contamination expectations, and the current postnatal site contract in the existing native R job. Its JSON report records outcomes and test durations. [Suite and local replay](VALIDATION.md#repeat-the-scientific-correctness-suite) A three-BAM, ten-step plan exercises DNP, SNP and all three downstream modules for both callers, in serial and capped at two processes. It checks expected outputs, run identity, settings and original inputs. Presentation checks verify canonical tables with/without readable names and PDF text. The catalog pins distributed scientific sources and preparation dependencies by hash.

Both scientific reports are required and must identify the same immutable image. Upstream reference fixtures stay in tests. Apple Silicon additionally requires the Linux ARM64 image and its native oracle results. The full installer job binds the Mac package to the ARM build record and to the source inventory shared with the other platforms.

For source changes selected for native parity, `required` verifies that the two native runs completed their comparison on the same revision as source CI. A failed, cancelled or skipped comparison blocks the merge when selected. On a PR from a `release/` branch the selector also checks the Mac builder's `distribution-files.txt` allowlist. Changing a shipped input, including a guide or the installation profile, builds and verifies the Apple Silicon preview PKG. On ordinary development branches, guide edits retain the documentation checks. An acceptance-record-only change retains its existing acceptance verification. First installation and launch on a Mac require separate observations.

### Isolated samtools comparison

Changes to the scientific Dockerfile, the comparison workflow, its scripts or its selected fixtures enable a paired run on both native Linux runners. Source CI uses the full PR diff. A manual native run can enable `compare_samtools`. For each architecture the normal 1.25 run provides the candidate evidence. The second run uses that same immutable image with only the executable replaced by samtools 1.21 and its bundled HTSlib, built offline from the digest pinned before `70d9939`. Both builds link the same private libdeflate archive from the image. This comparison isolates the samtools and HTSlib versions. The older binary stays outside the installer.

The verifier requires both reports to pass the complete native suite on the same checkout, with equal R versions and case identities. Each runner generates its own synthetic inputs and replays the same bytes across its two samtools versions. The fixtures omit temporary paths and variable archive timestamps. The CRAM test checks that the original reference is unavailable, the dictionary retains its M5 checksums and decoding still requires an external reference. These fixture changes apply only to synthetic test files.

The comparison script (`.github/scripts/compare_native_oracles.py`) checks file lengths and SHA-256 digests first between versions on each runner, then between AMD64 and ARM64. It covers 31 inputs and 43 selected results, including pileups and tables from plain, gzip and ZIP references, BAM, lossless CRAM, mixed samples, the distributed 128-locus panels and a six-module family workflow. A difference identifies the affected case and file. Inspect `fingerprints/` and `baseline/` in each `scientific-oracles-*` artifact. Both versions must also satisfy the existing independent expectations. This tests a dependency substitution on Linux. Installed application performance and scientific validation require separate evidence.

## Installer construction

The build compares each stored dpkg inventory with the database in the exact AMD64 scientific image and exported WSL rootfs. Schema 3 of `component-inventory.json` adds `scientific.libdeflate` with the version, source archive SHA-256 and static linkage. Collection checks the image against both source pins. A system libdeflate package may also appear in dpkg for unrelated programs. Schemas 2 and 3 record binary package name, version and dpkg state in the TSV columns. Count rows in state `installed` for the installed package total. The WSL provenance marker (schema 3) separates installed versions in `apt_packages` from residual or transitional records in `dpkg_other_states`. Earlier two-column inventories remain verifiable and contain no package state information.

The manual build accepts a matching release revision of `main`, `release/VERSION` or `release/VERSION-…`. Package and client versions must match the reviewed source. The Windows checks and Linux runtime build can run in parallel after source verification. Windows package construction depends on the relevant Windows and runtime outputs. The default full build requires all four installers and their shared archive to pass `installer-required`.

For a local Windows test, select **Installers (review build)**, choose the reviewed revision and enable `windows_zip_only`. A Linux runner prepares the same scientific image and WSL filesystem used by the complete ZIP. A Windows runner builds and extracts the ZIP and checks the embedded client. Download `newpat-windows-review-zip` from that run. This mode skips the full scientific qualification, Windows setup EXE and macOS/Ubuntu installers. Official acceptance requires a separate full build.

| Artifact | Package or evidence |
| --- | --- |
| `newpat-windows-setup` | Windows bootstrap, release payload, complete local ZIP and reports |
| `newpat-linux-setup` | Ubuntu AMD64 DEB and reports |
| `newpat-macos-setup-arm64`, `newpat-macos-setup-x86_64` | macOS PKG and report for each native architecture |
| `newpat-installer-set-evidence` | Joint identity and verification report |
| `newpat-acceptance-template-<attempt>` | Pending acceptance record with build identity and digests for the full installer set |

The final job downloads the original packages to verify their identities, then publishes its evidence without uploading another four copies of the packages. Actions artifacts contain review material and have retention limits. Users of a published release download the installer from its Assets list.

<a id="riuso-delle-evidenze-scientifiche"></a>

## Scientific evidence reuse

After executing all seven scientific checks successfully, a trusted CI run uploads `newpat-scientific-qualification-N-TREE`, where N is the workflow attempt and TREE is the full Git tree. It contains a descriptor and bounded synthetic text evidence. The producer also saves the tested image by its immutable Docker ID in a separate Actions artifact retained for three days. The qualification binds the saved archive to the scientific results. This lets a consumer load the same image even when a fresh Docker build from the same sources would produce a different ID.

Reuse requires all of the following:

- An identical tracked tree and clean worktree, including code, workflows, verifiers, fixtures and dependency definitions.
- The same full Docker image ID, Linux OS and AMD64 architecture.
- Verifiable checkout provenance, including the actual PR merge revision when applicable; a fork's CI cannot supply this evidence.
- Successful run, scientific job and all seven checks in the same attempt.
- A completed, passing `native-r.json` with the required test suites, no skipped tests and digests matching the suite sources and scientific manifest of the build. Schema 2 also records the number of subcases executed. The verifier compares that count with the retained results and checks the report format against the runner at the build commit.
- Matching artifact identity, transport digest and every descriptor entry, including limits on paths, files and total size.

Distinct commits may have the same tree. A documentation change normally changes the tree and invalidates reuse. Identical Dockerfiles alone do not establish identical images. The build restores verified reports with their original timestamps, results and image identity. `build/scientific-reuse/reuse.json` records reuse or fresh execution, the consumer and the original producer where applicable.

On a push to protected `main`, CI looks up the pull request merged at that commit, then checks the producing run, its Git tree and host tools. A successful lookup writes a receipt pointing to the original producer. Only a run that executed the checks can issue a new qualification. If any requirement fails or the reports have expired, CI runs all seven checks.

The full installer build first searches up to 30 completed CI runs with a two-minute lookup budget. On a miss it can wait up to 15 minutes for an identified CI run already qualifying that source. If the candidate succeeds, the installer repeats the full evidence lookup. If the image or its evidence is missing, expired or fails verification, the job builds the image and runs the full scientific suite. Independent Windows checks can proceed while the Linux job waits. The build verifies the client, evidence preflight, WSL runtime, exported archive in the distributed engine and each installer on either path.

<a id="audit-windows-e-concorrenza-dalla-0820"></a>

## Windows and macOS qualification

The Windows job verifies reproducibility of the C# components involved. The Inno fixture exercises install, update and removal using substitutes for the bootstrap and desktop prerequisites in that fixture. Its evidence explicitly records `production_setup_executed: false`. The Authenticode report records signature states and verification failures. Smart App Control needs separate observation on the target Windows device. Scientific concurrency checks cover DNP 2-, 3- and 6-BAM differential cases and actual per-coordinator and global worker overlap relative to the budget.

For real Lima tests, enable `qualify_macos_runtime` on trusted self-hosted runners labeled `macOS`, `newpat-runtime` and `ARM64` or `X64`, with virtualization available. Record host architecture, hardware, macOS, Lima version, scientific image architecture and Rosetta setting, commit and PKG hash. Treat architectures separately. Finder permissions and Gatekeeper interactions require their own device observations. Run trusted release code on these dedicated runners.

## Upstream dependency monitoring

The `dependency-watch.yml` workflow checks pushes that touch its scripts or watched inputs on `dev/1.0-integration` and `main`. Once the workflow is on the default branch, GitHub also runs it on Mondays at 05:43 UTC and enables manual dispatch. The scheduled job checks the default branch. The report uses read-only repository access. It never installs a candidate or changes a pin.

Open the job summary for the comparison table. The `newpat-upstream-dependencies` artifact retains `summary.md` and `versions.json` for 90 days. The JSON includes the checkout commit, source hashes, registry URLs, response hashes, time window and per-component observations. A newer release or a changed digest prompts review. A failed lookup marks the report incomplete and fails this separate job after saving the other observations. Source parsing errors are reported in the job log.

To reproduce a check from a clean source checkout on Linux with Python 3.12, Git, `dpkg` and network access, run the following command.

```bash
python3.12 .github/scripts/dependency_watch.py --output-dir build/upstream-dependencies
```

See `docs/DEPENDENCIES_1.0.md` in the checkout for the selection rules and qualification matrix. The published component scan below uses the bytes of a released package. The two reports answer different questions.

## Published component monitoring

The weekly job resolves `latest` once. For a manual run, select a complete published tag such as `v0.9.100`. The expanded inventory requires the four desktop packages and their verification records. Older releases without this layout can still use the script's runtime-only mode. Release metadata, exact sizes, hashes and source identity are recorded in `inputs/release-inputs.json`. The job keeps JSON evidence for 90 days. A failed transfer, incomplete inventory or unsuccessful scan fails the job and retains the available diagnostics.

On Linux with Python 3.12, `dpkg-deb` and `bsdtar` available, choose a fresh output directory with space for downloads, temporary image expansion, scanner binaries and the Grype database.

```bash
python3 .github/scripts/security_inventory.py --tag v0.9.100 --include-desktop --output-dir build/security-report
```

The readers never launch a packaged program. The Mac reader verifies every regular file and checks link targets against the release build record without creating links. The ARM64 scientific tar comes from the Apple Silicon PKG. The Windows ZIP, Ubuntu DEB and Intel PKG must contain the same AMD64 scientific tar as the verified release asset. Syft scans that image once. The WSL export becomes a temporary single-layer OCI layout that references the original compressed bytes. Its layer digest and uncompressed tar digest are checked without a Docker import.

Each `security-summary.json` entry links to the release inputs, the SBOM and its digest, the Grype report digest, the database information and the candidate association count. Syft scans the two scientific images, WSL, four desktop payloads and both Lima trees. The Windows scope includes the bootstrap file and embedded Python. Four supplementary CycloneDX reports identify the top-level dependencies whose shipped files were checked, including minified browser libraries. These reports can overlap. Do not sum their counts. An association needs review for the actual component and platform. Host WebViews, provisioned VM packages, executable internals and embedded libraries without identifiable metadata require additional evidence.

## Publication and reruns

Integrate the built source first. Merging an acceptance-only PR can trigger publication after Linux acceptance CI succeeds on `main`. The publisher checks the originating CI attempt, its successful acceptance and required jobs, and the full push interval recorded by CI. A normal code merge ends with CI. Automatic publication requires that the entire push changed only acceptance records, including when the merge adds several commits. The publisher verifies package and remote asset digests, permits recovery of a matching draft and serializes manual and automatic publishing. A mixed change or a deliberate two-stage release can use manual dispatch. Follow the [release procedure](../.github/RELEASE.md) for exact inputs, records, update feeds and draft verification.

On an automatic retry for an existing public version, the publisher reconstructs the expected inventory from the accepted build and compares the complete set of assets, sizes and digests before reporting success. This check is read-only. If the original build evidence is unavailable or has expired, the job reports that verification could not complete.

The recorded `stable` channel publishes a numeric official release. GitHub **Latest** advances only when the accepted version is newer than the current default download. `testing` publishes a prerelease. CI artifacts and drafts do not enter the update feeds. Active installers distinguish Windows bootstrap, complete ZIP, Ubuntu and macOS feeds. The [validation record](VALIDATION.md) tracks domain observations independently.

For a transient failure on the same commit, review the job logs and rerun failed jobs. A changed source needs evidence for the new revision. When analyzing build time, distinguish queueing, execution and the dependency chain. Parallel job duration sums exceed elapsed time. The [historical build timing profile](https://github.com/GregorioDalia/NewPat-Desktop/blob/c2b936b6d581137746b372b9bbade2318bae716c/docs/archive/README.md#timing-of-a-historical-installer-build) provides one recorded example.

<a id="preparing-the-github-repository-rename"></a>

## Release repository

Build and publish from `GregorioDalia/NewPat-Desktop` (GitHub repository ID `1307623649`). Check the full source commit and package checksums against the acceptance record. When a new stable release becomes **Latest**, update the version, direct installer links, release notes and checksum link in the [README download table](../README.md#installers-by-platform). Use the published asset names and check that each download and `SHA256SUMS` resolve under the same tag. [Release assets](https://github.com/GregorioDalia/NewPat-Desktop/releases/latest)
