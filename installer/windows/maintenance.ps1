param(
    [ValidateSet('inventory', 'cleanup', 'recover')][string] $Operation = 'inventory',
    [string] $Project = '',
    [string] $TargetId = '',
    [int] $WaitForProcessId = 0,
    [string] $ReadyFile = '',
    [switch] $LibraryOnly
)

# Dot-sourced libraries declare their own Project/LibraryOnly parameters. Preserve
# this invocation before importing them so an ordinary command is not silently
# converted into a library import (or redirected to the default installation).
$newpatMaintenanceInvocation = @{
    Project = $Project; Operation = $Operation; TargetId = $TargetId
    WaitForProcessId = $WaitForProcessId; ReadyFile = $ReadyFile
    LibraryOnly = [bool]$LibraryOnly
}
# Ordinary maintenance uses the same ownership checks as uninstall, but protects
# the active, pending ZIP and most recent previous runtimes. No general prune exists.
. (Join-Path $PSScriptRoot 'uninstall-runtime.ps1') -LibraryOnly
. (Join-Path $PSScriptRoot 'repair-installation.ps1') -LibraryOnly
. (Join-Path $PSScriptRoot 'zip-common.ps1')
$Project = $newpatMaintenanceInvocation.Project
$Operation = $newpatMaintenanceInvocation.Operation
$TargetId = $newpatMaintenanceInvocation.TargetId
$WaitForProcessId = $newpatMaintenanceInvocation.WaitForProcessId
$ReadyFile = $newpatMaintenanceInvocation.ReadyFile
$LibraryOnly = $newpatMaintenanceInvocation.LibraryOnly

function Get-NewPatMaintenanceId([string] $Kind, [string] $Value) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try {
        $hash = [BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value.ToLowerInvariant()))).Replace('-', '').ToLowerInvariant()
        return ($Kind + '-' + $hash)
    } finally { $hasher.Dispose() }
}

function Get-NewPatMaintenanceSize([string] $Path) {
    Assert-NewPatRemovalTree $Path
    if (-not (Test-Path -LiteralPath $Path)) { return [long]0 }
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer) { return [long]$item.Length }
    $total = [long]0
    foreach ($file in @(Get-ChildItem -LiteralPath $Path -File -Recurse -Force)) { $total += $file.Length }
    return $total
}

function Assert-NewPatRepairableInstallation([string] $Project) {
    $manifest = Read-NewPatInstallerManifest (Join-Path $Project '.distribution\installer-manifest.json')
    $inventoryPath = Join-Path $Project '.distribution\application-files.json'
    $payload = Get-Content -LiteralPath $inventoryPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Assert-NewPatApplicationPayload $payload
    if ($payload.source_commit -cne $manifest.source_commit) { throw 'Inventario e manifest appartengono a versioni diverse; reinstallare il pacchetto.' }
    foreach ($entry in $payload.files) {
        $path = Get-NewPatRepairTarget $Project $entry.path
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or
            (Get-NewPatRepairFileHash $path) -cne $entry.sha256) {
            throw ('File applicativo mancante o modificato: ' + $entry.path + '. Reinstallare lo stesso pacchetto verificato.')
        }
    }
    return $manifest
}

function Get-NewPatMaintenanceBackups([string] $Project) {
    $root = Join-Path (Get-NewPatInstallLayoutHistoryDirectory) 'backups'
    Assert-NewPatInstallPathWithoutLinks $root -Tree
    $records = @()
    if (Test-Path -LiteralPath $root -PathType Container) {
        foreach ($directory in @(Get-ChildItem -LiteralPath $root -Directory)) {
            $path = Join-Path $directory.FullName 'repair-journal.json'
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
            try {
                $journal = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
                Assert-NewPatInstallationChannel $journal 'Il backup'
                if ($journal.schema_version -ne 1 -or $journal.app_dir -ine $Project) { continue }
                $records += [pscustomobject]@{
                    id = $directory.Name; path = $directory.FullName; status = $journal.status
                    created_utc = $journal.created_utc; recoverable = $false
                    reason = 'Backup dei file sostituiti; non rappresenta una precedente installazione completa.'
                }
            } catch { continue }
        }
    }
    return @($records | Sort-Object created_utc -Descending)
}

function Get-NewPatMaintenanceZipState([string] $Project, $Manifest) {
    # A missing marker in a managed versions/ directory must not turn a ZIP
    # maintenance command into one for a guided installation.
    if (-not (Test-Path -LiteralPath (Join-Path $Project '.runtime\zip-install.json')) -and
        -not (Get-NewPatZipRemovalRoot $Project)) { return $null }
    $root = Get-NewPatZipRoot $Project
    $current = Read-NewPatZipPointer $root
    if ($current.app_dir -ine $Project -or $current.version -cne $Manifest.version -or
        $current.source_commit -cne $Manifest.source_commit) {
        throw 'Riprendere la versione ZIP attiva dal collegamento locale nella cartella NewPat.'
    }
    $pendingPath = Join-Path $root 'pending.json'
    Assert-NewPatActivityPathWithoutLinks $pendingPath
    $update = $null
    if (Test-Path -LiteralPath $pendingPath) {
        $pending = Read-NewPatZipPointer $root 'pending.json'
        if ($pending.app_dir -ine $Project) {
            # Inspect metadata only. Never import code from a pending version.
            Get-NewPatZipRoot $pending.app_dir | Out-Null
            $path = Join-Path $pending.app_dir '.distribution\installer-manifest.json'
            Assert-NewPatActivityPathWithoutLinks $path
            $update = Read-NewPatVersionManifest $path $pending.version
            if ($update.source_commit -cne $pending.source_commit) {
                throw 'Versione ZIP in attesa diversa dal pacchetto installato.'
            }
        }
    }
    return [pscustomobject]@{ Current = $current; PendingPath = $pendingPath; Update = $update }
}

function Assert-NewPatMaintenanceZipRecovery($Zip) {
    if ($null -ne $Zip -and $null -ne $Zip.Update) {
        throw 'Completare prima l''aggiornamento ZIP in attesa dal collegamento locale nella cartella NewPat.'
    }
}

function Get-NewPatMaintenanceInventory([string] $Project, $Plan = $null) {
    $warnings = @()
    $manifest = Read-NewPatInstallerManifest (Join-Path $Project '.distribution\installer-manifest.json')
    $zip = Get-NewPatMaintenanceZipState $Project $manifest
    $keepHashes = @($manifest.assets.rootfs.sha256, $manifest.assets.scientific_image.sha256)
    $pendingRootfs = ''
    if ($null -ne $zip -and $null -ne $zip.Update) {
        $pendingRootfs = $zip.Update.assets.rootfs.sha256
        $keepHashes += @($pendingRootfs, $zip.Update.assets.scientific_image.sha256)
    }
    if ($null -eq $Plan) { $Plan = Get-NewPatRuntimeRemovalPlan $Project -InspectOnly }
    $backendPath = Join-Path $Project '.runtime\backend.json'
    $active = ''
    if (Test-Path -LiteralPath $backendPath -PathType Leaf) {
        $backend = Get-Content -LiteralPath $backendPath -Raw -Encoding UTF8 | ConvertFrom-Json
        Assert-NewPatInstallationChannel $backend 'La configurazione attiva'
        $active = [string]$backend.wsl_distro
        if (@($Plan.Targets | Where-Object { $_.Distro -ceq $active }).Count -ne 1) {
            throw 'Il runtime attivo non corrisponde a un registro verificato; nessuna pulizia viene proposta.'
        }
    }
    $previous = @($Plan.Targets | Where-Object { $_.Distro -cne $active -and $_.RootfsSha256 -cne $pendingRootfs } |
        Sort-Object @{Expression = { (Get-Item -LiteralPath $_.OwnershipPath).LastWriteTimeUtc }; Descending = $true}, Distro |
        Select-Object -First 1)
    $previousName = if ($previous.Count) { $previous[0].Distro } else { '' }
    $backups = @(Get-NewPatMaintenanceBackups $Project)
    # Preserve the archives referenced by the most recent saved manifest as well.
    foreach ($backup in @($backups | Select-Object -First 1)) {
        $oldManifestPath = Join-Path $backup.path 'files\.distribution\installer-manifest.json'
        if (Test-Path -LiteralPath $oldManifestPath -PathType Leaf) {
            try {
                $old = Get-Content -LiteralPath $oldManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
                Assert-NewPatInstallationProfile $old.installation_profile
                $keepHashes += @($old.assets.rootfs.sha256, $old.assets.scientific_image.sha256)
            } catch { $warnings += 'Manifest precedente non leggibile: gli archivi della cache saranno conservati.' }
        }
    }
    $runtimes = @($Plan.Targets | ForEach-Object {
        $isActive = $_.Distro -ceq $active
        $isPending = -not $isActive -and $_.RootfsSha256 -ceq $pendingRootfs
        $retained = $isPending -or $_.Distro -ceq $previousName
        $removable = [bool]$active -and -not $isActive -and -not $retained
        if ($isActive -or $retained) { $keepHashes += $_.RootfsSha256 }
        [pscustomobject]@{
            id = (Get-NewPatMaintenanceId 'runtime' $_.Distro); name = $_.Distro
            path = $_.Directory; size_bytes = (Get-NewPatMaintenanceSize $_.Directory)
            active = $isActive; retained = $retained; removable = $removable
            reason = if ($isActive) { 'Ambiente attivo.' } elseif ($isPending) { 'Ambiente della versione ZIP in attesa.' }
                elseif ($retained) { 'Ambiente precedente piu recente conservato.' }
                elseif (-not $active) { 'Nessun ambiente attivo verificato; completare prima la preparazione.' }
                else { 'Ambiente precedente verificabile; la rimozione richiede conferma e un nuovo controllo di proprieta.' }
        }
    })
    $cache = @($Plan.CacheFiles | ForEach-Object {
        $removable = [bool]$active -and $_.Sha256 -notin $keepHashes -and $warnings.Count -eq 0
        [pscustomobject]@{
            id = (Get-NewPatMaintenanceId 'cache' $_.Path); name = [IO.Path]::GetFileName($_.Path)
            path = $_.Path; size_bytes = (Get-NewPatMaintenanceSize $_.Path); removable = $removable
            reason = if ($removable) { 'Archivio precedente; integrita ricontrollata prima della rimozione.' }
                else { 'Archivio conservato per installazione o recupero.' }
        }
    })
    $canRepair = $true
    $repairReason = 'Ripete preparazione e autotest della versione installata; conserva dati e risultati.'
    try {
        Assert-NewPatMaintenanceZipRecovery $zip
        Assert-NewPatRepairableInstallation $Project | Out-Null
    } catch { $canRepair = $false; $repairReason = $_.Exception.Message }
    return [pscustomobject]@{
        schema_version = 1; platform = 'windows'; runtimes = $runtimes; cache = $cache; backups = $backups
        recovery = [pscustomobject]@{ id = 'current-installation'; recoverable = $canRepair; reason = $repairReason }
        warnings = $warnings
    }
}

function Assert-NewPatMaintenanceSelection($Inventory, [string] $Operation, [string] $TargetId) {
    if ($Operation -ceq 'recover') {
        if ($TargetId -cne 'current-installation' -or -not $Inventory.recovery.recoverable) {
            throw 'La riparazione richiesta non e disponibile. Reinstallare il pacchetto verificato.'
        }
        return
    }
    $selected = @(@($Inventory.runtimes) + @($Inventory.cache) | Where-Object { $_.id -ceq $TargetId })
    if ($selected.Count -ne 1 -or -not $selected[0].removable) {
        throw 'La destinazione non e un elemento NewPat precedente e rimovibile. Nessuna rimozione viene eseguita.'
    }
}

function Assert-NewPatMaintenanceNotCancelled([string] $ReadyFile) {
    if ($ReadyFile -and (Test-Path -LiteralPath (Join-Path (Split-Path -Parent $ReadyFile) 'cancelled.json'))) {
        throw 'Passaggio alla manutenzione annullato. Nessuna nuova operazione viene avviata.'
    }
}

function Wait-NewPatMaintenanceClient($Process, [string] $ReadyFile, [int] $TimeoutSeconds = 300) {
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while (-not $Process.WaitForExit(100)) {
        Assert-NewPatMaintenanceNotCancelled $ReadyFile
        if ([DateTime]::UtcNow -gt $deadline) { throw 'NewPat non e stato chiuso; nessuna manutenzione eseguita.' }
    }
    Assert-NewPatMaintenanceNotCancelled $ReadyFile
    if ($Process.ExitCode -ne 85) {
        throw 'La sessione non ha confermato il passaggio alla manutenzione. Nessuna modifica viene eseguita.'
    }
}

function Invoke-NewPatMaintenanceCleanup([string] $Project, [string] $TargetId, [string] $ReadyFile = '') {
    # Rebuild the selection under the same lease used by ZIP activation.
    $plan = Get-NewPatRuntimeRemovalPlan $Project
    $inventory = Get-NewPatMaintenanceInventory $Project $plan
    Assert-NewPatMaintenanceSelection $inventory 'cleanup' $TargetId
    $targets = @($plan.Targets | Where-Object { (Get-NewPatMaintenanceId 'runtime' $_.Distro) -ceq $TargetId })
    $cache = @($plan.CacheFiles | Where-Object { (Get-NewPatMaintenanceId 'cache' $_.Path) -ceq $TargetId })
    $selection = [pscustomobject]@{
        Targets = $targets; CacheFiles = $cache; RuntimeRoots = @(); CacheRoots = @(); ProtectedRoots = $plan.ProtectedRoots
    }
    Assert-NewPatMaintenanceNotCancelled $ReadyFile
    Invoke-NewPatRuntimeRemoval $selection
}

function Initialize-NewPatMaintenanceRecovery([string] $Project, [string] $ReadyFile = '') {
    # The update may have been scheduled after the initial inventory was shown.
    $manifest = Assert-NewPatRepairableInstallation $Project
    $zip = Get-NewPatMaintenanceZipState $Project $manifest
    Assert-NewPatMaintenanceZipRecovery $zip
    Assert-NewPatMaintenanceNotCancelled $ReadyFile
    if ($null -eq $zip) { return Join-Path $Project 'installer\windows\bootstrap.ps1' }
    if (-not (Test-Path -LiteralPath $zip.PendingPath)) {
        Write-NewPatJsonAtomic $zip.PendingPath $zip.Current
    }
    return Join-Path $Project 'installer\windows\install-zip.ps1'
}

function Write-NewPatMaintenanceReady([string] $Project, [string] $Path, [string] $Operation, [string] $TargetId) {
    $root = [IO.Path]::GetFullPath((Join-Path $Project '.runtime\maintenance')).TrimEnd('\')
    $full = [IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::GetFileName($full) -cne 'ready.json' -or (Test-Path -LiteralPath $full)) {
        throw 'Percorso della conferma di manutenzione non valido o gia utilizzato.'
    }
    Assert-NewPatInstallPathWithoutLinks ([IO.Path]::GetDirectoryName($full)) -Tree
    Write-NewPatJsonAtomic $full ([ordered]@{
        schema_version = 1; status = 'waiting-for-client'; operation = $Operation; target_id = $TargetId
    })
}

if (-not $LibraryOnly) {
    $lease = $null
    $result = 1
    $transcript = $false
    $failure = $null
    $logPath = $null
    $readyWritten = $false
    $parent = $null
    try {
        Assert-NewPatWindowsUser
        if (-not $Project) { $Project = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
        $Project = Resolve-NewPatInstallPath $Project
        Assert-NewPatInstallationLocation $Project
        $script:NewPatWsl = Join-Path $env:WINDIR 'System32\wsl.exe'
        $inventory = Get-NewPatMaintenanceInventory $Project
        if ($Operation -ceq 'inventory') {
            [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
            $inventory | ConvertTo-Json -Depth 12
            exit 0
        }
        Assert-NewPatMaintenanceSelection $inventory $Operation $TargetId
        $logDirectory = Join-Path (Get-NewPatInstallLayoutHistoryDirectory) 'logs'
        Assert-NewPatInstallPathWithoutLinks $logDirectory -Tree
        [IO.Directory]::CreateDirectory($logDirectory) | Out-Null
        $logPath = Join-Path $logDirectory ('maintenance-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ') + '-' + [Guid]::NewGuid().ToString('N') + '.log')
        Start-Transcript -LiteralPath $logPath -ErrorAction Stop | Out-Null
        $transcript = $true
        if ($WaitForProcessId -gt 0) {
            if ($WaitForProcessId -eq $PID -or -not $ReadyFile) { throw 'Passaggio dalla sessione NewPat non valido.' }
            $parent = Get-Process -Id $WaitForProcessId -ErrorAction Stop
            # Retain the exact process before acknowledgement; a reused PID must
            # never authorize maintenance after an unrelated process exits.
            $null = $parent.Handle
            Write-NewPatMaintenanceReady $Project $ReadyFile $Operation $TargetId
            $readyWritten = $true
            Wait-NewPatMaintenanceClient $parent $ReadyFile
        } elseif ($ReadyFile) { throw 'La conferma richiede un processo NewPat da attendere.' }
        $lease = Enter-NewPatInstallationActivity
        Assert-NewPatMaintenanceNotCancelled $ReadyFile
        if ($Operation -ceq 'cleanup') {
            Invoke-NewPatMaintenanceCleanup $Project $TargetId $ReadyFile
        } else {
            $worker = Initialize-NewPatMaintenanceRecovery $Project $ReadyFile
            # The child inherits the authenticated setup lease; it still performs
            # its own mutex, ownership, manifest, image and scientific checks.
            & (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') -NoProfile -ExecutionPolicy Bypass -File $worker -Resume
            if ($LASTEXITCODE -ne 0) { throw ('Preparazione non completata (codice ' + $LASTEXITCODE + '). Consultare setup.log.') }
        }
        $result = 0
    } catch {
        $failure = $_.Exception.Message
        [Console]::Error.WriteLine('Manutenzione interrotta: ' + $failure)
    } finally {
        Exit-NewPatInstallationActivity $lease
        if ($null -ne $parent) { $parent.Dispose() }
        if ($transcript) { try { Stop-Transcript | Out-Null } catch { } }
        if ($readyWritten) {
            try {
                Write-NewPatJsonAtomic (Join-Path (Split-Path -Parent $ReadyFile) 'result.json') ([ordered]@{
                    schema_version = 1; operation = $Operation; target_id = $TargetId
                    status = if ($result -eq 0) { 'succeeded' } else { 'failed' }
                    error = $failure; log_path = $logPath; finished_utc = [DateTime]::UtcNow.ToString('o')
                })
            } catch { [Console]::Error.WriteLine('Impossibile salvare il resoconto; conservare il log della manutenzione.') }
        }
    }
    if ($Operation -ne 'inventory' -and -not [Console]::IsInputRedirected) {
        try { Read-Host 'Premere Invio per chiudere' | Out-Null } catch { }
    }
    exit $result
}
