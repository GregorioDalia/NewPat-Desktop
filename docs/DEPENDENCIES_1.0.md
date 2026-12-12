# NewPat 1.0 dependency decisions

Engineering checkpoint, 12 December 2026. The [dependency review](https://github.com/GregorioDalia/NewPat-Desktop/issues/108) lists candidate versions and the reviewed [0.9.100 baseline](https://github.com/GregorioDalia/NewPat-Desktop/releases/tag/v0.9.100). Retaining a version keeps the current integration baseline until the evidence in the final column is available. A reviewed security finding can change that priority. No row grants release acceptance.

| Surface and source | Integration choice | Evidence and remaining checks |
| --- | --- | --- |
| [Scientific image](../docker/scientific-runtime/Dockerfile) | Use samtools and bundled HTSlib 1.25 in the candidate. Keep 1.21 only for the paired regression. | Compare the six-module suite, input identities, pileups and tables on each native architecture. See the [CI comparison procedure](CI_CD.md#isolated-samtools-comparison). |
| R, [14 direct package pins](../docker/scientific-runtime/r-packages.tsv) and scientific system libraries | Keep the R 4.4.2 base digest and dated CRAN snapshot to isolate the acquisition change. Record the resolved APT inventory at build time. | The baseline inventories agree on 141 R package names and versions across architectures. A rebuild can resolve different system packages. Check installed states, full package deltas, numerical results and plots before changing R or the snapshot. |
| [WSL filesystem](../installer/runtime/Dockerfile) | Keep Bookworm, Engine and CLI 29.9.2, containerd 2.4.2-3, Buildx 0.38.1 and Compose 5.6.1 for now. | The baseline filesystem has 141 installed Debian packages. New daemon or plugin versions require import, offline restart, mounts and Compose checks on the target WSL installation. |
| Windows client and [WebView2](../src/newpat/desktop/native/windows/dependencies.json) | Retain embedded CPython 3.12.10 and SDK loader 1.0.4314.35. Separate the loader from the host Evergreen runtime. | Check embedded ZIP contents and loader hashes. A new Python minor affects the client contract, installer, launcher and recovery. Confirm runtime version, trust, bridge and update paths on the installed client. |
| [Mac dependencies](../installer/macos/dependencies.json) | Keep standalone Python 3.12.16 and Lima 2.2.1 to preserve existing guest compatibility. | Both release PKGs supply Python and Lima. Check architecture, signed binaries, new and existing guests, mounts and suspend/restart before changing either. Record the guest OS, Docker and Compose after provisioning. |
| Ubuntu desktop and host frameworks | Keep the existing Python 3.12, GTK 3 and WebKitGTK 4.1 interfaces. WKWebView and WSL remain host-supplied. | The DEB contains the desktop and scientific archive. Record actual host package versions, test native file dialogs and exercise the installed launcher and engine separately. |
| [IGV.js](../src/newpat/desktop/web/vendor/manifest.json), [pdfmake and Roboto](../src/newpat/desktop/web/vendor/pdfmake/manifest.json) | Retain IGV.js 3.8.9 and pdfmake 0.3.15. An upstream change needs an identified benefit for the offline viewer or reports. | Verify the shipped JS bytes. For an update refresh licenses and integrity records, then compare indexed loci, native file access, PDF text, pagination and glyphs. |
| [Client tooling](../pyproject.toml), [quality tests](../.github/quality-requirements.txt) and [browser tests](../.github/gui-test-requirements.txt) | Retain pytest 8.4.2, coverage 7.17.0, Ruff 0.17.2 and Playwright 1.62.0 for comparable test selection. The setuptools floor is 75. | Review weekly dependency proposals against discovery, skips, branch coverage and browser output. Record the resolved backend when building a wheel. |
| [Build tools](../.github/scripts/install_inno.ps1) and [scanners](../.github/scripts/security_inventory.py) | Keep Inno Setup 6.7.3, Syft 1.55.0 and Grype 0.121.0. Separate scanner changes from changes in inventory scope. | Check compiler signature and digest, then test upgrade and recovery before a compiler change. Compare scanner updates against the same assets and database. |
| [Workflow revisions](../.github/workflows) | Pin checkout 7.0.1, setup-python 7.1.0, upload-artifact 7.0.2, download-artifact 8.0.2 and setup-buildx 4.4.1 in CI, native parity, review builds and monitoring. Keep build-push 7.4.0. The two publication workflows retain their previous pins. | Check source identity on each platform and compare uploaded and downloaded evidence across jobs. Review package transfers in a candidate build. Publication requires an independent review. |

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
