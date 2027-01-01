# NewPat 1.0 dependency decisions

Engineering checkpoint, 28 December 2026. The [dependency review](https://github.com/GregorioDalia/NewPat-Desktop/issues/108) lists candidate versions and the reviewed [0.9.100 baseline](https://github.com/GregorioDalia/NewPat-Desktop/releases/tag/v0.9.100). Retaining a version keeps the current integration baseline until the evidence in the final column is available. A reviewed security finding can change that priority. No row grants release acceptance.

| Surface and source | Integration choice | Evidence and remaining checks |
| --- | --- | --- |
| [Scientific image](../docker/scientific-runtime/Dockerfile) | Use samtools and bundled HTSlib 1.25 in the candidate. Keep 1.21 only for the paired regression. | Compare the six-module suite, input identities, pileups and tables on each native architecture. See the [CI comparison procedure](CI_CD.md#isolated-samtools-comparison). |
| [libdeflate 1.27](https://github.com/ebiggers/libdeflate/releases/tag/v1.27) | Pin the upstream source archive and link the private static library into samtools. Keep the system libraries used by R unchanged. | Run the upstream tests, check the installed symbol, compare full BAM indexes and caller results, and reject damaged blocks on AMD64 and ARM64. Record the version and source SHA-256 separately from the system packages. |
| R, [14 direct package pins](../docker/scientific-runtime/r-packages.tsv) and scientific system libraries | Keep the R 4.4.2 base digest and dated CRAN snapshot to isolate the acquisition change. Record the resolved APT inventory at build time. | The baseline inventories agree on 141 R package names and versions across architectures. A rebuild can resolve different system packages. Check installed states, full package deltas, numerical results and plots before changing R or the snapshot. |
| [WSL filesystem](../installer/runtime/Dockerfile) | Keep Bookworm, Engine and CLI 29.9.2, containerd 2.4.2-3, Buildx 0.38.1 and Compose 5.6.1 for now. | The baseline filesystem has 141 installed Debian packages. New daemon or plugin versions require import, offline restart, mounts and Compose checks on the target WSL installation. |
| Windows client and [WebView2](../src/newpat/desktop/native/windows/dependencies.json) | Retain embedded CPython 3.12.10 and SDK loader 1.0.4314.35. Separate the loader from the host Evergreen runtime. | Check embedded ZIP contents and loader hashes. A new Python minor affects the client contract, installer, launcher and recovery. Confirm runtime version, trust, bridge and update paths on the installed client. |
| [Mac dependencies](../installer/macos/dependencies.json) | Keep standalone Python 3.12.16 and Lima 2.2.1 to preserve existing guest compatibility. | Both release PKGs supply Python and Lima. Check architecture, signed binaries, new and existing guests, mounts and suspend/restart before changing either. Record the guest OS, Docker and Compose after provisioning. |
| Ubuntu desktop and host frameworks | Keep the existing Python 3.12, GTK 3 and WebKitGTK 4.1 interfaces. WKWebView and WSL remain host-supplied. | The DEB contains the desktop and scientific archive. Record actual host package versions, test native file dialogs and exercise the installed launcher and engine separately. |
| [IGV.js](../src/newpat/desktop/web/vendor/manifest.json), [pdfmake and Roboto](../src/newpat/desktop/web/vendor/pdfmake/manifest.json) | Retain IGV.js 3.8.9 and pdfmake 0.3.15. An upstream change needs an identified benefit for the offline viewer or reports. | Verify the shipped JS bytes. For an update refresh licenses and integrity records, then compare indexed loci, native file access, PDF text, pagination and glyphs. |
| [Client tooling](../pyproject.toml), [quality tests](../.github/quality-requirements.txt) and [browser tests](../.github/gui-test-requirements.txt) | Pin pytest 9.2.0, coverage 7.18.0, Ruff 0.17.7 and setuptools 84.2.1 in the development environment and CI. The isolated build uses the same setuptools version. Browser checks use Playwright 1.66.0. | The client has no Python runtime dependency on these tools. Compare discovery, skips, branch coverage, browser output and the contents of the wheel on upgrades. [Comparison](#python-tooling-comparison) |
| [Build tools](../.github/scripts/install_inno.ps1) and [scanners](../.github/scripts/security_inventory.py) | Keep Inno Setup 6.7.3, Syft 1.55.0 and Grype 0.121.0. Separate scanner changes from changes in inventory scope. | Check compiler signature and digest, then test upgrade and recovery before a compiler change. Compare scanner updates against the same assets and database. |
| [Workflow revisions](../.github/workflows) | Pin checkout 7.0.1 and setup-python 7.1.0 by commit SHA across CI, native parity, review builds, monitoring and both publication workflows. The publication workflows retain historical version comments. The SHAs identify the effective versions. Keep upload-artifact 7.0.2, download-artifact 8.0.2, setup-buildx 4.4.1 and build-push 7.4.0. | Check source identity on each platform and compare uploaded and downloaded evidence across jobs. Review package transfers in a candidate build. Publication requires an independent review. |

## Reviewing an upstream update

[Dependabot](../.github/dependabot.yml) checks GitHub Actions and both Python manifest directories weekly. The [upstream report](CI_CD.md#upstream-dependency-monitoring) reads the other selected versions from their build inputs. The [published component scan](CI_CD.md#published-component-monitoring) describes the last released bytes. It cannot determine which versions a new build would resolve.

1. Record the component, current version or digest, upstream release or advisory, affected platforms and expected benefit in the dependency issue. Link the upstream source and state the rollback revision. If the change is deferred, record the reason and what would justify reopening it.
2. Isolate the candidate from other changes to the same calculations or measurements. Include the manifests, digests and license updates together. For native downloads verify each architecture against its own source. Keep publication separate from the candidate review.
3. Compare the candidate with the baseline using the checks in the table above. Attach the source commit, image or package identities, test commands, results, skips and outstanding installed-system checks to the review. Do not infer a passing comparison from an unavailable inventory.

| Source | Evidence to compare |
| --- | --- |
| Docker base images, samtools and libdeflate sources, and the dated CRAN repository | Resolve both architectures. Record image IDs and digests, both tarball hashes, bundled HTSlib version, the full R inventory and the direct pins. Compare identical inputs and selected results between versions. |
| Ubuntu and Debian packages including the WSL Docker tools | Compare binary package, version and dpkg state from each build. Separate installed packages from residual configuration. For older two-column inventories the state is unknown without an independent check. |
| Vendored npm and NuGet assets, Python, Lima and the Windows installer compiler | Check the version and hashes at the sources linked above. Compare extracted files, third-party notices and architecture. Record applicable signature checks separately from the local UI tests. |
| Syft and Grype | Keep the input archive digests and vulnerability database fixed. Compare component identities and multiplicity before comparing matches. Record each tool version separately. |

### Reading the upstream report

The [workflow](../.github/workflows/dependency-watch.yml) runs a [source reader](../.github/scripts/dependency_watch.py) and [registry readers](../.github/scripts/upstream_sources.py). The current 34 checks cover the following inputs.

| Checks | Selection rule |
| --- | --- |
| 18 scientific | Compare the 14 direct R pins with the CRAN source index, samtools (including HTSlib) and libdeflate with their published tarballs, and the R image with stable numeric tags and the original tag's current digest. Require Linux AMD64 and ARM64 images. The dated CRAN snapshot stays fixed. |
| 6 WSL | Compare the Bookworm slim index digest and the five Docker packages in the Debian Bookworm stable AMD64 repository. Use `dpkg` to order epochs, versions and revisions. Review Engine and CLI together. |
| 5 native client and guest | Check the Windows x64 embedded Python ZIP, stable WebView2 SDK, matching Python and Lima files for both Macs, and both Ubuntu Noble guest image checksums for one release date. |
| 2 offline web bundles | Compare the npm latest versions and integrity records for IGV.js and pdfmake. Review the bundled fonts, licenses and transitive components when replacing either bundle. |
| 3 build and inventory tools | Check the Inno Setup x86 compiler and the Linux AMD64 archives for Syft and Grype. |

`newer` indicates a later version or guest date. `migration` flags a major change in a numeric release or a different minor line of Windows Python or R. Review Debian package transitions separately. The Windows and R rows include the latest observed version in the selected minor line when available. `rebuild` identifies a newer macOS standalone build of the same Python version. A missing architecture makes that check `unavailable`.

`digest_changed` calls for an identity review even when the version or tag is unchanged. Check the original digest and the platform manifests before considering a replacement. `same` means the compared metadata agrees. `older` means the upstream observation trails the pin. Neither authorizes a downgrade. For `unavailable`, check the error and source URL in the JSON and retry the failed observation.

Repository metadata alone cannot establish compatibility, authenticity of downloaded bytes, installed host versions or vulnerability status. Use the table above to qualify a selected change. Compare unpinned APT packages, transitive R dependencies, WebView runtimes and guest-provisioned software using the actual build or machine inventories.

## Python tooling comparison

The paired Linux runs used Python 3.12.16 and the same [source revision](https://github.com/GregorioDalia/NewPat-Desktop/commit/5765c67c39676b0023e90527fc8e3810157f40d7). The previous pins were pytest 8.4.2, coverage 7.17.0, Ruff 0.17.2 and Playwright 1.62.0. Both environments passed the same 2,426 cases and skipped the same 99. Both Ruff checks passed. Coverage identified the same 22,503 statements and 8,934 branches. The second run exercised two additional lines and one branch in archive error handling. Combined coverage rounded to 84.1% in both runs. With Chromium 156.0.8078.79 both runs passed the same 167 browser checks, made no external requests and reported the same sizes and page counts for five PDF exports.

With setuptools 84.2.1, the move to SPDX metadata and explicit package data preserved the bytes of 160 application files and four license and notice files. At a fixed source timestamp the direct build, isolated build and rebuild from the source distribution produced identical wheels. The installed wheel returned the same parameter catalog as the source checkout. The [wheel test](../tests/test_python_package.py) compares the packaged files with the installer inventory on subsequent changes.

## Baseline inventory check

The local Linux scan used the published v0.9.100 assets at `9bdfcc6fa65c890a4d2673d312012220412230a2` and the Grype database built on 12 December 2026. Cached release and scanner bytes were checked against the requested digests and sizes. The application packages were read as archives. The [7 December scheduled scan](https://github.com/GregorioDalia/NewPat-Desktop/actions/runs/47904602283) supplied the comparison inventories.

| Syft target | Entries | Comparison |
| --- | ---: | --- |
| AMD64 scientific image | 535 | Same type, name, version and package URL for every record in the scheduled scan |
| WSL filesystem | 1,000 | Same records including multiplicity, 141 Debian and 859 Go entries, using the original gzip as an OCI layer |
| ARM64 scientific image | 532 | Verified the embedded tar digest, Mac build inventory and Linux ARM64 image configuration |
| Windows client and Ubuntu client | 13 and 2 | Scanner results supplemented with 4 and 2 explicit component identities |
| Apple Silicon client and Intel client | 11 each | Each package adds 4 explicit identities including Lima and CPython |
| Apple Silicon Lima and Intel Lima | 182 and 112 | Separate component inventories for the two bundles |

These are scanner entries. They can include multiple instances of a package. The R package registry uses a different counting method. Nine Syft inventories and four supplementary CycloneDX inventories were checked independently with Grype. Candidate associations need triage, particularly for Go modules where the shipped binaries lack function symbols. See [monitoring scope](CI_CD.md#published-component-monitoring).

### Comparing R packages across architectures

With `--include-desktop`, the [monitoring script](../.github/scripts/security_inventory.py) records `scientific_r` in `security-summary.json`. It checks each SBOM digest, Linux architecture and image ID against the recorded scan and release metadata. It compares package names and versions across the two images, lists entries without R build metadata separately and reports differences in the R version used to build otherwise matching packages. Missing or ambiguous evidence can make a comparison `unavailable`. The independent `direct_pins` comparison uses the checkout's [R pin table](../docker/scientific-runtime/r-packages.tsv) only when its SHA-256 matches the published manifest. This catches a shared version change on both architectures while avoiding comparisons with a different release's pins.

On v0.9.100, all 141 built package names and versions matched across architectures, including all 14 pins. The records also matched each image's `/usr/share/newpat/r-versions.tsv` in a separate archive check. Each SBOM contained seven further entries without build metadata, six Rcpp test packages and `translations`. For 34 of the 141 matching packages, the build metadata recorded R 4.4.0 on AMD64 and R 4.4.2 on ARM64. These included six direct dependencies (`jsonlite`, `patchwork`, `purrr`, `readr`, `readxl`, `tidyr`). Both images reported R base 4.4.2. These observations describe package builds. Keep the native numerical comparisons and the [image build checks](../docker/scientific-runtime/Dockerfile) for R package loading and samtools/HTSlib versions.

### Reviewing repeated associations

The [monitoring script](../.github/scripts/security_inventory.py) keeps the complete Grype reports and the raw match count in `candidate_associations`. Each archive in `security-summary.json` also has an `association_summary`. Within one report, a group shares the artifact type, name, version and package URL plus the advisory namespace and ID. Check file locations in the original report when a group covers several binaries. Missing package URLs have a separate count (`groups_without_purl`). Missing or malformed required fields leave a row in `ungrouped_occurrences`. The group count, additional occurrences and ungrouped rows add up to the raw count.

The following counts come from the v0.9.100 baseline with the Grype database built at `2026-12-12T06:22:59Z`. Every row could be grouped. Keep each report separate because architectures and sources can overlap.

| Report | Raw matches | Groups | With fix version | No fix reported | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| AMD64 scientific image | 1,397 | 1,397 | 795 | 601 | 1 |
| ARM64 scientific image | 1,391 | 1,391 | 795 | 595 | 1 |
| WSL filesystem | 732 | 637 | 113 | 523 | 1 |
| Windows client | 285 | 84 | 83 | 0 | 1 |
| Lima on Apple Silicon | 92 | 35 | 35 | 0 | 0 |
| Lima on Intel | 58 | 35 | 35 | 0 | 0 |
| macOS client, each architecture | 14 | 14 | 14 | 0 | 0 |
| Ubuntu client and four supplementary reports, each | 0 | 0 | 0 | 0 | 0 |

“With fix version” requires `fix.state` set to `fixed` and a consistent nonempty set of version strings. “No fix reported” covers `not-fixed` and `wont-fix` with an empty list. Missing, inconsistent or ambiguous evidence counts as unknown. Confirm the affected component, relevant platform and availability of a compatible build before acting. For example, all 84 Windows groups lack a package URL, and the 67 Python groups appear across four files. The scientific images associate CRAN `clipr` with a CPE for WordPress, which calls for an identity check. These counts guide review without suppressing matches or changing release criteria.

## Evidence reuse

In [CI 493](https://github.com/GregorioDalia/NewPat-Desktop/actions/runs/48911824417), the AMD64 scientific job and native parity job used checkout `03c68f92abea7c84975c371c7aaa9407722a0c52` and image `sha256:532fb4f275da2c6d49ff83c003d1782ebb43c06313937704ba4690ab8813f0f9`. Both reports covered 92 methods and 3,438 subcases with matching test sources. Their native suite steps took 629 and 585 seconds respectively, in parallel jobs. The ARM64 step took 365 seconds.

The parity job enables the caller admission experiment and runs the maternal BAM case with stored BAQ adjustments. The ordinary scientific job exercises the other mode. Matching method IDs alone would discard that distinction. Keep both paths until a reuse check can also identify the effective fixture and execution settings. Existing exact-image, checkout, qualification archive and release retry checks remain in force. These step times do not estimate end-user speed or the time saved by removing a job.
