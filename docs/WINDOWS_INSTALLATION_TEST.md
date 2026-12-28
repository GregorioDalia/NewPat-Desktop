# Test an installed Windows release

For a short desktop check, choose **Environment and help → Open demo**, then review and start the experiment. The [Italian quick start](QUICKSTART_IT.md) gives the expected counts.

The package includes a synthetic suite for the six current modules and their workflows. It creates its own inputs. Finish setup, open **Windows PowerShell as your regular user** and select the instructions for your installation. Keep the first-launch observations and the synthetic report separate in the [candidate record](INSTALLER_ACCEPTANCE.md#candidate-observations).

## Complete ZIP

Open the extracted folder containing `1_INSTALL.cmd`. Inside it, open the installed `NewPat` folder containing `NewPat.lnk` and `current.json`. Click the File Explorer address bar, type `powershell` and press Enter. Identify the installed build.

```powershell
$current = Get-Content -Encoding UTF8 -LiteralPath '.\current.json' -Raw -ErrorAction Stop | ConvertFrom-Json
$current | Select-Object version, source_commit, app_dir
```

If the test requires a specific build, compare its version and commit with those displayed. Several review builds can share a version number. From the same PowerShell window, start the installed suite.

```powershell
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $current.app_dir 'scripts\windows\test-installed.ps1')
```

## Guided EXE

The guided installation records its active application directory in the registry. Check the installed version and commit first. A reused EXE can download a different stable payload.

```powershell
$app = (Get-ItemProperty -LiteralPath 'HKCU:\Software\NewPat\desktop' -Name app_dir).app_dir
$manifest = Join-Path $app '.distribution\installer-manifest.json'
Get-Content -Encoding UTF8 -Raw -LiteralPath $manifest -ErrorAction Stop | ConvertFrom-Json | Select-Object version, source_commit
```

Once you have identified the installation, run the suite in the same window.

```powershell
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $app 'scripts\windows\test-installed.ps1')
```

## Test report

The PowerShell execution policy option applies only to the process used for the test. The terminal prints the new session directory under `%LOCALAPPDATA%\NewPat-Desktop\collaudi`. Wait for completion. The suite opens the HTML report. To share the results, use **`report.zip` from that session** and review it for local paths or device information before sharing publicly.

## Expected results

The installed acceptance suite schedules 70 runs and expects 86 passing checks, including six expected input rejections, nine reproducibility comparisons and seven setup and integrity checks. A complete pass has zero failed, blocked or interrupted checks.

It verifies:

- Installed application, runtime, settings and resource identity.
- DNP, SNP, Contamination, prenatal CPI and postnatal CPI numerical outputs against independent expected values.
- Fetal sex on the two published maternal cfDNA examples. The suite runs the three-table input for both samples. It repeats each case with autosomal and X counts in one table and the original Y table. Each run compares the summary and all three site tables byte for byte with the published results.
- Prenatal read-count, percentage-only and combined filters, including empty curves. Postnatal scalar CPI and per-site reasons under genotype selection and trio coverage filters.
- Workflows from three BAMs, SNP pileup and tables, including a combined plan with all six modules.
- Sample IDs, family roles, parameters and artifacts actually produced.
- Equality of scientific tables in serial, automatic and two-worker execution.
- Invalid inputs rejected for the expected reason, and integrity of inputs, installation, preferences and test fixtures.

The suite creates its own inputs, runs and reports. A missing prerequisite, interrupted case or unrelated runtime failure cannot count as a pass. The report records the fixture provenance separately from the installed version. For execution speed on representative inputs, use the [performance guide](PERFORMANCE.md). For domain assessment, see the [validation record](VALIDATION.md).
