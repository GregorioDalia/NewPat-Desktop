# NewPat 0.9.100

## Desktop changes

- **IGV on Windows.** The viewer could reject an unchanged reference FASTA or index when Windows reported different timestamps for the file path and the open file. You can now open the same indexed BAM from **IGV viewer** or from a site in **Experiments and results**. If a file changes during viewing, NewPat clears the failed view and lets you reopen it.
- **Closing a window.** Closing the desktop window while the local service is sending a response no longer causes a second response attempt and duplicate errors in the log.
- **Runtime resources.** If NewPat saves CPU or memory settings but cannot restart or verify the runtime, the desktop shows the reason and asks you to check the effective allocation.
- **New experiment.** The **Fetal sex** option explains before selection that a maternal BAM enables DNP and SNP calling. With existing maternal count tables it shows which DNP and SNP counts are needed. **Back** and **Continue** are at the top of the wizard and remain accessible while you scroll through parameters in a desktop window. [Desktop guide](GUI.md#set-up-an-experiment)

## Calling performance

DNPcall can acquire indexed chromosomes concurrently at high or unknown pileup depth. The coordinator divides the acquisition memory budget among the admitted samtools processes, applies a per-process address-space limit on supported Linux guests and monitors the children. A chromosome requiring another attempt runs on its own. Results are assembled in reference order. CPU and memory assigned to the experiment determine how many workers it can use. The default maximum pileup depth for both callers is 2147483647. [Resource management](RESOURCES.md)

SNPcall batches the assembly of short base and quality windows in R. For a synthetic pileup of 100 loci at 10,000 reads, one serial run of the R calculation took 60.82 seconds with 0.9.99 and 48.74 seconds with this implementation. The exported table and R object matched byte for byte.

## Field measurements

The compact field test ran on Windows 11 with WSL2 and on an Apple M1 with Lima, both using build `864020e`. The table shows elapsed time for DNP calling and contamination on the same single BAM. Each computer ran the serial mode once, followed by one automatic run. Speedup is serial time divided by automatic time. Run order, caching and variability can affect these single observations.

| Platform and guest allocation | Serial | Automatic | Speedup |
| --- | ---: | ---: | ---: |
| Windows 11, 32 CPUs and 15,858 MiB | 500.976 s | 146.705 s | 3.415× |
| Apple M1, 4 CPUs and 3,905 MiB | 500.723 s | 398.983 s | 1.255× |

The scientific table and settings signatures matched across modes and platforms for all seven benchmark runs per computer. The input checksums agreed before and after each suite. Across computers the BAM, its index and the DNP panel had matching hashes. The local reference FASTA and FASTA index differed, so the timing comparison is within each computer. In the synthetic family test both systems returned the expected 4% maternal contamination, 8% prenatal fetal fraction, postnatal CPI of 8 and male fetal-sex estimate.

For the short synthetic workload, one automatic run took slightly longer than one serial run on each machine. Two simultaneous synthetic experiments delivered 1.64× the throughput of isolated automatic runs on Windows and 1.61× on the M1. These are observations for those workloads and guest allocations. After these field tests, the IGV, resource feedback and wizard fixes were checked separately. The scientific engine used for the measurements is unchanged.

To repeat the measurements, use the `NewPat-Field-Benchmark` artifact from the installer build matching the installed source commit. Extract the inner ZIP and follow `LEGGIMI.txt`. The kit uses one local BAM, its index, the indexed reference and a DNP panel. It generates its own data for the remaining tests.

[Installation](DISTRIBUTION.md) · [Performance diagnostics](PERFORMANCE.md) · [Installer acceptance](INSTALLER_ACCEPTANCE.md)
