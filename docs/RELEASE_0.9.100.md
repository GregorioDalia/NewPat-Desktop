# NewPat 0.9.100

## Candidate for desktop performance testing

This version follows the clean NewPat installation introduced in [0.9.99](RELEASE_0.9.99.md). The default maximum BAM pileup depth for DNPcall and SNPcall remains 2147483647. Benchmarks use the actual WSL2 or Lima runtime and keep the scientific filters fixed across modes.

DNPcall can acquire indexed chromosomes concurrently when a high or unknown depth previously prevented parallel admission. On supported Linux guests the coordinator divides the acquisition memory budget among the admitted samtools processes, applies a per-process address-space limit and monitors the children. A chromosome requiring another attempt runs on its own. Results are assembled in dictionary order after successful completion. CPU and memory assigned to the experiment determine the pool size on each platform. [Resource management](RESOURCES.md)

SNPcall batches the assembly of short base and quality windows in R. On a synthetic pileup of 100 loci at 10,000 reads, one serial run of the R calculation took 60.82 seconds with 0.9.99 and 48.74 seconds with this implementation. The exported table and R object matched byte for byte. The elapsed time covers the R step on Linux. The Windows and macOS field kit measures the complete analysis from BAM input.

## Windows 11 and Apple Silicon field measurements

The compact field kit uses one local sample, `ID16_11.bam`, with its existing index, indexed reference and DNP panel. For the real sample it runs DNPcall and contamination once in serial mode and once in automatic mode. Each machine uses the same inputs and settings in both runs. The kit records their fingerprints and checks them again at the end.

The other timing cases use two deterministic synthetic BAMs, an artificial reference and independent DNP and SNP panels. They compare serial, automatic and two-worker execution, then run two automatic experiments together to measure throughput and actual overlap. A separate check exercises downstream analyses on synthetic family data. Extract the compact kit for the installed commit and follow `LEGGIMI.txt`. The ZIP originally attached to installer build #119 predates this suite.

Compare wall time, stage durations, CPU and memory use and observed worker concurrency within each machine. Verify table equality and telemetry status first. There is one measurement per isolated mode, with serial followed by automatic on the real sample. Cache effects and run-to-run variability can affect the ratio. Synthetic throughput describes the generated workload and should be reported separately from the time to process the real BAM.

The 0.9.99 Windows field run on one BAM took 333.68 seconds, including 242.05 seconds of DNP acquisition with one simultaneous samtools process. Block calculation took 55.30 seconds with seven workers. These are field observations for that revision and machine. The 0.9.100 timings on Windows 11 and M1 are measured with the field kit.

[Installation](DISTRIBUTION.md) · [Performance diagnostics](PERFORMANCE.md) · [Research release acceptance](INSTALLER_ACCEPTANCE.md)
