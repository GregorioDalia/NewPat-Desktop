# Usare current.json di una installazione ZIP oppure NewPat.exe di un setup.
$ErrorActionPreference = 'Stop'
$startSeconds = [System.Diagnostics.Stopwatch]::GetTimestamp() / [double][System.Diagnostics.Stopwatch]::Frequency
$env:NEWPAT_KIT_STARTED = $startSeconds.ToString('R', [Globalization.CultureInfo]::InvariantCulture)

function Test-Candidate([string]$App) {
    if (-not $App) { return $false }
    $manifest = Join-Path $App '.distribution\installer-manifest.json'
    $python = Join-Path $App '.runtime\python\python.exe'
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf) -or
        -not (Test-Path -LiteralPath $python -PathType Leaf)) { return $false }
    try {
        $record = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($record.version -isnot [string] -or $record.version -cne $kitVersion -or
            $record.source_commit -isnot [string] -or $record.source_commit -cne $kitCommit) { return $false }
        # Bootstrap records the layout before activation. Ignore incomplete or stale entries.
        $state = Get-Content -LiteralPath (Join-Path $App '.runtime\installer\state.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $binding = Get-Content -LiteralPath (Join-Path $App '.runtime\backend.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        return ($state.phase -is [string] -and $state.phase -ceq 'ready' -and
                $state.source_commit -is [string] -and $state.source_commit -ceq $kitCommit -and
                $binding.source_commit -is [string] -and $binding.source_commit -ceq $kitCommit -and
                $binding.backend -is [string] -and $binding.backend -ceq 'wsl' -and
                $state.wsl_distro -is [string] -and $state.wsl_distro -and $state.wsl_distro -ceq $binding.wsl_distro -and
                $binding.runtime_image -is [string] -and $binding.runtime_image -cmatch '^sha256:[a-f0-9]{64}$' -and
                $binding.runtime_image -ceq $state.resolved_runtime_image)
    } catch { return $false }
}

function Find-Installation([bool]$Unattended) {
    $found = @()
    $standard = Join-Path $env:LOCALAPPDATA 'Programs\NewPat-Desktop'
    if (Test-Candidate $standard) { $found += $standard }
    $history = Join-Path $env:LOCALAPPDATA 'NewPat-Desktop\installations'
    if (Test-Path -LiteralPath $history -PathType Container) {
        foreach ($f in (Get-ChildItem -LiteralPath $history -Filter '*.json' -File)) {
            try {
                $layout = Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
                if (Test-Candidate $layout.app_dir) { $found += $layout.app_dir }
            } catch { continue }
        }
    }
    $unique = @($found | Sort-Object -Unique)
    if ($unique.Count -eq 1) { return $unique[0] }

    if ($Unattended) {
        throw "Trovate $($unique.Count) installazioni compatibili. Serve una sola installazione pronta di NewPat $kitVersion della stessa build del kit ($kitCommit)."
    }
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    try {
        $dialog.Title = "NewPat $kitVersion - Apri current.json (ZIP) oppure NewPat.exe (setup)"
        $dialog.Filter = 'Installazione NewPat|current.json;NewPat.exe'
        if ($unique.Count) { $dialog.InitialDirectory = $unique[0] }
        if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { throw 'Selezione annullata.' }
        $app = Split-Path -Parent $dialog.FileName
        $pointer = Join-Path $app 'current.json'
        if (Test-Path -LiteralPath $pointer -PathType Leaf) {
            $app = (Get-Content -LiteralPath $pointer -Raw -Encoding UTF8 | ConvertFrom-Json).app_dir
        }
        if (-not (Test-Candidate $app)) { throw "Scegli l'installazione NewPat $kitVersion corrispondente alla build del kit." }
        return $app
    } finally { $dialog.Dispose() }
}

try {
    $kitVersion = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'source-version.txt') -Raw -Encoding ASCII).Trim()
    $kitCommit = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'source-commit.txt') -Raw -Encoding ASCII).Trim()
    if ($kitVersion -cnotmatch '^[0-9]+\.[0-9]+\.[0-9]+$' -or $kitCommit -cnotmatch '^[a-f0-9]{40}$') {
        throw 'Identita del kit non valida. Estrai nuovamente lo ZIP della build.'
    }
    $unattended = @($args -match '^--suite(=|$)').Count -gt 0
    $app = Find-Installation $unattended
    $python = Join-Path $app '.runtime\python\python.exe'
    & $python -I -B -X utf8 -u (Join-Path $PSScriptRoot 'avvia_kit.py') --app $app @args
    exit $LASTEXITCODE
} catch {
    Write-Host ("Avvio interrotto. " + $_.Exception.Message)
    exit 2
}
