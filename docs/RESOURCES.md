# Resources and memory

NewPat runs the scientific engine in a Linux container. The physical computer, the environment that hosts the container, and the individual run each have their own limits.

| Level | What to check |
| --- | --- |
| Computer | Physical memory and CPU capacity of the host |
| Runtime environment | Memory and CPUs available to WSL2 on Windows, Lima on macOS, or the local Docker Engine on Ubuntu |
| Run | CPU, memory and process limits applied to this analysis container |

A container cannot use more memory than its environment can supply. For example, setting an 8 GiB container limit inside a 4 GiB VM still leaves the VM as the effective constraint. An unavailable measurement means that NewPat could not determine a value.

## Inspect the allocation

The VM suggestion leaves one logical CPU for the host when possible. A quota or affinity restriction that already leaves this much capacity counts towards that margin. On a 12-CPU host with a quota of 5 CPUs, NewPat suggests 5. The suggested memory is half the smaller of physical and effective capacity. When the guest is stopped, NewPat also considers available memory before halving the result. A running guest may already occupy much of that memory. Suggestions do not change an existing VM automatically.

Open **Environment and help** in the desktop or run `newpat resources inspect --json`. Inspect the effective values as well as the saved settings. Some VM changes require a restart before they take effect. Suggestions based on host capacity leave room for the operating system; the memory a particular analysis needs also depends on the sample, coverage and panel.

When changing VM settings in the text wizard, Enter keeps the current value, including an automatic setting. The token `:suggerito` adopts the suggested value. To configure explicit VM limits, specify both memory and CPUs. The tool previews the proposed changes before applying them.

<a id="budget-fisso-della-095"></a>
<a id="budget-del-run-e-numero-di-processi"></a>

## Run budget and workers

NewPat records the startup CPU, memory and worker ceilings in `run.json` under `resource_budget`. These ceilings reflect the measured runtime, the configured limits and the user’s request. On Linux, the engine also checks CPU quotas, memory limits and process limits in the process's own cgroup and its visible ancestors.

The desktop accepts additional experiments while others are running. After an idle period, the session starts one preparation. When the runtime admits a calculation, its existing measurement of CPU and memory determines how many queued submissions can prepare together. The session adds one preparation slot for each doubling of the smaller of the CPU count and the number of 128 MiB shares in the memory budget. This limits parallel reads on shared storage. If capacity is unknown, the session prepares one submission at a time. Admission frees the preparation slot for the next queued submission. The number of experiments actually calculating depends on the CPU and memory available across that user’s desktop sessions and CLI processes on the same runtime. Sharing the disk can also increase elapsed time. See **Activity** for the state of each submission.

Experiments submitted together from the desktop or CLI can share CPU and memory even when their results go to different directories. Each experiment reserves a share at admission and keeps it until completion. When all pending requests fit, the scheduler accounts for explicit CPU and memory limits on peers, including submissions still in the desktop preparation queue. A job that has since registered counts once, at the limits in its ticket. A backlog larger than the available slots uses proportional shares. A later experiment can begin when the runtime has enough unreserved CPU and memory. Otherwise it waits in submission-ready order. When capacity is unknown, one experiment calculates at a time. After a client crash, two spaced observations that its container has stopped allow reclamation of its reservation. [Desktop activity](GUI.md#set-up-an-experiment)

Clients in the same process notify local waiters when a reservation ends or a ready ticket receives a grant. A notification only prompts another check. Each waiter must still verify queue order, identity and capacity under the shared lock. The 300 ms polling interval covers changes by other processes and missed notifications. Cancelling a waiting desktop job also wakes its local waiter.

If a reservation is damaged, NewPat keeps it while its owner is active or its container may still be running. After the owner exits and two spaced checks confirm that the project is idle, NewPat preserves the damaged file with an `.invalid` extension outside the active queue. On a native Docker engine the grant has a separate `.daemon` record. After a crash, restore the original Docker context and check that engine before retrying. If the grant and the separate record disagree or neither identifies the engine, restore the original files from a consistent backup. Keep the reservation in place until the previous calculation has been accounted for. Windows keeps the name of the WSL distribution separately so that recovery checks the original daemon. If only the separate WSL record survives, NewPat still checks that distribution. If the names disagree beyond capitalization, NewPat blocks new calculations, updates and shared restarts. Check both distributions and restore the original reservation files from a consistent backup.

The numerical checks in `newpat self-test` join this queue one at a time. General execution options before `self-test` include `--cpus`, `--memory-mb`, `--pids-limit`, `--execution-mode`, `--max-workers` and `--performance-diagnostics`. For example, `newpat --execution-mode serial self-test` runs each check with one computational worker.

NewPat clients under the same Windows account share one queue across WSL2 distributions. A check for an abandoned container uses its original distribution's Docker daemon when that distribution is running. Before a shared restart, NewPat also checks custom distribution names recorded in active reservations. On Linux the launcher and clients using the default Docker socket share a queue whether `unix:///var/run/docker.sock` is implicit or explicit. Native clients also share grants when different contexts or socket aliases reach the same Docker daemon. NewPat measures the selected daemon and checks its identity again before launching the calculation. If you have switched contexts, select the original engine and retry. Separate Lima instances keep separate queues. Clients running older versions may still use independent queues.

In the [experimental paired comparison](PERFORMANCE.md#measuring-an-installed-windows-or-apple-silicon-job), the engine estimates relative work by counting target sites across samples. Each caller gets at least one worker when both can run. Memory follows the worker split within limits that allow for each coordinator and its largest estimated task. The engine keeps the ordinary schedule if either estimate is missing or the two minimum allocations cannot fit together. Counts of sites alone cannot predict the cost of coverage, index creation or storage access.

Before probing any BAM for overlap, the engine checks whether the DNP minimum and the base cost already required by the SNP memory model can fit together. If they cannot, the admission record contains the minimum allocations and leaves sample estimates empty. The ordinary callers still check their inputs and prepare the indexes they need. If the minima fit, admission still requires a workload estimate for each SNP sample.

During that check the engine can prepare two private indexes at once. All SNP inputs must be distinct BAMs of at least 16 MiB each with no private index yet. The initial allocation and the observed runtime must allow two workers and enough memory for both preparations. Otherwise the engine checks the samples one at a time. Each pair shares the remaining five-second coverage allowance. Time spent preparing the required indexes is outside that allowance.

The engine finishes the current pair before accepting another. An unavailable or oversized estimate prevents the next pair from starting. Any indexes already prepared remain available to the ordinary plan in the same experiment. The scientific callers start only after the admission decision. An admitted plan still runs one SNP sample at a time alongside DNPcall.

The planner rounds each caller's minimum working set, including coordinator memory, up to a whole MiB before applying the reserve. This keeps fractional measurements from leaving a caller just below its minimum when the other caller has room to spare. Both usable budgets must still fit within the experiment's grant.

Each phase plans its workers once its inputs are available. It reserves 20% of the assigned memory and accounts separately for the coordinator's resident memory. The general estimate considers twice the coordinator's resident memory and any module-specific estimate. A phase with unknown workload may run serially. Other experiments finishing do not expand an active experiment's allocation. This can leave spare capacity during long runs. Workload-specific memory checks and recovery still protect individual operations.

### Concurrency strategies

| Project | Design relevant to NewPat | Application |
| --- | --- | --- |
| [Snakemake](https://snakemake.readthedocs.io/en/stable/snakefiles/rules.html#resources) | Schedule jobs against declared resources. Requirements can be computed from the input when a job becomes ready. | Choose each phase's workers when the sample or target blocks are known. |
| [Cargo and GNU make](https://doc.rust-lang.org/cargo/reference/build-scripts.html#jobserver) | A shared number of slots coordinates parent and child processes. | Account for simultaneous experiments in one place. NewPat reserves memory as well as CPU and keeps independent clients on the same budget. |
| [Ninja](https://ninja-build.org/manual.html#ref_pool) | A separate pool can restrict operations that compete for a particular resource. | An option for future I/O scheduling if measurements on physical storage show contention. The current preparation queue uses the measured CPU and memory as a proxy. |

The choice of worker count uses no startup benchmark or periodic recalibration. Peak memory and throughput per phase can be compared on representative machines using the [benchmark procedure](PERFORMANCE.md). See also Mölder et al., [Sustainable data analysis with Snakemake](https://pubmed.ncbi.nlm.nih.gov/34035898/).

DNPcall makes two separate decisions:

1. **Acquisition.** Each BAM or CRAM has its own seven-column pileup. By default the first step that requires random access builds a private full-file BAI, CSI or CRAI for each alignment. An explicitly selected BAI must pass the [whole-file check](#lifetime-of-private-alignment-indexes) before this step. Later steps in the same experiment share that index. DNPcall can build up to two indexes at a time for a BAM batch with at least two inputs of 16 MiB or more and at least two admitted workers. Indexing finishes before the pileup workers start.
   - For one eligible BAM, workers read the original file by chromosome. For multiple samples, the same method applies when every file is a managed coordinate-sorted BAM of at least 16 MiB and the panel and budget allow chromosome partitioning. The engine verifies depth and overlap safety before splitting. A single pool handles all sample and chromosome combinations. The planner caps concurrency at the larger of the sample and target chromosome counts, subject to CPU, memory and worker limits. Each task applies the original BED mask to one file. Fragments are joined in dictionary order separately for each sample. The batch is published only after all samples are ready.
   - If depth evidence or paired-read handling prevents regional access, every sample gets an ordered scan of the original file. Other batches, including single-chromosome panels and serial runs, can use bounded ordered selection as described below. Scans are capped at one process per sample.
   - The planner charges each worker for one alignment and the largest target reference sequence. For multiple inputs, workers share up to half of the remaining working memory. For one input, they normally share 25%, or up to 40% for the first two when both estimates fit. Above a depth of 8,000, including the default maximum, eligible Linux engines divide the admitted pool's allowance among workers and enforce per-process address-space limits. An affected task retries on its own at the requested depth, retaining completed tasks. Without an available limiter, chromosome tasks require sufficient depth evidence from a private index. Multiple inputs can always be scanned one at a time.
   - For a sample whose fragments total at least 32 MiB, the coordinator can build its row map while joining them. The combined encoded rows stay below 8 MiB per invocation. This allowance excludes parser buffers and the decoded R objects. No additional worker or on-disk index is required.
2. **R calculation.** R checks the transferred map or indexes the sample's pileup separately. The block planner keeps complete locus windows and estimates memory from the largest actual block, including an indivisible group. A single worker pool handles all sample/block calculations. It applies the job's CPU, memory and worker limits and returns each result to its own sample in input order.

In automatic mode DNPcall can decompress BAM blocks in parallel while building a private BAI, even for a panel on one chromosome. The Linux engine applies the CPU, worker, process and memory limits separately to this phase. It charges twice the loaded R coordinator's memory per slot after reserving the coordinator's own memory. In a BAM-only batch, a file of at least 16 MiB can use two to four decoders if the allocation also covers the main and I/O threads. A single build therefore needs at least four slots to use decoders. When two sample workers are available, a four-slot allocation keeps two ordinary builds. With five to seven slots and all files eligible, the engine builds one threaded index at a time. Eight or more slots allow two threaded builds. An unpaired last file can use the full allocation. Serial runs, CSI and CRAI keep the ordinary index command.

For a pileup that uses one scan per sample, both callers can use the private full-file index to select panel reads in alignment order. This includes serial runs. The Linux engine needs coordinate-sorted BAM inputs of at least 16 MiB each and the `prlimit` file-size guard. Each temporary selection must be smaller than one eighth of its input and smaller than 64 MiB. It needs no additional index. If selection fails or reaches the limit, the caller discards the temporary data and scans the original input. For DNPcall this applies to the whole batch. These limits apply only to the optional copy. They never cap the number of reads used in a result. CRAM and mixed batches keep their ordinary scan for this path.

The single-BAM helper requests a 1 MiB HTSlib input buffer before starting the existing decoder pool. This only changes read granularity. Decoder concurrency and BAI geometry remain unchanged.

On WSL, automatic reference validation can use two reader threads plus the validating thread for uncompressed FASTA files of at least 8 MiB. It requires a managed experiment, a validated grant for at least three workers and 1,024 MiB of usable memory. Nested single-worker jobs, explicit worker overrides and serial mode retain synchronous reads. Two 1 MiB ranges can be outstanding while a third is consumed. The validator reads them in offset order and hashes every byte. The window ends before acquisition starts.

On the direct chromosome path, DNPcall and SNPcall pass the private BAI or CSI explicitly to `samtools mpileup -X`. They avoid writing and recompressing a panel BAM and building its CSI. When the span of all target windows on a chromosome covers at most half its length and omits at least one million bases, the worker queries that span. It retains the full BED mask and keeps all windows for that chromosome together. Managed CRAM inputs and mixed DNP batches use ordered scans to avoid indexing intermediate BAMs. Standalone helpers without an experiment index can still use a temporary indexed selection. See [acquisition records](RUNS.md#acquisition-records) for the actual method.

When overlap correction is enabled, both callers require a safety check before splitting reads by chromosome. They keep the chromosomes together if the active filters admit paired secondary or supplementary alignments, templates with more than two segments, segments whose order is unspecified, paired reads with no recorded name (QNAME `*`), or paired reads with an unknown mate reference. The same safeguard applies when the check cannot complete. To preserve samtools overlap correction, one process scans the original BAM in order or reads the indexed selection if one was already prepared.

For one coordinate-sorted BAM of at least 16 MiB with multiple target chromosomes, automatic mode can screen the records while building the private BAI. This uses the existing grant for two to four decoders. The installed HTSlib helper must match the samtools binary. Otherwise the engine uses the ordinary index command. The helper screens the whole file under mask 1796. A negative result also covers mask 3844, which additionally excludes supplementary alignments. This shortcut requires the standard pair flags and mapping-quality policy. A possible hit, another mask or a change to those other filters retains the separate panel check. The result is bound to the current alignment, private index and tool. A later caller still needs the matching panel evidence described below. Each experiment starts with a fresh index directory.

On the direct BAM path, the engine can divide this check into up to four groups of whole chromosomes for inputs of at least 16 MiB. It stays within the caller's worker and memory limits. Each process reads the same original input through its private index and writes only a count. The coordinator requires every count to be valid and zero before allowing the split. Single-worker acquisition is unchanged.

SNPcall can use a completed negative DNPcall check in the same experiment when every requested interval lies within a checked interval on the same chromosome. The input, private index, samtools binary and effective filters must match. The engine keeps the checked intervals and their digest alongside the private index until the invocation ends. No experiment reads another experiment's checks. Missing evidence, different filters or an uncovered interval require an independent check. Only supported three-column BED files up to 1 MiB qualify for grouping and interval comparison.

On Linux, process pools can use a process file descriptor (pidfd) for each child to wake the coordinator when any child exits. This applies to DNP and SNP pileup tasks and the coordinator for independent caller steps. The coordinator still checks for cancellation and resource limits at intervals of up to 50 ms while waiting. If the runtime cannot provide these descriptors, the coordinator uses the existing 50 ms polling interval. During bounded DNP pileup, Linux can stop reporting memory just before a worker exits. The coordinator requires these readings to remain unavailable for at least one 50 ms interval before it stops a worker for missing measurements. The address-space limit stays active throughout. A measured peak close to that limit still triggers immediate intervention.

Inspect `work/dnp-acquisition-budget.json`, `work/dnp-pileup.json` and `work/dnp-blocks.json` for a specific run. A BAM's compressed size alone predicts neither peak memory nor execution time. Compare like-for-like inputs, sample order and scientific settings. [Performance measurements](PERFORMANCE.md)

### SNPcall and downstream modules

When SNPcall needs a new private BAI, automatic mode can use two to four decompression threads for coordinate-sorted BAMs of at least 16 MiB. R grants a separate indexing allowance under the same CPU, worker, process and memory limits as DNPcall. The engine reserves two slots for the main and I/O threads, so at least four slots are needed. A single target chromosome still permits parallel indexing. A single-sample run asks R before building the index and reuses the decision for pileup. Serial mode, shared single-worker tasks, CSI and CRAI keep the ordinary index command.

When two samples are checked together before SNPcall or experimental caller overlap, each receives at most half the indexing allowance. Below eight slots the pair keeps two ordinary builds. An unpaired last sample can use the full allowance. The index phase finishes before the corresponding sample tasks start.

For a single SNP sample, a coordinate-sorted BAM with multiple eligible target chromosomes can use several samtools processes. Each process reads the original BAM with the same private full-file index. An adjacent BAI or CSI is never selected automatically. The acquisition planner considers the target reference lengths and run budget. It also monitors the pool's resident memory. If the pool exceeds its allowance or a regional read fails, NewPat discards the partial results and scans the original BAM with one process.

An existing pileup goes directly to the R analysis. The caller reads the pileup table once and expands reads for a block of SNP windows at a time, targeting 131,072 observations. Each locus retains its three positions, including those shared with a neighboring locus. A single deep locus can exceed the block target. Within a block, R distributes whole, ordered read groups and combines their bases and qualities in batches when every group has one to three observations and the values are present. Larger groups or missing values follow the general aggregation path. A later phase can distribute genotype likelihoods across independent loci. The likelihood phase considers extra workers at 2,048 informative loci or 1,048,576 informative reads distributed across at least two loci. The run budget can still select one worker.

For a batch, NewPat first tries to admit independent samples. It estimates working memory from pileup bytes, bounded BAM depth or coverage measured in the target windows. For coordinate-sorted BAMs and CRAMs with up to 2,048 SNP sites per sample, a coverage check can use the experiment's private BAI, CSI or CRAI. If needed, the engine prepares that index once before measuring coverage and reuses it for acquisition. The batch shares five seconds for optional checks. Required indexing remains subject to job cancellation and falls outside that allowance. A fixed one-worker grant skips these estimates.

For a batch of distinct BAM samples, each at least 16 MiB and without a private index yet, R checks the available capacity before estimation. If at least two workers fit the 768 MiB base per sample and R's own minimum, NewPat can prepare estimates in pairs. Each pair splits the remaining optional time equally. Both checks consume this allowance, even if they overlap. Mixed inputs, repeated samples and batches with previously prepared indexes keep sequential estimation.

In `parallel/snp/budget.json`, `estimate_worker_limit` is the maximum for preparation and `estimate_elapsed_seconds` measures that stage excluding the R budget query. In `parallel/snp/sample-estimates.json`, `estimate_seconds` includes `index_seconds`. The start of index preparation is `index_started_seconds` on the coordinator's monotonic clock relative to module initialization. The intervals can overlap. Use the batch duration for elapsed time.

Overlapping windows are included in the estimate. The planner budgets each sample separately. Independent samples whose combined estimates fit can overlap, using one computational worker per sample. A sample with unknown cost runs on its own. A sample processed individually can still use the ordinary parallelism of its eligible phases. Contamination can distribute independent input tables, prenatal CPI can distribute pairs, and postnatal CPI can distribute trios.

### Lifetime of private alignment indexes

By default each experiment builds its own alignment indexes in temporary storage. When a coverage check builds an index first, DNPcall and SNPcall can use that index later in the same experiment. Two experiments that select the same BAM have independent workspaces, even if both run in the same desktop session. The engine discards the working indexes when it exits. An optional export preserves a copy of the complete index of the original BAM. Exporting never triggers a second build or automatic reuse. See [index records](RUNS.md#private-index-records) for the corresponding actions.

An [explicit external BAI](GUI.md#choose-how-to-index-each-bam) replaces the build for one BAM. NewPat binds the selected file read-only, checks the SHA-256 of a temporary snapshot against the reviewed selection and verifies it before any caller or coverage probe can borrow it. The verification reads the BAM sequentially through all contigs, including records outside the panel. It checks BGZF blocks and end of file, coordinate order, reference count, bin coverage of each alignment span, chunk boundaries, linear offsets, per-reference metadata and the unplaced count. The check constructs no replacement BAI. The viewer applies the same coverage checks when a user selects a BAI for a track.

BAI contains no digest of its originating BAM. Passing the check establishes compatibility with the current layout within the supported subset. It cannot certify provenance. A matching name, date, dictionary or successful query alone cannot exclude missing reads. Verification is conservative and may reject other valid encodings, including indexes without count metadata or with different linear gap handling. Use the default build if verification fails. Changing the selected file invalidates the association.

Reading the entire BAM can cost more than building a new index. An external BAI also supplies no integrated paired-read screen. When needed, the caller runs that check separately before chromosome splitting. Original reference, header, panel, overlap and depth checks still apply. The selected index can be available even when a caller ultimately reads the original file sequentially.

## Limit a single run

Manual CPU and memory limits are ceilings. When a single experiment requests more than the measured capacity, NewPat passes the smaller allocation to the container. A limit set for one resource leaves the other automatic. If a measurement is unavailable, NewPat keeps the requested limit for that resource and runs one experiment at a time.

In `run.json`, `concurrent_execution.requested_options` preserves the original request for reuse. The `execution_options` and `resource_snapshot.container` fields show the limits sent to the container. The fixed budget for worker planning is recorded separately in `resource_budget`.

The `concurrent_execution` record includes `admission_attempts` and `admission_seconds`. These count checks and measure elapsed time from the first check to the grant, including lock acquisition, retries and any orphan checks. A successful first check has a nonzero cost even when `waited` is false. Desktop jobs also report `desktop_queue_seconds` from submission to the start of preparation and `submission_to_admission_seconds` from submission through admission. The last interval includes preparation and the other two intervals. Do not add them together.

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
