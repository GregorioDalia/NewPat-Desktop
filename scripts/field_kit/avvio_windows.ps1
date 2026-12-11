# Usare current.json di una installazione ZIP oppure NewPat.exe di un setup.
$ErrorActionPreference = 'Stop'

function Test-Candidate([string]$App) {
    if (-not $App) { return $false }
    $manifest = Join-Path $App '.distribution\installer-manifest.json'
    $python = Join-Path $App '.runtime\python\python.exe'
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf) -or
        -not (Test-Path -LiteralPath $python -PathType Leaf)) { return $false }
    try {
        $record = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
        return ($record.version -is [string] -and $record.version -ceq $kitVersion -and
                $record.source_commit -is [string] -and $record.source_commit -ceq $kitCommit)
    } catch { return $false }
}

function Find-Installation {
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
    $app = Find-Installation
    $python = Join-Path $app '.runtime\python\python.exe'
    & $python -I -B -X utf8 -u (Join-Path $PSScriptRoot 'avvia_kit.py') --app $app @args
    exit $LASTEXITCODE
} catch {
    Write-Host ("Avvio interrotto. " + $_.Exception.Message)
    exit 2
}
