# NewPat 0.9.100

## Candidate for desktop performance testing

This version follows the clean NewPat installation introduced in [0.9.99](RELEASE_0.9.99.md). The default maximum BAM pileup depth for DNPcall and SNPcall remains 2147483647. Benchmarks use the actual WSL2 or Lima runtime and keep the scientific filters fixed across modes.

DNPcall can acquire indexed chromosomes concurrently when a high or unknown depth previously prevented parallel admission. On supported Linux guests the coordinator divides the acquisition memory budget among the admitted samtools processes, applies a per-process address-space limit and monitors the children. A chromosome requiring another attempt runs on its own. Results are assembled in dictionary order after successful completion. CPU and memory assigned to the experiment determine the pool size on each platform. [Resource management](RESOURCES.md)

SNPcall batches the assembly of short base and quality windows in R. On a synthetic pileup of 100 loci at 10,000 reads, one serial run of the R calculation took 60.82 seconds with 0.9.99 and 48.74 seconds with this implementation. The exported table and R object matched byte for byte. The elapsed time covers the R step on Linux. The Windows and macOS field kit measures the complete analysis from BAM input.

## Windows 11 and Apple Silicon field measurements

The field kit compares serial and automatic execution on the installed application. Each tester supplies their two local BAMs, indexed reference and DNP panel. Supply the same SNP panel on both platforms, or use the technical SNP panel derived by the kit on both. The benchmark also exercises two synthetic alignments on the selected reference. Keep original BAMs and reference files on the testing device. The full installer workflow provides the matching `NewPat-Field-Benchmark` artifact. Extract it, open the included ZIP and follow `LEGGIMI.txt`.

Record the application build, effective guest resources, input identities, experiment status, table comparisons, wall time, stage durations and observed worker concurrency. Compare modes within each machine before comparing Windows and macOS. Retain separate results for the single-BAM DNP path, the two-BAM workload and the mixed workload. A difference in scientific tables or a failed experiment needs investigation before interpreting a shorter duration.

The 0.9.99 Windows field run on one BAM took 333.68 seconds, including 242.05 seconds of DNP acquisition with one simultaneous samtools process. Block calculation took 55.30 seconds with seven workers. These are field observations for that revision and machine. The 0.9.100 timings on Windows 11 and M1 are measured with the field kit.

[Installation](DISTRIBUTION.md) · [Performance diagnostics](PERFORMANCE.md) · [Research release acceptance](INSTALLER_ACCEPTANCE.md)
