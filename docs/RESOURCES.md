# Resources and memory

NewPat runs the scientific engine in a Linux container. The physical computer, the environment that hosts the container, and the individual run each have their own limits.

| Level | What to check |
| --- | --- |
| Computer | Physical memory and CPU capacity of the host |
| Runtime environment | Memory and CPUs available to WSL2 on Windows, Lima on macOS, or the local Docker Engine on Ubuntu |
| Run | CPU, memory and process limits applied to this analysis container |

A container cannot use more memory than its environment can supply. For example, setting an 8 GiB container limit inside a 4 GiB VM still leaves the VM as the effective constraint. An unavailable measurement means that NewPat could not determine a value.

## Inspect the allocation

Open **Environment and help** in the desktop or run `newpat resources inspect --json`. Inspect the effective values as well as the saved settings. Some VM changes require a restart before they take effect. Suggestions based on host capacity leave room for the operating system; the memory a particular analysis needs also depends on the sample, coverage and panel.

When changing VM settings in the text wizard, Enter keeps the current value, including an automatic setting. The token `:suggerito` adopts the suggested value. To configure explicit VM limits, specify both memory and CPUs. The tool previews the proposed changes before applying them.

<a id="budget-fisso-della-095"></a>
<a id="budget-del-run-e-numero-di-processi"></a>

## Run budget and workers

NewPat records the startup CPU, memory and worker ceilings in `run.json` under `resource_budget`. These ceilings reflect the measured runtime, the configured limits and the user’s request. On Linux, the engine also checks CPU quotas, memory limits and process limits in the process's own cgroup and its visible ancestors.

The desktop accepts additional experiments while others are running. After an idle period, the session starts one preparation. When the runtime admits a calculation, its existing measurement of CPU and memory determines how many queued submissions can prepare together. The session adds one preparation slot for each doubling of the smaller of the CPU count and the number of 128 MiB shares in the memory budget. This limits parallel reads on shared storage. If capacity is unknown, the session prepares one submission at a time. Admission frees the preparation slot for the next queued submission. The number of experiments actually calculating depends on the CPU and memory available across that user’s desktop sessions and CLI processes on the same runtime. Sharing the disk can also increase elapsed time. See **Activity** for the state of each submission.

Experiments submitted together from the desktop or CLI can share CPU and memory even when their results go to different directories. Each experiment reserves a share at admission and keeps it until completion. Explicit CPU and memory limits on a peer leave the unused capacity available to other submissions. A later experiment can begin when the runtime has enough unreserved CPU and memory. Otherwise it waits in submission-ready order. When capacity is unknown, one experiment calculates at a time. After a client crash, two spaced observations that its container has stopped allow reclamation of its reservation. [Desktop activity](GUI.md#set-up-an-experiment)

Each phase plans its workers once its inputs are available. It reserves 20% of the assigned memory and accounts separately for the coordinator's resident memory. The general estimate considers twice the coordinator's resident memory and any module-specific estimate. A phase with unknown workload may run serially. Other experiments finishing do not expand an active experiment's allocation. This can leave spare capacity during long runs. Workload-specific memory checks and recovery still protect individual operations.

### Concurrency strategies

| Project | Design relevant to NewPat | Application |
| --- | --- | --- |
| [Snakemake](https://snakemake.readthedocs.io/en/stable/snakefiles/rules.html#resources) | Schedule jobs against declared resources. Requirements can be computed from the input when a job becomes ready. | Choose each phase's workers when the sample or target blocks are known. |
| [Cargo and GNU make](https://doc.rust-lang.org/cargo/reference/build-scripts.html#jobserver) | A shared number of slots coordinates parent and child processes. | Account for simultaneous experiments in one place. NewPat reserves memory as well as CPU and keeps independent clients on the same budget. |
| [Ninja](https://ninja-build.org/manual.html#ref_pool) | A separate pool can restrict operations that compete for a particular resource. | An option for future I/O scheduling if measurements on physical storage show contention. The current preparation queue uses the measured CPU and memory as a proxy. |

The choice of worker count uses no startup benchmark or periodic recalibration. Peak memory and throughput per phase can be compared on representative machines using the [benchmark procedure](PERFORMANCE.md). See also Mölder et al., [Sustainable data analysis with Snakemake](https://pubmed.ncbi.nlm.nih.gov/34035898/).

DNPcall makes two separate decisions:

1. **Acquisition.** For compatible coordinate-sorted BAM or CRAM alignments, NewPat scans the current files and builds temporary indices of the reads overlapping the panel when chromosome-level parallelism is useful. Each process reads the same set of BAMs, in sample order. The planner estimates memory from the sample count and reference. A single BAM uses up to 25% of the remaining working memory, with up to 40% available for the first two workers under the calibrated single-BAM conditions. A joint pileup can use up to half of the remaining working memory and charges the per-BAM estimate for each sample in each process. For both single and joint pileups, the number of processes is bounded by the eligible chromosome count, the assigned CPU and worker ceilings, and the number that fit the phase memory budget. For a depth above 8,000, including the default maximum, Linux scientific containers with an available address-space limiter and sufficient measured memory divide the acquisition allowance among the admitted processes and enforce an address-space limit on each worker. When a worker approaches its limit or fails, the engine waits for the other workers, retains the completed chromosomes and retries only the affected chromosomes one at a time at the requested depth. When this supervision is unavailable, the engine checks depth against the private target indices. Serial mode uses a single process. Inputs requiring a scan retain that path.
2. **R calculation.** The planner considers the number and size of available blocks, sample count and estimated memory per worker. It can keep larger blocks on a sufficiently provisioned run or divide substantial work more finely on a smaller allocation. It keeps complete windows and accounts for the largest actual block, including an indivisible group. In automatic mode, an allocation close to the base memory estimate reduces the target to the smallest complete group. The same CPU, memory and task calculation applies across all host platforms. In compatible joint pileups, a worker can share one block read across samples when the projected data fit its memory budget. Single-sample runs keep the established reader.

When overlap correction is enabled, DNPcall and SNPcall check the reads selected for the panel before splitting them by chromosome. A single process reads the selected alignments in order if the active filters admit paired secondary or supplementary alignments, templates with more than two segments, segments whose order is unspecified, paired reads with no recorded name (QNAME `*`), or paired reads with an unknown mate reference. The same safeguard applies when the check cannot complete. Processing these reads together preserves samtools overlap correction.

Inspect `work/dnp-acquisition-budget.json`, `work/dnp-pileup.json` and `work/dnp-blocks.json` for a specific run. A BAM's compressed size alone predicts neither peak memory nor execution time. Compare like-for-like inputs, sample order and scientific settings. [Performance measurements](PERFORMANCE.md)

### SNPcall and downstream modules

For a single SNP sample, a coordinate-sorted BAM with multiple eligible target chromosomes can use several samtools processes. NewPat scans the BAM and builds a temporary index for the selected reads. An adjacent BAI or CSI is optional. The acquisition planner considers the target reference lengths and run budget. It also monitors the pool's resident memory. If the pool exceeds its allowance or the temporary targets cannot be indexed, NewPat scans the original BAM with one process. An existing pileup goes directly to the R analysis. The caller reads the pileup table once and expands reads for a block of SNP windows at a time, targeting 131,072 observations. Each locus retains its three positions, including those shared with a neighboring locus. A single deep locus can exceed the block target. Within a block, R distributes whole, ordered read groups and combines their bases and qualities in batches when every group has one to three observations and the values are present. Larger groups or missing values follow the general aggregation path. A later phase can distribute genotype likelihoods across independent loci. The likelihood phase considers extra workers at 2,048 informative loci or 1,048,576 informative reads distributed across at least two loci. The run budget can still select one worker.

For a batch, NewPat first tries to admit independent samples. It estimates working memory from pileup bytes, bounded BAM depth or coverage measured in the target windows. For large BAMs with unbounded depth and panels of up to 2,048 SNP sites, it can scan the current BAM, build a private CSI index for the selected reads and use it to measure coverage. The batch shares one five-second budget for these measurements. Overlapping windows are included in the estimate. The planner budgets each sample separately. Independent samples whose combined estimates fit can overlap, using one computational worker per sample. A sample with unknown cost runs on its own. A sample processed individually can still use the ordinary parallelism of its eligible phases. Contamination can distribute independent input tables, prenatal CPI can distribute pairs, and postnatal CPI can distribute trios.

## Limit a single run

Global options go **before** the scientific command.

| Option | Effect |
| --- | --- |
| `--cpus N` | Container CPU quota |
| `--memory-mb N` | Container memory limit in MiB |
| `--pids-limit N` | Limit on processes in the container, including coordinators |
| `--execution-mode serial` | One computational worker at a time |
| `--execution-mode auto` | Plan with the resources and work available |
| `--max-workers N` | Upper bound on simultaneous computational workers |
| `--dnp-pileup-workers N` | Additional ceiling for DNP pileup acquisition |
| `--dnp-r-workers N` | Additional ceiling for the DNP R calculation |

The desktop shows the automatic CPU, memory and worker ceilings for the detected runtime in experiment settings. Each DNP phase chooses its allocation when its inputs are available. Switching to Manual starts from the available ceilings and lets you set a separate limit for either phase. The run-wide budget, serial execution, available work and memory can further reduce either pool.

For a serial or capped comparison, use the same sample and panel for each run. This Ubuntu example requests at most two workers:

```sh
newpat --execution-mode auto --max-workers 2 --performance-diagnostics dnp-call \
  --bam sample.bam --reference genome.fa --panel dnp-panel.txt
```

## Configure WSL2, Lima or Docker

- **Windows.** Memory and CPU entries in `.wslconfig` apply to every WSL2 distribution for the current account. NewPat previews the existing and proposed values, keeps unrelated settings and writes a backup. You can save changes and restart WSL later. Applying the change immediately requires separate confirmation of the shared WSL restart. Close other WSL work first. [Microsoft WSL configuration reference](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)
- **macOS.** The Lima VM belongs to NewPat. If it is running, changing its allocation requires confirmation of the stop and restart. NewPat checks ownership and preserves the existing VM data.
- **Ubuntu.** NewPat uses the local Docker Engine. Configure container limits for your runs. Docker permissions, service limits and host capacity also affect the actual allocation.

NewPat checks for active analyses before reconfiguring the environment. If the configuration changes concurrently, refresh the preview. Example commands for installations with the `newpat` launcher:

```sh
newpat resources inspect
newpat resources configure --memory-mib 8192 --vm-cpus 4
```

The second command previews the change. `--apply --yes` authorizes saving; `--restart` separately requests the runtime restart. When a saved change still needs a restart, the report can show `saved-restart-required`. With an immediate restart, success corresponds to `applied` after verification. Exit code 2 reports an incomplete restart or an allocation that still needs checking. The JSON backup records the path, hash and former content or absence of the system configuration file.

<a id="errori-di-memoria-e-codice-137"></a>

## Investigate exit code 137

Exit code 137 is consistent with a process receiving `SIGKILL`. To determine whether memory exhaustion caused it, open `run-report.html` and `execution.log`, and look for the recorded container status, `OOMKilled` and the limits in force. Missing runtime evidence leaves the cause undetermined.

Record the platform, physical RAM, effective runtime and container allocation, number of samples, and execution mode. After choosing an appropriate change, run a new experiment. The failed run keeps its logs and settings for comparison.
