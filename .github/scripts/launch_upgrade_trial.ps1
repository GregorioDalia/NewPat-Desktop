# Start from a reviewed checkout in a separate powershell.exe -NoProfile -File process.
param(
    [Parameter(Mandatory=$true)][string] $App,
    [Parameter(Mandatory=$true)][string] $Trial,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{64}$')][string] $Sha256
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
function Get-TrialDirectory([string] $Path) {
    $folder = Get-Item -LiteralPath $Path -ErrorAction Stop
    if (-not $folder.PSIsContainer) { throw 'Expected an existing directory.' }
    for ($entry = $folder; $null -ne $entry; $entry = $entry.Parent) {
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Choose local directories without links or junctions.'
        }
    }
    return $folder.FullName.TrimEnd('\')
}
$project = Get-TrialDirectory $App
$directory = Get-TrialDirectory $Trial
$bench = Join-Path $PSScriptRoot 'launch_upgrade_trial.py'
if ($project -ieq $directory -or
    $project.StartsWith($directory + '\', [StringComparison]::OrdinalIgnoreCase) -or
    $directory.StartsWith($project + '\', [StringComparison]::OrdinalIgnoreCase) -or
    $bench.StartsWith($directory + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Keep the delivery directory separate from the bench and installed code.'
}

# Apply the same ready-state and runtime checks as scripts/windows/run.ps1.
. (Join-Path $project 'scripts\windows\common.ps1')
. (Join-Path $project 'installer\windows\bootstrap-common.ps1')
$manifest = Read-NewPatInstallerManifest (Join-Path $project '.distribution\installer-manifest.json')
$state = Get-Content -LiteralPath (Join-Path $project '.runtime\installer\state.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($state.schema_version -ne 1 -or $state.phase -cne 'ready' -or
    $state.version -cne $manifest.version -or $state.source_commit -cne $manifest.source_commit -or
    $state.runtime_image -cne $manifest.runtime_image) {
    throw 'Complete preparation of the selected NewPat installation first.'
}
$configuration = Get-Content -LiteralPath (Join-Path $project '.runtime\backend.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Assert-NewPatRuntimeBinding $manifest $state $configuration
$python = Get-NewPatPython $project
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'The verified embedded Python is unavailable.'
}

$variables = '^(NEWPAT_.*|PYTHONDONTWRITEBYTECODE)$'
$saved = @(Get-ChildItem Env: | Where-Object { $_.Name -match $variables })
try {
    Remove-Item Env:NEWPAT_SETUP_ACTIVITY_TOKEN -ErrorAction SilentlyContinue
    Set-NewPatEnvironment $project
    & $python -I -B $bench --app $project --trial $directory --sha256 $Sha256
    $code = $LASTEXITCODE
} finally {
    foreach ($item in (Get-ChildItem Env: | Where-Object { $_.Name -match $variables })) {
        Remove-Item -LiteralPath ('Env:' + $item.Name)
    }
    foreach ($item in $saved) { Set-Item -LiteralPath ('Env:' + $item.Name) -Value $item.Value }
}
exit $code
