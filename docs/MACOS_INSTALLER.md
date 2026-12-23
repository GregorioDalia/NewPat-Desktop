# Install NewPat on macOS

NewPat supports **macOS 14 or later**. In **Apple menu → About This Mac**, look for **Chip** or **Processor**, then choose the corresponding PKG in the [installer download table](../README.md#installers-by-platform).

| About This Mac | Package to choose | Scientific runtime |
| --- | --- | --- |
| Apple M-series chip | Apple Silicon (`arm64`) | ARM64 Lima guest and Linux ARM64 scientific image |
| Intel processor | Intel (`x86_64`) | AMD64 Lima guest and Linux AMD64 scientific image |

The package includes native Python and Lima, the graphical application, CLI and scientific image. The first launch needs virtualization, internet access for guest preparation and sufficient storage for the application, VM disk, image, input files and results. Homebrew, Docker Desktop and separate R or samtools installations are unnecessary.

## Install and start

1. Download the PKG for your architecture and compare its checksum with the release checksum.
2. Double-click the PKG and follow Installer. NewPat packages have no Apple Developer ID signature or notarization. If macOS reports that it cannot verify the package, dismiss the dialog, open **System Settings → Privacy & Security**, find the blocked item and choose **Open Anyway** if your device policy allows it. The app may need its own approval on first launch. [Apple's instructions](https://support.apple.com/en-us/102445)
3. Open **NewPat** from Applications. Keep the preparation window open while the application creates its dedicated Lima environment, imports the verified image and checks engine contracts.
4. When the main window opens, start with the bundled demo. **Environment and help → Open demo** prepares a first experiment with the bundled inputs. Review the draft and start the analysis. [First experiment in Italian](QUICKSTART_IT.md)

Later launches reuse the prepared environment. Analyses run locally with networking disabled in each analysis container.

For a review build, [check the installed commit and architecture](DISTRIBUTION.md#identify-an-installed-build). On Apple Silicon, the [short trial](MINI_SUITE_MAC.md) uses the matching ARM64 package. Record the first launch separately from a later run on an already prepared Lima instance. On Intel, use the x86_64 package and check the [demo counts](GUI.md#try-the-shared-example) on that installation.

An error during preparation leaves the environment unready. Record the message and package identity. On a managed Mac, involve the administrator if policy blocks installation.

## Application, data and mounts

| Item | Default location |
| --- | --- |
| Application | `/Applications/NewPat.app` |
| Command-line launcher | `/Applications/NewPat.app/Contents/Resources/NewPat.command` |
| User files | `~/Library/Application Support/NewPat-Desktop` |
| Data, runs and preferences | `data/`, `runs/` and `preferences.json` under the user directory |
| Runtime information and setup log | `.runtime/macos/runtime.json` and `.runtime/macos/setup.log` under the user directory |
| Lima home and instance | `~/.newpat/lima`, instance `newpat` |

In Finder, press **Shift–Command–G**, paste the user directory and press Return. The dedicated VM has an ownership record and is separate from other Lima or Docker Desktop environments.

The VM shares the user's home, `/Volumes`, `/private/tmp` and the account's temporary directory with read/write access. The app directory is mounted read-only when outside the home directory. Each analysis container gets only its selected inputs, read-only, and its run directory with write access. macOS permissions still apply to protected folders and external volumes.

Use `--data-dir` or `--runs-dir` before an analysis command to select destinations. To add a shared location, close other NewPat sessions, finish active analyses and run:

```bash
"/Applications/NewPat.app/Contents/Resources/NewPat.command" --runtime prepare --mount "/path/to/data"
```

The launcher also checks mounts when the application moves. It verifies VM ownership, preserves custom mounts and existing resource allocations, and can stop and restart the idle VM. A `mount-backup-*.json` file in `.runtime/macos` records the previous configuration and ownership information for recovery. Preparation verifies the current app manifest through the VM before marking it ready.

After an update under the same application path, a running VM can still see the previous bundle. If the installed manifest is valid on the Mac and missing or stale inside the VM, preparation requests exclusive access, checks for running containers, and restarts the idle VM once to refresh the share. If another NewPat session is using the runtime, finish its work, close it and reopen NewPat.

<a id="cli-e-diagnostica"></a>

## Command line and diagnostics

The installed launcher starts the client in `~/Library/Application Support/NewPat-Desktop/data`. Use absolute paths for files and directories. To refer to a file in the current Terminal folder, pass `"$PWD/sample.bam"`. The [example with the bundled trio](USER_GUIDE.md#plan-an-analysis-with-the-example-tables) uses this form for every input.

```bash
newpat_cli="/Applications/NewPat.app/Contents/Resources/NewPat.command"
"$newpat_cli" --runtime status
"$newpat_cli" --runtime ensure
"$newpat_cli" doctor --runtime
"$newpat_cli" self-test
"$newpat_cli" wizard
```

Initial preparation checks the archive and engine contracts. Run `self-test` explicitly for the numerical examples. `--runtime status` can report `repair_required` for a mount mismatch. After fixing the cause, reopen the app or use `--runtime prepare`. Keep the full error, setup log, macOS version, architecture and package identity when reporting a problem. After analyses finish, `--runtime stop` stops the dedicated VM.

## Compare worker settings on an Apple Silicon Mac

NewPat provisions its dedicated ARM64 guest with Rosetta disabled. R and samtools run natively. At first creation, NewPat assigns half the usable host RAM, taking the smaller of capacity and the current estimate of available memory when both are known. On macOS the estimate includes free and inactive pages. NewPat leaves one usable logical CPU for the host when it has more than one. For example, on an 8 GiB Mac with four usable CPUs and 6 GiB available, the new guest receives 3 GiB and three CPUs. If sizing cannot be measured or falls below the supported configuration range, preparation stops before starting the VM. Check the actual values with the installed launcher:

```sh
"/Applications/NewPat.app/Contents/Resources/NewPat.command" resources inspect
```

DNP block processing selects the R pool from the work available and the effective CPU and memory allocation, including container and cgroup limits. A 4 GiB allocation uses the same calculation as a larger allocation. You can set a lower ceiling for the R phase in the experiment settings. The preceding samtools acquisition phase has its own budget.

Earlier releases capped automatic block processing at two R workers on a small Apple Silicon guest. A three-repeat high-depth synthetic comparison on an 8 GiB M1 with the translated AMD64 engine (0.9.5, four guest CPUs and 3,905 MiB effective) had medians of 27.84 seconds at two workers, 36.09 at four and 29.87 in serial mode. The control and background profiles differed by less than 0.2 seconds across modes.

When a single samtools process is admitted on this Mac configuration, its chromosome outputs go directly into the pending pileup in BAM dictionary order. This avoids writing and reading an extra complete copy on the VM's scratch disk. The new file is published after all chromosomes finish successfully.

Across these Apple Silicon allocations, a single BAM uses the established reader. For two or more BAMs, DNP decodes ordinary samtools tabular blocks directly and can share one read across up to four samples when their projected columns fit the worker budget. The original reader also handles unusual input or blocks above 32 MiB. When an indexed chromosome's target interval spans at most half its length and excludes at least 1 million bases, samtools can restrict its scan to that interval while retaining the complete BED mask. The archived nine-BAM panel was too dispersed for this latter optimization.

The Mac worker benchmark compares serial execution, automatic execution with a ceiling of two workers, and the default automatic policy. Add `--include-four` for an explicit four-worker ceiling. The report records how many workers actually overlapped in the R calculation and how many samtools processes overlapped during acquisition. Compare the R phase separately when the acquisition counts differ. Each run uses the same BAM list, reference, DNP panel and Lima allocation. The report records total command time, pileup, indexing, R processing and observed worker counts, and checks the individual scientific tables and genotype matrix against serial execution. [Mac worker benchmark](../scripts/benchmark_macos_dnp.py)

`initial_prepare_seconds` measures the explicit VM preparation before the timed runs. Each run's `wall_seconds` includes the launcher's own startup checks. When timestamps are available, `startup.launcher_to_first_command_seconds` measures time from invoking the launcher to the first scientific command recorded by the client. It includes preparation, input checks and runtime verification. Two components are reported separately within that interval: `runtime_ensure_seconds` for the Lima check (including lock wait) and `engine_describe_seconds` for the client's subsequent engine probe.

The benchmark enables performance diagnostics for every condition. It saves the serial table checksums and the kernel and sampled container memory peaks when available. With the updated engine it also records block reads, logical input bytes, total time spent by workers reading and parsing, and total time spent on calculation. Workers can overlap. Use the calculation phase's elapsed time for timing comparisons. A stopped run can retain `work/dnp-block-progress.json` with the most recent totals for completed groups. **Export diagnostics** includes this file for standalone runs and workflow steps.

Save the script in Downloads. Prepare a text file with one BAM path per line in a fixed sample order. Start with one representative indexed BAM, the matching indexed reference and the same panel as the slow run. Keep the Mac connected to power, use the same storage and close other analyses. From Terminal, replace the input paths below with your own. Choose a new output directory for each invocation.

```sh
"/Applications/NewPat.app/Contents/Resources/python/bin/python3.12" -I \
  "$HOME/Downloads/benchmark_macos_dnp.py" \
  --bamlist "$HOME/NewPat-data/bams.txt" --reference "$HOME/NewPat-data/genome.fa" \
  --panel "$HOME/NewPat-data/dnp-panel.txt" --output-dir "$HOME/NewPat-Mac-test"
```

One round runs each selected condition once. For repeated measurements of the same representative multi-BAM list, use `--rounds 3` in a fresh output directory. The order rotates to reduce the effect of warmed file caches. `benchmark.json` reports each run and the median total time per setting. Compare the spread, actual samtools concurrency, phase times and scientific table agreement before choosing the setting. If automatic mode already uses one worker, inspect the acquisition reason and measured CPU/RAM first. Preserve the per-run logs if a run fails. Reports and logs remain local and can contain paths or sample names.

A separate VM-allocation comparison can then change either the Lima CPU count or its memory while holding worker mode and inputs fixed. The DNP benchmark measures the engine in the installed package. The [Apple Silicon candidate trial](MACOS_CANDIDATE_TEST.md) compares the two callers with the existing 0.9.10 timings.

## Updates, resources and removal

Use **Check for updates**, then **Download and verify**. After verification the desktop shows the full path to the PKG. Choose **Show in Finder**, wait for running experiments to finish and quit all NewPat sessions. Open the selected PKG in Finder to start Installer. The app bundle and the account's data directory are separate.

**First installation.** Install the PKG, then open NewPat from Applications. First launch prepares the NewPat workspace and Lima instance listed above. Previous experiments and preferences are outside this installation.

**Moving from a candidate to a stable build with the same version number.** The updater only offers higher version numbers. Compare `source_commit` in `/Applications/NewPat.app/Contents/Resources/app/.distribution/macos-manifest.json` with the full commit of the published release tag. If they differ, download the published PKG for your architecture, verify its SHA-256 against the release checksums, close NewPat and run Installer. Recheck the installed manifest before recording stable-build test results.

Existing VMs keep the saved CPU and memory settings through restarts and upgrades. Older configurations do not record whether these numbers came from an earlier automatic profile or a manual change. To review a VM created with the earlier defaults, open **Environment and help → Environment resources**. The **Suggested VM allocation** row shows the measured proposal alongside the saved and effective values. To use it, enter the desired values under **Edit virtual environment limits** and review the preview. The text wizard accepts `:suggerito` for each field. For a running VM, the suggestion uses host capacity because its guest memory may already be in use. The resource settings show host, Lima VM and container allocations. When an analysis starts, NewPat also applies any tighter host CPU or memory limits to its run budget. The runtime measurement is required independently, and an existing guest retains its configured vCPUs and RAM. Preview any change to Lima RAM or CPUs and confirm it. NewPat backs up the previous configuration. A necessary restart has its own confirmation and active analyses block maintenance. Increasing the container limit alone cannot increase Lima's assigned RAM. [Resource guide](RESOURCES.md)

Removing the app bundle leaves its VM and user files in place. To remove the owned VM as well, close all analyses and run the following **before** removing the application:

```bash
"/Applications/NewPat.app/Contents/Resources/NewPat.command" --runtime remove-runtime
```

A later preparation will recreate the runtime. Data and results stay in the user directory. Native PKG checks and mount-migration simulations cover packaging and recovery logic. Results for an actual Lima VM, Finder interactions and Gatekeeper belong to the tested device and architecture. See the [validation record](VALIDATION.md), [user guide](USER_GUIDE.md) and [release notes](https://github.com/GregorioDalia/NewPat-Desktop/releases).
