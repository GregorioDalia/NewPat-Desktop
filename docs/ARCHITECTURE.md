# NewPat architecture

NewPat runs on the user's computer. The Python client owns the desktop interface, guided terminal menu, CLI, preferences and run records. The desktop interface uses a local webview and a loopback service for the interface and local genomic tracks. Scientific computation runs in a Linux container that includes R, samtools, the six scientific programs and their dependencies. It can run a single analysis or an entire workflow plan.

## Components

| Component | Responsibility |
| --- | --- |
| `src/newpat/desktop/` | Desktop windows, local interface, experiments, results and IGV. |
| `src/newpat/desktop/web/result-session.js` | Track the selected result within one window and discard stale reads. A refresh matches the recorded identifiers within the module and marker group. An ambiguous or missing match returns the user to the overview. |
| `src/newpat/desktop/web/result-curves.js` | Draw the recorded CPI points locally. A combined plot uses one scale across pages. Each rendered plot has one keyboard tab stop and releases its point references on the next render. |
| `src/newpat/desktop/results.py`, `result_files.py`, `result_fields.py`, `result_summaries.py` | Open an archive, scope file access to the run, describe columns and assemble summaries. The overview resolves family IDs and sample aliases within each step and checks recorded digests on each request. |
| `src/newpat/desktop/jobs.py`, `src/newpat/desktop/admission.py`, `src/newpat_scientific/desktop_scheduling.py` | Queue submissions across desktop sessions and reserve CPU and memory for each admitted experiment until it finishes. |
| `src/newpat/cli.py`, `wizard.py` | Commands, menu, input selection and confirmation. |
| `src/newpat/experiments/workflow_inputs.py`, `workflows.py` | Select alignment and reference files, bind read-only inputs, create runs and submit requests. |
| `src/newpat/experiments/analysis_plan.py`, `analysis_forms.py` | Validate selections and build separate SNP and DNP branches. Each family role points to an explicit imported sample or the caller step that produces its counts. |
| `src/newpat/experiments/engine_contract.py` | Check the engine description and the capabilities required by the selected workflow. The runner and the macOS package reader share this check. |
| `src/newpat/experiments/runner.py` | Resolve the image ID, probe the isolated engine, run the analysis and handle cancellation and diagnostics. |
| `src/newpat/experiments/recovery.py`, `src/newpat/desktop/lifecycle.py` | Check container identity and cleanup outcomes. The desktop discards observations if the recorded run changes during inspection. |
| `src/newpat/experiments/transport.py` | Access to a local Linux Docker Engine or the engine inside WSL2 or Lima. |
| `src/newpat/experiments/performance.py` | Optional client-side observation of container resources. |
| `src/newpat/storage.py` | Separation of data, results, program files and reserved destinations. |
| `engine/main.py` | Engine contract, verification of scientific source files and workflow dispatch. |
| `src/newpat_scientific/` | Shared validation, parameter catalog and input preparation. |
| `src/newpat_scientific/plan.py`, `executor.py` | Plan contract, dependencies and step execution inside the image. |
| `src/newpat_scientific/settings_data.json`, `settings.py`, `settings.R` | Parameter registry, Python/R validation, model constants and effective settings. |
| `src/newpat_scientific/dnp_pileup.py`, `dnp_blocks.R` | BAM and CRAM acquisition, pileup indexing and scheduling across samples and blocks. |
| `src/newpat_scientific/performance.py` | Optional cgroup and process sampling and phase events inside the engine. |
| `scientific/vendor/` | Bundled R programs and upstream scientific resources. |

The client and engine each ship their own copy of the preparation library. Python adapters validate counts, frequencies, loci and alleles, prepare the file formats required by R and check the resulting artifacts. Normalizations write working copies. Cases that require scientific interpretation generate traceable warnings. The scientific equations reside in the R programs.

## Adding a downstream scientific module

NewPat already passes a caller’s count tables to independently selected analyses and accepts imported SNP or DNP count tables. Each supported module has an explicit versioned interface. A new R file alone does not register an analysis in the engine or desktop.

| Integration step | Where to change NewPat | What to establish |
| --- | --- | --- |
| Record the reference | `scientific/vendor/`, `scientific/SHA256SUMS`, `tests/reference_r/` | Pin the supplied script and dependency versions. Obtain a small shareable input, the exact invocation and expected native results for each supported mode. |
| Prepare and validate inputs | `src/newpat_scientific/plan.py`, a module adapter alongside `contamination.py`, and `settings_data.json` | Declare accepted table types, extra resources, sample roles and editable parameters from the actual script. Reuse typed references and existing validators where their semantics match. |
| Execute and verify | `engine/main.py`, `src/newpat_scientific/executor.py`, `outputs.py`, `catalog.py` and `catalog_data/`, `docker/scientific-runtime/` | Register the script and interface. Bind the selected tables to a step, collect its documented outputs, check their contents and include required R packages in the image. |
| Expose the analysis | `src/newpat/experiments/analysis_plan.py`, `engine_contract.py`, `runner.py`, `cli.py`, `analysis_forms.py`, and `src/newpat/desktop/` | Add the explicit branch selection, forms, labels, summary and original file access. The client checks the module interface against the installed engine. |
| Qualify the integrated path | `tests/fixtures/`, `scripts/verify_five_modules.py` and `scripts/verify_five_module_workflow.py` are examples | Compare native R output and integrated output for supported inputs, empty/uninformative cases and invalid inputs. Check sample identities and compare the archived results after reopening the desktop. |

For example, the postnatal CPI adapter accepts explicit trios while Contamination works per sample. The fetal sex adapter accepts regional SNP or DNP counts for autosomes, X and Y from the same maternal sample. It also reads the historical combined autosome/X DNP table. The native engine preserves its historical summaries. For new desktop analyses, the client verifies the original tables, counts and thresholds, then assesses DNP/DNP/SNP or SNP/SNP/SNP using the median autosomal fetal fraction and the three recorded ratios. [Fetal sex records](RUNS.md#fetal-sex-records) distinguish the raw and interpreted results.

## Workflow execution

The client builds a request, confirms the inputs and starts one container. The engine determines step order, prepares the files and binds downstream inputs to specific upstream outputs. The container requires neither the GUI nor the host CLI. Its contract uses paths assigned by Linux mounts.

`execute` runs one module. `execute-plan` runs an explicit dependency graph. The client command `workflow analyze` supports DNPcall and SNPcall, independently selected downstream analyses, imported SNP pileups and imported count tables. DNP and SNP branches can share BAM and CRAM alignments and each can feed Contamination, prenatal CPI and postnatal CPI with marker-compatible panels and frequencies. A SNPcall batch creates one step per sample. In alignment mode samtools prepares the pileup before R. For fetal sex, a maternal autosomal call can feed several analyses. Separate X and Y steps use the selected panel and caller for each chromosome.

Both entry points use the Python coordinator in `newpat_scientific/coordination.py`. It applies the assigned resources, supervises child processes, validates the scientific output and closes the step's temporary directories. The two R scripts compute the scientific results. The DNP script also estimates the pileup budget and launches its Python acquisition helper inside the supervised process group. For SNP alignments the coordinator runs the header, index and pileup commands before starting the scientific script. An imported SNP pileup skips those commands.

DNP and SNP branches normally run in sequence. Independent SNP calls can share one bounded pool in mixed plans. Serial mode runs one compute task at a time and nested pools remain serial. The [experimental comparison](WORKFLOW_CONTRACT.md#plan-execution) can admit simultaneous DNP and SNP calls within one allocation. The [client queue](RESOURCES.md#run-budget-and-workers) separately governs how many experiments can run. Failure stops further scheduling and blocks pending steps. A new run is required to repeat the plan. Interaction, language, preferences, runtime launch, installation and updates belong to the client and platform packages. Protocol identifiers are language-independent. [Workflow contract](WORKFLOW_CONTRACT.md) · [Engine reference](../engine/README.md)

## Platform runtimes

| Host | Execution environment |
| --- | --- |
| Windows | User-account Python and launchers call `wsl.exe` for the configured, dedicated WSL2 distribution. `newpat-engine ensure` starts its Docker Engine as needed. Checks, execution and cancellation use that engine. |
| macOS | The host-native client uses the dedicated Lima VM and its Docker Engine. Python and Lima are bundled. Intel uses an AMD64 guest. Apple Silicon runs native R and samtools in an ARM64 guest. Preflight checks engine identity and interfaces. |
| Linux | Ubuntu 24.04 LTS x86_64 uses the local Docker Engine and Compose with a `linux/amd64` container. The installed package uses `unix:///var/run/docker.sock`. It requires a system daemon without rootless mode or user namespace remapping. Results use the caller's UID/GID. |

The WSL transport runs with UID/GID 0 inside its dedicated environment. The Windows account that starts WSL determines access to Windows files.

## Client and engine contract

A single-analysis JSON request uses schema version 1 and one of `dnp-call-v2`, `snp-call-v3`, `contamination-v2`, `cpi-v5`, `cpin-v3` and `fetal-sex-v4`. The SNP interface identifies SNPcall 2.0 and its 17 required output columns. Both callers can append an optional `read_identity` column for samples with read identity decisions. Plans use their own schema version 1 and `workflow-plan-execution-v2`. Requests describe container paths, scientific parameters and destinations. The runner resolves the image to an immutable ID and checks that its description supports the required interface and modules. The engine validates the input files again before invoking R. `doctor --runtime` checks all six module contracts and `scientific-settings-v1` against the image.

Environment probes mount no user data. During analysis, `work/engine-compose.json` gives the container read-only binds for selected input files, read/write access to this run, a read-only image filesystem, dedicated temporary storage and disabled networking. This avoids copying large BAM and FASTA files and limits exposure of sibling files and other runs. Optional CPU, memory and PID limits are recorded. Effective resources and the requested execution mode constrain workers. The container PID limit also covers coordinating processes and threads.

## File paths and sample identity

`--data-dir` and `--runs-dir` select independent roots. Relative CLI paths are resolved against the working directory. Paths inside BAM lists are relative to the list. On Windows, the WSL transport accepts local fixed disks. UNC paths, network drives and removable devices are unsupported. The client translates paths separately from scientific arguments and builds argument lists directly. CLI and menu prevent a results directory from overlapping managed runtime or cache destinations.

DNPcall receives ordered aliases such as `sample_0001.bam`. The run record in `run.json` maps them to original files. Standalone Contamination, prenatal and postnatal CPI preserve individual names in prepared copies and reject collisions, including case-only differences. In plans, Contamination uses aliases such as `table_0001`. Prenatal and postnatal CPI use stable aliases for selected tables. State records link each table to its sample and producer step, and each native R result to its declared pair or trio. A branch can reuse one sample's counts across families and steps. Manual exclusions create private filtered tables for the selected step and preserve the original counts. [Exclusion records](RUNS.md#manual-exclusions) Prenatal CPI takes maternal cfDNA and father. Postnatal CPI takes mother, father and child. The maternal samples used in the two analyses can differ.

## Preferences and provenance

The guided menu stores data/results roots, reference and workflow defaults, checksum policy, worker limits, DNP block settings, optional container limits and scientific overrides. The user selects run names, samples and families per experiment. **Configure** saves changes explicitly. A direct CLI command uses its arguments, environment and distributed defaults. Windows guided setup uses `%LOCALAPPDATA%\NewPat-Desktop\preferences.json` by default. The [complete ZIP](WINDOWS_INSTALLER.md#complete-zip-installation) keeps `preferences.json` alongside `current.json`. macOS uses `~/Library/Application Support/NewPat-Desktop/preferences.json`. Installation configuration separately owns the program, cache and VM paths.

`newpat settings` lists defaults, types, bounds and constants. `--scientific-config PATH` and `--set module.parameter=value` apply validated overrides. Duplicate keys and inconsistent parameters are rejected. Each scientific step stores effective settings in `work/effective-scientific-settings.json`.

Each run has its own directory. `run.json` records parameters, inputs, path mappings, state, commands and image identity. `runtime.engine` identifies the verified R files and preparation code in the image separately from the client code. `execution.log` records client and engine messages. In plans, `output/workflow/workflow-state.json` records each step and its artifacts, with scientific messages in `steps/<id>/command.log`.

SNPcall from BAM or CRAM retains BED and pileup. Both SNP input modes retain the normalized panel. DNPcall retains the panel, BAM list, acquisition and block metrics. Its temporary BED and pileup are removed after completion. Contamination, prenatal and postnatal CPI retain prepared tables, normalized panels and required frequencies. Display copies use original sample names and link back to canonical results. Scientific values and sample associations are preserved.

Cancelling requests termination of the active process and removal of its container. Partial results remain available for investigation. A dry run records the request, inputs and planned command. Image availability and scientific results require an actual execution. Full provenance hashes all inputs before and after the run. Automatic mode hashes small files and records metadata for large ones. Reconciliation compares an incomplete record to observed container identity. Explicit stop requires an identity match and produces a separate report. [Runs and results](RUNS.md)

## Installation, updates and maintenance

Release manifests associate version, commit and checksums. The updater uses the release manifest for the installed platform and selects the matching architecture for macOS. The updater verifies a download before installer handoff. New preferences default to the stable channel. Users can select testing and opt into startup checks.

The Windows desktop installer manages separate local roots for the program, WSL, cache, user data and results. Roots must be writable, fixed, independent and free of path links. Repair and update identify the existing package by inventory, then back up changed components, recovery metadata and generated Python before replacement. Unknown files remain in place. Obsolete files are removed only when they match the previous inventory. A modified obsolete component stays in place and is backed up. Account preferences, destination records, data and results survive uninstall.

WSL ownership depends on the registered distribution and destination. A missing owned distribution can be recreated in an empty destination while preserving the previous receipt. Changing its filesystem or location provisions a separate environment. Selecting new data or results roots leaves existing files where they are. WSL image provenance includes the Linux base, resolved package versions and engine. Builders may reuse an archive whose descriptor, content and checksum match the required component.

The launcher activates configuration after diagnostics and self-test succeed. Maintenance acquires an exclusive lock after the client exits and rechecks inventories, owned distributions, cache archives and backup records before changing anything. Selective backups support recovery of individual items. [Windows installer](WINDOWS_INSTALLER.md)

The macOS packages install `/Applications/NewPat.app` with host-native portable Python and Lima plus the bundled scientific archive for that package and version. The user workspace is `~/Library/Application Support/NewPat-Desktop` and `LIMA_HOME` is `~/.newpat/lima`. First launch provisions the dedicated guest and verifies the bundled archive. Provisioning may use the network. Analysis runs offline in an isolated container. The bundle includes a separate terminal launcher for CLI use. [macOS installer](MACOS_INSTALLER.md)

The Ubuntu package includes the scientific archive and uses the host's Docker daemon directly. APT installs missing dependencies. Granting daemon access is an administrative decision. [Linux installer](LINUX_INSTALLER.md)

## Resource controls and diagnostics

The desktop starts one preparation after an idle period. Measured CPU and memory determine how many queued experiments it can prepare together. Admission reserves CPU and memory for an experiment until it finishes. Each phase sizes its own worker pool within that allocation using the ready tasks and estimated memory costs. Completing a phase or another experiment does not resize an active reservation. When capacity is unknown, the desktop prepares and runs one experiment at a time. [Run budget and workers](RESOURCES.md#run-budget-and-workers)

A reconfiguration lock coordinates resource changes with analyses. The preview and its configuration hash prevent applying a stale change. WSL changes require confirmation because settings may affect other distributions. Lima is dedicated to NewPat. Native Linux applies container limits.

DNPcall checks every samtools exit, keeps stderr and records the strategy and observed concurrency in `work/dnp-pileup.json`. A failed acquisition stops the call. Its memory estimates guide scheduling. Hard container limits and kernel measurements provide separate evidence. Optional diagnostics record client-side samples, cgroup/process measurements and scientific phases with size limits and explicit missing-data indicators. A monitoring error preserves the scientific outcome. Numerical comparisons on representative cases and expert review are needed to assess scientific suitability. [Performance diagnostics](PERFORMANCE.md)
