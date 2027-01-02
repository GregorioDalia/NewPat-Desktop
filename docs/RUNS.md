# Run folders and records

Each experiment gets its own run folder. Open the experiment in NewPat and use its open-folder action to find the exact location. Use a new name for each execution or let NewPat generate one. You can change the results directory in Preferences or pass the global CLI option `--runs-dir`. [Default locations](USER_GUIDE.md#file-locations)

## Where to look first

| File or folder | What it contains |
| --- | --- |
| `run-report.html` | A report you can open in a browser, with status, inputs, samples, parameters, phases, resource information and warnings |
| `run.json` | The structured run record, including input metadata, settings, status and engine identity |
| `execution.log` | Commands, diagnostic messages and errors |
| `output/` | Scientific results and plots |
| `output/presentation/` | Labeled exports from individual analyses, when available |
| `sample-map.tsv` | The association between original sample files and internal IDs such as `sample_0001`, where applicable |
| `work/` | Engine request, input mapping, validation reports and retained intermediate files |

A workflow has a top-level run record and an `output/workflow/` folder. Its `plan.json` identifies the requested samples, roles, dependencies and steps. Read `workflow-state.json` for the status, artifacts and checksums of each step. Each `steps/<id>/` folder holds the request, `command.log`, `output/` and step-specific `work/`. Presentation exports are in `presentation/`. Compatible groups of SNP results have summaries in directories such as `snp_summary/group_0001/`.

## Interpret the status

| Status in the run record | Meaning |
| --- | --- |
| `preparing` | NewPat is checking inputs and preparing the environment. |
| `running` | The engine has started. A final status has yet to be recorded. |
| `planned` | A dry run prepared a request. For a workflow, inspect `work/engine-plan.json`. Calculated tables and `workflow-state.json` require execution. |
| `succeeded` | Execution and the required technical output checks completed. |
| `failed` | Preparation, execution or verification encountered an error. |
| `interrupted` | The client recorded an interruption, such as Ctrl+C. |

Check the overall status as well as the step status. A failed or interrupted workflow can contain valid results from earlier steps. A pending step may become `blocked`; an interrupted step may be `cancelled`. When NewPat cannot verify the workflow state, the report identifies the uncertainty. Scientific interpretation requires suitable reference data and review of any quality warnings.

If the engine finishes but NewPat cannot read the final workflow inventory, the run can show `failed` with error code `unverified`. Check the results drive and file permissions before deciding whether to repeat the run. A recorded failure or interruption retains its original cause even if the inventory subsequently becomes inaccessible.

If the last write to `execution.log` fails, the desktop flags the incomplete log separately. Check the experiment status and `log_error` in `run.json`. If NewPat cannot start the stop request, the experiment remains active and you can retry.

Find input validation in `work/input-validation.json`. Single analyses can record quality warnings in `work/scientific-validation.json`; workflows report them under the step's `artifacts.quality_warnings`. [Validation guide](INPUT_VALIDATION.md)

## Stop an experiment or remove its card

1. In **Activity**, select **Stop analysis** and confirm. A queued submission can be cancelled before the calculation starts. For a running experiment, wait for its final state and check the run folder for any files already produced.
2. Select **Remove from list** on the finished activity card or in **Experiments and results**. Removing a card hides the corresponding experiment from the desktop lists. Existing input files, outputs and logs stay on disk.
3. To list a saved experiment again, choose **Open existing results** and select the folder containing its `run.json`. A submission cancelled before run creation has only an activity card.

After an unexpected exit, the desktop checks the local runtime before offering to remove a run whose last recorded status was `running` or `preparing`. If the record changes during that check, refresh the archive to see the latest saved status. A damaged container name or an unavailable runtime can leave the run marked **Needs verification**. See [Inspect an incomplete run](#inspect-an-incomplete-run).

## Outputs by analysis

The paths below are relative to an individual run or to a workflow's `steps/<id>/` folder.

| Module | Results |
| --- | --- |
| DNPcall | Per-sample tables in `output/individual_outputs/`, genotype summaries in `output/summary/` and additional figures in `output/plots/` |
| SNPcall | `output/SNPcall_output.txt`, per-sample plots and tables in `output/summary/` when available |
| Contamination | `output/contamination_summary.txt` and sample-level `contamination_<sample>.txt` tables |
| Prenatal CPI | `output/Summary_FetalFraction_CPI.csv`, curves in `output/curves/` and PDF figures in `output/plots/` |
| Postnatal CPI | `output/Summary_Postnatal_CPI.txt` with one result per trio, and `output/<Trio>_sites.txt` with site-level details |
| Fetal sex | `output/Fetal_sex_summary.txt` and three tables in `output/` named `Autosomal_informative_sites.txt`, `X_informative_sites.txt` and `Y_sites.txt` |

Use the *individual count table* as the starting point for another module. Match the file against the sample map. In a workflow, use the plan and `workflow-state.json` to trace labels such as `table_0001` back to the sample. The artifact keys `snp-tables`, `cpi-pairs` and `cpin-trios` connect outputs to samples, pairs and trios. Numbering in `summary_rows` starts at the first data row and excludes the header.

### Acquisition records

SNP processing from BAM or CRAM keeps `work/snp_regions.bed`, `work/pileup.txt` and the preparation log. Imported pileups are recorded as original inputs. DNP processing uses a temporary pileup. Its acquisition records describe the resource allocation (`work/dnp-acquisition-budget.json`) and the strategy, tasks and observed concurrency (`work/dnp-pileup.json`). Both `work/dnp-pileup.json` and `work/snp-acquisition.json` record how the caller read the alignment.

| `index_access` | Input to samtools mpileup |
| --- | --- |
| `private-alignment-index` | Chromosome workers read the original BAM with the experiment’s private BAI or CSI. No panel BAM or second index is written. |
| `sequential-scan` | One scan of the original alignment, including when overlap checks rule out direct chromosome access. |
| `private-target-scan` | One scan of a temporary selection of reads overlapping the panel. |
| `private-target-index` | Chromosome workers read an indexed copy of the selected reads. This can occur in standalone calls without an experiment index and in older runs. Managed experiments avoid indexing intermediate BAMs. |

For a run with `strategy: indexed-chromosomes`, check `index_access` to distinguish the two indexed methods. On the direct path, `staged_bytes` is zero. This field measures temporary alignment selections and their indexes. It excludes the private index of the original file and the pileup itself.

With multiple DNP inputs, `indexed-chromosomes` schedules a separate task for every sample and target chromosome. The process records identify the sample, chromosome and task number. A supervised retry keeps the original task number. Each sample record identifies its own pileup and byte count. When a safety check prevents partitioning, `regional_fallback` identifies the reason. A failed bounded selection instead records `selection_fallback`. In that case discarded partial files can leave `staged_bytes` at zero even after work was done.

In a budgeted run, `parallel.planned_workers` records the count before the acquisition checks, `parallel.workers` the count assigned at dispatch and `parallel.reason` the reason.

In DNPcall, `parallel.budget.index_thread_limit` gives the allocation for private index creation before pileup. The optional `index_worker_limit` and `selection_worker_limit` describe how many sample files the engine can process together in each phase. For each `alignment-index` process, `extra_threads` records the number of decoders requested from samtools. Zero means the ordinary index command. For a threaded build, allow for the main and I/O threads as well. Use process timestamps to check actual overlap. Reusing an index within the same experiment does not start another index process.

When SNPcall builds a BAI during acquisition, `work/snp-acquisition.json` reports `alignment_index.extra_threads`. For an early R allocation, `parallel.budget.index_thread_limit` gives the total allowance. When the index is built during a coverage check, look for `index_extra_threads` in `parallel/snp/sample-estimates.json` or in `snp_probes` in `parallel/caller-admission/decision.json`. These counts describe the requested decoders. Reused indexes have no new decoder request.

### Private index records

The desktop records per-sample requests and outcomes under `parameters.alignment_indexes` in `run.json` and in `execution.log`. Each entry identifies the original BAM, the requested mode and, when confirmed, the effective index source. For a selected BAI, check the path, SHA-256 and verification result. A successful export records `saved_path`, size and digest. A failed export is separate from the analysis outcome. An exported index is outside the experiment archive and can contain coverage information.

The `alignment_index` action `external` identifies an explicitly selected BAI that passed the whole-file check. `external_indexes_selected` records availability and `external_indexes_used` records access during acquisition. Inspect `index_access` for the final method, including a sequential retry. A separate SNP coverage estimate can record `index_action` as `external` even if the caller later reads the BAM in order.

The `alignment_index` action `generated` records a fresh build. The action `reused` means an earlier step in **this experiment** already prepared the index. For an index built during an SNP coverage check, look for `index_action` in the estimate. A failed build stops the analysis.

Older development experiments may show `restored` when an experimental build imported an index from another experiment. Keep these records separate when comparing timings. Older runs can also contain a leftover `.newpat-index-transfer-*` directory under `work/` after an interrupted transfer. Indexes can reveal coverage information. Once the run has stopped and NewPat is closed, remove any such leftover directory before copying the run.

### Fetal sex records

For the [two maternal examples](../tests/fixtures/fetal_sex/README.md), the native column contains F or M. In a new 1.0 analysis the desktop and report both say **Not assessable** at the default settings because the autosomal and X counts fall below their minima.

Check the marker choices for autosomes, X and Y in the experiment settings. In the native engine output, DNP/DNP/SNP keeps the original summary columns and can return F, M or Undetermined in `Fetal_sex`. The other seven combinations add `Marker_autosomes`, `Marker_x`, `Marker_y` and `Classification_status`. The status is `unqualified_marker_combination`, `Fetal_sex` is `Not classified` and the five classification thresholds are `NA`. Read the available ratios alongside the regional site tables. Distinguish Y sites supplied (`N_Y_sites`), covered (`N_Y_covered_sites`) and used (`N_Y_sites_used`).

For new DNP/DNP/SNP and SNP/SNP/SNP runs, compare the [desktop result](GUI.md#select-fetal-sex-inputs) and PDF with the saved thresholds in `scientific-settings.json`. Both check `N_A_sites`, `N_X_sites` and `N_Y_sites_used` after exclusions and filtering. The percentage comes from the median of `200 × fetal_reads / (N_REF + N_ALT)` across the retained rows in `Autosomal_informative_sites.txt`. A missed minimum or an unavailable percentage gives **Not assessable**. When all minima are met, missing or discordant ratios give **Undetermined**. `MFF_A` measures mean reads per site. The original measurements and native classification stay in the summary table. Experiments predating the three minimum settings retain their recorded interpretation.

### Pause after calling

With **Review loci after calling**, the first experiment stores the producer steps in its plan and the pending analyses under `parameters.calling_review` in `run.json`. The desktop verifies the receipt, the saved draft and the caller output tables on resumption. Keep the experiment in place. **Review loci and continue** opens a second draft with the count tables, family roles and settings. Its `calling_run` identifies the original experiment. Each phase has its own status and outputs.

**New analysis from calling tables** stores the parent experiment and selected module in `calling_source`. Both routes recheck the original count tables when you preview and start the new analysis. For a mixed analysis keep the imported count tables as well as the caller outputs. If the original analysis requires a receipt and lacks an imported table’s SHA-256 digest, start a new experiment and select the table explicitly. For older archives without receipts, the desktop can detect a change since you opened the new draft, but cannot prove who produced the table.

New desktop runs record the declared and detected assemblies, when available, in the experiment parameters covered by the receipt. Removing the optional interface snapshot cannot change that recorded assembly. An assembly inferred solely from lists used with imported tables is a hint about the lists. Check the original source of the counts to establish their build.

The desktop also records the experiment title and a SHA-256 digest of the contents of `gui.json` in the receipt-protected parameters. A missing or mismatched interface snapshot cannot supply a title, family roles or thresholds for that experiment. The desktop uses the saved run parameters where available and omits the unrelated snapshot from exports. Review the reconstructed settings before starting a new analysis. To resume a paused calling review, restore the original snapshot.

New receipts (v3) also bind the original input paths to their engine aliases. Previous receipts remain readable. When reconstructing a plan without the interface snapshot, NewPat checks the mappings against the recorded input list and sample assignments. Earlier receipts cannot independently authenticate every resource alias. Review the selected files before starting. If the mapping is incomplete or ambiguous, restore the original files or select the inputs in a new experiment.

### Read identity decisions

In an affected step, the `read-identity` artifact points to `output/read_identity.tsv`. The table records the sample, marker coordinates, position, reason and action. Repeated positions are not separate marker counts. The detailed PDF shows decisions for the selected sample or family. Manual exclusions appear separately, including when a marker has both reasons. Preserve the final `read_identity` column in count tables when moving them between experiments. See [input validation](INPUT_VALIDATION.md#read-identity-in-dnpcall-and-snpcall).

### Manual exclusions

For each reviewed step, `output/workflow/workflow-state.json` records `locus_reviews` by table ID. Each entry gives the original and retained row counts (`total` and `retained`), excluded coordinates (`loci`), `source_sha256` and `filtered_sha256`. A DNP coordinate includes both positions. When present, `reasons` lists the optional explanations in the same order as `loci`.

For a CPI, inspect the tables for the reviewed pair or trio together. A locus may be absent from one table or present in all of them. The PDF summary counts a manually excluded coordinate once per family result. For Contamination and Fetal Sex the count refers to the selected sample. If there are exclusions, the detailed PDF lists their coordinates, marker type, family or sample, and any recorded reasons under the relevant analysis.

[Settings used](GUI.md#review-loci-after-calling) shows verified exclusions on reopening. Keep the installation's data directory with the original experiment. A results ZIP contains no copy of the independent receipt. For a run that requires one, a missing or mismatched receipt prevents verified review and PDF generation. [Archive verification](GUI.md#result-integrity-on-reopening-and-export)

## Back up and reopen an experiment

After the experiment finishes, close NewPat before copying the files. Keep these items together in your backup.

| What to keep | Why |
| --- | --- |
| Complete experiment directory, including `run.json`, `work/` and `output/` | The run record, inventories and original outputs are used together. For a paused calculation, preserve both the calling experiment and the later analysis. |
| Installation data directory, including `result-integrity/receipts.sqlite3` when present | This is where NewPat keeps the independent receipts for new runs. The exported results ZIP omits them. |
| Original inputs, including imported tables, reference and alignments | New analyses and IGV can require these files at their recorded paths. |

Choose separate data and results folders outside existing experiments. If an earlier installation used a folder inside an experiment, select a new location in **Preferences** before starting an analysis. Keep the existing files until you have verified the restored experiments. When listing files and exporting results, NewPat skips nested experiment folders identified by their own `run.json` or `gui.json` and private receipt directories. Save exports outside all experiment folders. NewPat stops the export and keeps the previous ZIP if it cannot list a results folder, a recorded output is unavailable or the ZIP members differ from the selected files in name or size. Check read permissions and restore any missing files. For recovery you can still save individual files or export diagnostics.

Use **Experiments and results → Open existing results** and choose the folder containing `run.json`. This registers its location. For a verified restore, use the data directory that holds the original receipt. Check the experiment status and any warnings before exporting a PDF or reusing counts. If the disk is unavailable, restore access and reopen the archive. A new copy of the results alone cannot replace a missing receipt. [Integrity checks](GUI.md#result-integrity-on-reopening-and-export)

## Reproduce a run

Check the source that produced the saved run before comparing it with the [currently installed build](DISTRIBUTION.md#identify-an-installed-build). In `run.json`, `source.newpat_version` gives the client version. A source checkout can also provide `source.git.commit` and `source.git.dirty`. Windows and Ubuntu packages can record `source.release.source_git.commit`. Retain the package identity separately when a run lacks commit metadata.

Keep the input and sample order, role assignments, panels, allele frequencies and effective scientific settings. By default `--input-hashes auto` calculates SHA-256 for files up to 16 MiB and stores metadata for larger files. The desktop and `workflow analyze` also hash all imported SNP and DNP count tables in the analysis plan, regardless of size. Choose `--input-hashes full` when a byte-level identity check is needed for large BAMs or references. Allow for extra full-file reads.

The engine mounts selected inputs read-only. Keep the source files unchanged until the run finishes. `work/input-mounts.json` maps paths to the names seen by the engine. `work/engine-request.json` or `work/engine-plan.json` describes the request, and `work/engine-compose.json` describes its execution environment. The run record identifies the client (`source.newpat_version`) and engine (`runtime.engine`). The module's effective settings are recorded in `work/effective-scientific-settings.json` and `output/scientific-settings.json`.

Keep a complete run directory when moving an experiment. Workflow records refer to files using relative paths. Preserve the original inputs separately and record the source run for any count tables reused in a new analysis. Review identifying names and paths before sharing results or logs.

<a id="misure-delle-prestazioni"></a>

## Performance measurements

To record timing, CPU and memory observations, select **Record performance diagnostics** in the desktop or put `--performance-diagnostics` before the scientific command. Open `run-report.html` and the `performance/` directory. Container memory, R process RSS and elapsed time describe different aspects of a run. Use the same inputs, settings and resource limits when comparing executions. [Performance guide](PERFORMANCE.md) · [Resources and memory](RESOURCES.md)

<a id="esecuzioni-incomplete"></a>

## Inspect an incomplete run

An unexpected exit can leave `preparing` or `running` in the record. On Ubuntu, for example:

```sh
newpat runs inspect
newpat runs inspect --run "/path/to/run" --json
newpat runs stop --run "/path/to/run"
```

Use the installed launcher for your platform and substitute the actual run directory. `inspect` reads runtime state. `stop` asks for confirmation and acts only on a container associated with the run. For scripted use, `--yes` confirms the operation. The recovery attempt records its outcome in `recovery.json` when applicable.

A confirmed stop returns exit code 0 when the recorded containers have been removed or the runtime confirms their absence. If all recorded containers are already absent, repeating the command leaves `recovery.json` unchanged. An empty command list cannot confirm absence.

During startup, Compose can still create a container after the original client exits. While creation is pending, `runs stop` records the request, reports `starting` and returns code 2. NewPat attempts to verify and stop that specific container for up to one minute. Check the same run with `runs inspect` and repeat `runs stop` if it remains active. A pending launch keeps its resource reservation and prevents an update until the producer has exited and the runtime is clear.

Code 2 indicates that cleanup or runtime identity needs attention. If an existing recovery journal is unreadable, NewPat leaves it intact and stops before issuing cleanup commands. Cancelling the prompt takes no action and returns 0. Once the cause is resolved, start a fresh run and retain the existing records.
