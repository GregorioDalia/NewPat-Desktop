# Real temporary-file inventory/selection tests, no installed WSL or registry writes.
param([switch] $ZipOnly)
. (Join-Path $PSScriptRoot 'maintenance.ps1') -LibraryOnly
. (Join-Path $PSScriptRoot 'zip-common.ps1')
$temporary = Join-Path ([IO.Path]::GetTempPath()) ('newpat-maintenance-' + [Guid]::NewGuid().ToString('N'))
$project = Join-Path $temporary 'app'
[IO.Directory]::CreateDirectory($project) | Out-Null
$checks = 0
function Assert-Test([bool] $Condition, [string] $Message) {
    if (-not $Condition) { throw ('FAIL: ' + $Message) }
    $script:checks++
    if ($ZipOnly) { Write-Host "PASS: $Message" }
}
function Assert-Rejected([scriptblock] $Action, [string] $Message, [string] $Expected = '') {
    $rejected = $false
    try { & $Action | Out-Null } catch {
        if ($Expected -and -not $_.Exception.Message.Contains($Expected)) { throw }
        $rejected = $true
    }
    Assert-Test $rejected $Message
}
function Add-MaintenanceFile([string] $Path, [string] $Text) {
    [IO.Directory]::CreateDirectory((Split-Path -Parent $Path)) | Out-Null
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
    return $Path
}
function Test-ZipMaintenance {
    # Two local ZIP projects share a real cache. No registry, WSL or network.
    $zipRoot = Join-Path $temporary 'NewPat'
    $zipCache = Join-Path $zipRoot 'cache'
    $zipWsl = Join-Path $zipRoot 'wsl'
    $zipClientVersion = '1.0.0'
    function Get-NewPatRemovalRegistrations { return @() }
    function Get-NewPatOnlineRepository { throw 'Offline test: cache miss.' }
    function Get-NewPatApplicationVersion { return $zipClientVersion }
    if ([IO.Path]::DirectorySeparatorChar -ne '\') {
        # Adapt only Windows drive and separator checks for the portable subset.
        function Resolve-NewPatInstallPath([string] $Path, [switch] $AllowUnavailable) {
            $full = [IO.Path]::GetFullPath($Path)
            if (-not $full.StartsWith($temporary + '/')) { throw 'Outside temporary root.' }
            return $full
        }
        function Get-NewPatRemovalPath([string] $Path) { return Resolve-NewPatInstallPath $Path }
        function Get-NewPatRepairTarget([string] $App, [string] $Relative) {
            return Resolve-NewPatInstallPath (Join-Path $App $Relative)
        }
    }
    function Add-ZipReceipt([string] $Hash, [int] $DaysAgo) {
        $distro = Get-NewPatRuntimeDistroName $Hash $zipWsl
        $receipt = Join-Path $zipWsl "registrations\$distro.json"
        Write-NewPatJsonAtomic $receipt ([ordered]@{
            schema_version = 1; installation_channel = 'desktop'; distro = $distro
            owner_id = ('a' * 32); rootfs_sha256 = $Hash; status = 'owned'
        })
        (Get-Item -LiteralPath $receipt).LastWriteTimeUtc = [DateTime]::UtcNow.AddDays(-$DaysAgo)
        return $distro
    }
    function Add-ZipVersion([string] $Version, [string] $Commit) {
        $app = Get-NewPatZipProject $zipRoot $Version $Commit
        Write-NewPatJsonAtomic (Join-Path $app '.runtime\zip-install.json') ([ordered]@{
            schema_version = 1; installation_method = 'zip'; root = $zipRoot
        })
        Write-NewPatJsonAtomic (Join-Path $app '.runtime\install-layout.json') ([ordered]@{
            schema_version = 1; installation_channel = 'desktop'; app_dir = $app
            runtime_dir = $zipWsl; cache_dir = $zipCache
            data_dir = (Join-Path $zipRoot 'data'); runs_dir = (Join-Path $zipRoot 'runs')
        })
        $assets = [ordered]@{}
        foreach ($kind in @('rootfs', 'scientific_image')) {
            $prefix = if ($kind -eq 'rootfs') { 'newpat-wsl-rootfs' } else { 'newpat-scientific-runtime' }
            $file = "$prefix-$Version-amd64.tar.gz"
            $path = Add-MaintenanceFile (Join-Path $temporary $file) "fixture $file"
            $assets[$kind] = [ordered]@{
                file = $file; sha256 = (Get-NewPatRepairFileHash $path); size = (Get-Item -LiteralPath $path).Length
                url = "https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v$Version/$file"
            }
            Get-NewPatAsset $assets[$kind] $zipCache $temporary | Out-Null
            [IO.File]::Delete($path)
        }
        $manifestPath = Join-Path $app '.distribution\installer-manifest.json'
        Write-NewPatJsonAtomic $manifestPath ([ordered]@{
            schema_version = 1; version = $Version; release_tag = "v$Version"; source_commit = $Commit
            installation_profile = (Get-NewPatInstallationProfile); runtime_image = ('sha256:' + ('f' * 64)); assets = $assets
        })
        Write-NewPatJsonAtomic (Join-Path $app '.distribution\application-files.json') ([ordered]@{
            schema_version = 1; installation_channel = 'desktop'; source_commit = $Commit
            files = @(@{path = '.distribution/installer-manifest.json'; sha256 = (Get-NewPatRepairFileHash $manifestPath)})
        })
        return [pscustomobject]@{ schema_version = 1; version = $Version; source_commit = $Commit; app_dir = $app }
    }
    Assert-NewPatZipRoot $zipRoot -Create
    Write-NewPatZipOwnership $zipCache 'cache'
    Write-NewPatZipOwnership $zipWsl 'runtime'
    $current = Add-ZipVersion '1.0.0' ('a' * 40)
    $next = Add-ZipVersion '1.0.12' ('b' * 40)
    $activeManifest = Read-NewPatInstallerManifest (Join-Path $current.app_dir '.distribution\installer-manifest.json')
    Write-NewPatJsonAtomic (Join-Path $current.app_dir '.runtime\backend.json') ([ordered]@{
        installation_channel = 'desktop'; wsl_distro = (Add-ZipReceipt $activeManifest.assets.rootfs.sha256 0)
    })
    Add-ZipReceipt ('c' * 64) 1 | Out-Null
    $currentPath = Join-Path $zipRoot 'current.json'
    $pendingPath = Join-Path $zipRoot 'pending.json'
    Write-NewPatJsonAtomic $currentPath $current
    $old = Add-MaintenanceFile (Join-Path $temporary 'old.tar.gz') 'obsolete'
    $unused = Join-Path $zipCache ((Get-NewPatRepairFileHash $old) + '-newpat-scientific-runtime-old.tar.gz')
    [IO.File]::Move($old, $unused)
    $initial = Get-NewPatMaintenanceInventory $current.app_dir
    $choices = @($initial.cache | Where-Object name -like '*1.0.12-*')
    $unusedId = (Get-NewPatMaintenanceId 'cache' $unused)
    Assert-Test ($initial.recovery.recoverable -and @($choices | Where-Object removable).Count -eq 2) 'before scheduling, the archives are unused and repair is available'
    # The update is scheduled after selection but before the maintenance lease.
    Write-NewPatJsonAtomic $pendingPath $next
    $pendingHash = Get-NewPatRepairFileHash $pendingPath
    $statePath = Join-Path $next.app_dir '.runtime\installer\state.json'
    $state = [ordered]@{ phase = 'awaiting_reboot'; installation_channel = 'desktop'; version = $next.version; source_commit = $next.source_commit }
    Write-NewPatJsonAtomic $statePath $state
    $inventory = Get-NewPatMaintenanceInventory $current.app_dir
    foreach ($item in $inventory.cache) { Write-Host "$($item.name) removable=$($item.removable)" }
    $protected = @($inventory.cache | Where-Object id -ne $unusedId)
    Assert-Test ($protected.Count -eq 4 -and @($protected | Where-Object removable).Count -eq 0) 'both sets of ZIP archives protected'
    Assert-Test (-not $inventory.recovery.recoverable) 'incompatible repair not offered'
    foreach ($item in $protected) {
        Assert-Rejected { Invoke-NewPatMaintenanceCleanup $current.app_dir $item.id } "cleanup rejected for $($item.name)" 'Nessuna rimozione'
    }
    Assert-Rejected { Initialize-NewPatMaintenanceRecovery $current.app_dir } 'repair cannot replace pending update' 'aggiornamento ZIP in attesa'
    Assert-Test ((Get-NewPatRepairFileHash $pendingPath) -ceq $pendingHash) 'pending pointer preserved'
    $nextPath = Join-Path $next.app_dir '.distribution\installer-manifest.json'
    Assert-Rejected { Read-NewPatInstallerManifest $nextPath } 'setup still requires the running build version' 'versione non supportata'
    $original = [IO.File]::ReadAllBytes($nextPath)
    $manifest = Get-Content -LiteralPath $nextPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $manifest.source_commit = 'd' * 40
    Write-NewPatJsonAtomic $nextPath $manifest
    Assert-Rejected { Invoke-NewPatMaintenanceCleanup $current.app_dir $unusedId } 'mismatched pending manifest blocks cleanup' 'diversa dal pacchetto'
    [IO.File]::WriteAllBytes($nextPath, $original)
    $manifest = Get-Content -LiteralPath $nextPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Invoke-NewPatMaintenanceCleanup $current.app_dir $unusedId
    Assert-Test (-not (Test-Path -LiteralPath $unused)) 'independent unused archive removed'
    foreach ($asset in @($manifest.assets.rootfs, $manifest.assets.scientific_image)) {
        $cached = Get-NewPatAsset $asset $zipCache ''
        Assert-Test ((Get-NewPatRepairFileHash $cached) -ceq $asset.sha256) "verified $($asset.file) available offline"
    }
    Assert-Rejected { Complete-NewPatZipActivation $zipRoot $next } 'reboot still required'
    # A reusable pending runtime can be older than the most recent prior environment.
    Write-NewPatJsonAtomic (Join-Path $next.app_dir '.runtime\backend.json') ([ordered]@{
        installation_channel = 'desktop'; wsl_distro = (Add-ZipReceipt $manifest.assets.rootfs.sha256 2)
    })
    $prepared = Get-NewPatMaintenanceInventory $current.app_dir
    Assert-Test ($prepared.runtimes.Count -eq 3 -and @($prepared.runtimes | Where-Object removable).Count -eq 0) 'active, previous and pending runtimes protected'
    $state.phase = 'ready'
    Write-NewPatJsonAtomic $statePath $state
    Complete-NewPatZipActivation $zipRoot $next
    Assert-Rejected { Get-NewPatMaintenanceInventory $current.app_dir } 'old command cannot offer stale inventory' 'versione ZIP attiva'
    foreach ($item in $choices) {
        Assert-Rejected { Invoke-NewPatMaintenanceCleanup $current.app_dir $item.id } "old command cannot delete $($item.name)" 'versione ZIP attiva'
    }
    Assert-Rejected { Initialize-NewPatMaintenanceRecovery $current.app_dir } 'old command cannot schedule repair' 'versione ZIP attiva'
    Assert-Test (-not (Test-Path -LiteralPath $pendingPath)) 'stale repair did not recreate pending pointer'
    $zipClientVersion = $next.version
    $fresh = Get-NewPatMaintenanceInventory $next.app_dir
    Assert-Test ($fresh.recovery.recoverable -and $fresh.cache.Count -eq 4) 'new version can resume ordinary maintenance'
    Assert-Test (@($fresh.cache | Where-Object { $_.name -like '*1.0.12-*' -and -not $_.removable }).Count -eq 2) 'newly active archives protected'
    foreach ($item in $protected) {
        Assert-Test ((Get-NewPatRepairFileHash $item.path) -ceq $item.name.Substring(0, 64)) "unchanged $($item.name)"
    }
    $worker = Initialize-NewPatMaintenanceRecovery $next.app_dir
    Assert-Test ($worker -eq (Join-Path $next.app_dir 'installer\windows\install-zip.ps1') -and
        (Read-NewPatZipPointer $zipRoot 'pending.json').app_dir -eq $next.app_dir) 'current ZIP repair schedules its own version'
    Assert-Test ((Initialize-NewPatMaintenanceRecovery $next.app_dir) -eq $worker) 'same-version repair can resume'
    [IO.File]::Delete((Join-Path $next.app_dir '.runtime\zip-install.json'))
    Assert-Rejected { Get-NewPatMaintenanceInventory $next.app_dir } 'missing marker does not bypass ZIP checks'

    $guided = Join-Path $temporary 'guided'
    [IO.Directory]::CreateDirectory($guided) | Out-Null
    Copy-Item -LiteralPath (Join-Path $next.app_dir '.distribution') -Destination $guided -Recurse -Force
    Assert-Test ((Initialize-NewPatMaintenanceRecovery $guided) -eq (Join-Path $guided 'installer\windows\bootstrap.ps1')) 'guided repair keeps its ordinary bootstrap'
}

$manifestFunction = (Get-Command Read-NewPatInstallerManifest).ScriptBlock
$repairFunction = (Get-Command Assert-NewPatRepairableInstallation).ScriptBlock
$backupsFunction = (Get-Command Get-NewPatMaintenanceBackups).ScriptBlock
$planFunction = (Get-Command Get-NewPatRuntimeRemovalPlan).ScriptBlock
$removeFunction = (Get-Command Invoke-NewPatRuntimeRemoval).ScriptBlock
try {
    $oldLocal = $env:LOCALAPPDATA
    try {
        $env:LOCALAPPDATA = Join-Path $temporary 'local'
        Test-ZipMaintenance
        Write-Host "PASS: $checks ZIP maintenance checks."
    } finally { $env:LOCALAPPDATA = $oldLocal }
    if ($ZipOnly) { return }
    # Exercise the real script entrypoint: imported -LibraryOnly parameters must
    # not swallow a caller's operation or replace its explicitly selected path.
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $start.Arguments = '-NoLogo -NoProfile -ExecutionPolicy Bypass -File "' +
        (Join-Path $PSScriptRoot 'maintenance.ps1') + '" -Operation inventory -Project "' +
        (Join-Path $temporary 'missing-app') + '"'
    $start.UseShellExecute = $false
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.RedirectStandardInput = $true
    $child = New-Object Diagnostics.Process
    $child.StartInfo = $start
    try {
        [void]$child.Start()
        $child.StandardInput.Close()
        if (-not $child.WaitForExit(30000)) { $child.Kill(); throw 'Maintenance entrypoint did not terminate.' }
        $entryError = $child.StandardError.ReadToEnd()
        Assert-Test ($child.ExitCode -eq 1 -and $entryError.Contains('Manutenzione interrotta:')) 'production entrypoint rejects a missing application instead of silently importing itself'
    } finally { $child.Dispose() }
    $script:manifest = [pscustomobject]@{
        source_commit = ('a' * 40)
        assets = [pscustomobject]@{ rootfs = [pscustomobject]@{ sha256 = ('1' * 64) }; scientific_image = [pscustomobject]@{ sha256 = ('2' * 64) } }
    }
    function Read-NewPatInstallerManifest([string] $Path) { return $script:manifest }
    function Assert-NewPatRepairableInstallation([string] $Project) { return $script:manifest }
    function Get-NewPatMaintenanceBackups([string] $Project) { return @() }
    $targets = @()
    foreach ($name in @('active', 'previous', 'obsolete')) {
        $directory = Join-Path $temporary $name
        Add-MaintenanceFile (Join-Path $directory 'ext4.vhdx') ('disk-' + $name) | Out-Null
        $receipt = Add-MaintenanceFile (Join-Path $temporary ($name + '.json')) '{}'
        (Get-Item -LiteralPath $receipt).LastWriteTimeUtc = [DateTime]::UtcNow.AddDays(
            $(if ($name -ceq 'obsolete') { -2 } else { -1 }))
        $targets += [pscustomobject]@{
            Distro = ('NewPat-Desktop-' + $name); Directory = $directory; OwnershipPath = $receipt
            RootfsSha256 = $(if ($name -ceq 'active') { '1' * 64 } elseif ($name -ceq 'previous') { '3' * 64 } else { '4' * 64 })
        }
    }
    $cache = @()
    foreach ($digit in @('1', '2', '3', '5')) {
        $path = Add-MaintenanceFile (Join-Path $temporary ('cache-' + $digit + '.tar.gz')) ('archive-' + $digit)
        $cache += [pscustomobject]@{ Path = $path; Sha256 = ($digit * 64) }
    }
    $script:plan = [pscustomobject]@{ Targets = $targets; CacheFiles = $cache; ProtectedRoots = @($project) }
    Add-MaintenanceFile (Join-Path $project '.runtime\backend.json') '{"installation_channel":"desktop","wsl_distro":"NewPat-Desktop-active"}' | Out-Null
    $inventory = Get-NewPatMaintenanceInventory $project $plan
    Assert-Test ($inventory.schema_version -eq 1 -and $inventory.runtimes.Count -eq 3) 'inventory contains exact owned runtimes'
    $active = @($inventory.runtimes | Where-Object active)[0]
    $previous = @($inventory.runtimes | Where-Object retained)[0]
    $obsolete = @($inventory.runtimes | Where-Object removable)[0]
    Assert-Test (-not $active.removable -and -not $previous.removable -and $obsolete.name -ceq 'NewPat-Desktop-obsolete') 'active and most recent previous runtimes are protected'
    Assert-Test ($obsolete.size_bytes -gt 0 -and @($inventory.cache | Where-Object removable).Count -eq 1) 'sizes reported and current/previous archives retained'
    Assert-Rejected { Assert-NewPatMaintenanceSelection $inventory 'cleanup' $active.id } 'active runtime cannot be selected'
    Assert-Rejected { Assert-NewPatMaintenanceSelection $inventory 'cleanup' $previous.id } 'retained runtime cannot be selected'
    Assert-Rejected { Assert-NewPatMaintenanceSelection $inventory 'cleanup' 'unrecognized-id' } 'unknown target cannot be selected'
    Assert-NewPatMaintenanceSelection $inventory 'cleanup' $obsolete.id
    Assert-NewPatMaintenanceSelection $inventory 'recover' 'current-installation'
    Assert-Rejected { Assert-NewPatMaintenanceSelection $inventory 'recover' 'backup-directory' } 'partial backups never authorize version rollback'
    function Get-NewPatRuntimeRemovalPlan([string] $Project, [switch] $InspectOnly) { return $script:plan }
    $script:removedSelection = $null
    function Invoke-NewPatRuntimeRemoval($Plan) { $script:removedSelection = $Plan }
    Invoke-NewPatMaintenanceCleanup $project $obsolete.id
    Assert-Test ($removedSelection.Targets.Count -eq 1 -and $removedSelection.Targets[0].Distro -ceq $obsolete.name -and
        $removedSelection.CacheFiles.Count -eq 0 -and $removedSelection.RuntimeRoots.Count -eq 0) 'cleanup delegates only the selected exact target, no roots or other runtime'
    $cacheTarget = @($inventory.cache | Where-Object removable)[0]
    Invoke-NewPatMaintenanceCleanup $project $cacheTarget.id
    Assert-Test ($removedSelection.Targets.Count -eq 0 -and $removedSelection.CacheFiles.Count -eq 1) 'cache cleanup delegates exactly one verified archive'
    [IO.File]::Delete((Join-Path $project '.runtime\backend.json'))
    $incomplete = Get-NewPatMaintenanceInventory $project $plan
    Assert-Test (@($incomplete.runtimes | Where-Object removable).Count -eq 0 -and @($incomplete.cache | Where-Object removable).Count -eq 0) 'without an active runtime ordinary cleanup remains unavailable'
    $ready = Join-Path $project '.runtime\maintenance\test\ready.json'
    [IO.Directory]::CreateDirectory((Split-Path -Parent $ready)) | Out-Null
    Write-NewPatMaintenanceReady $project $ready 'recover' 'current-installation'
    $ack = Get-Content -LiteralPath $ready -Raw -Encoding UTF8 | ConvertFrom-Json
    Assert-Test ($ack.status -ceq 'waiting-for-client' -and $ack.target_id -ceq 'current-installation') 'handoff acknowledgement identifies the requested action'
    Assert-Rejected { Write-NewPatMaintenanceReady $project $ready 'cleanup' 'target' } 'existing acknowledgement is never overwritten'
    Assert-Rejected { Write-NewPatMaintenanceReady $project (Join-Path $temporary 'outside\ready.json') 'cleanup' 'target' } 'handoff acknowledgement cannot escape application maintenance directory'
    Add-MaintenanceFile (Join-Path (Split-Path -Parent $ready) 'cancelled.json') '{}' | Out-Null
    Assert-Rejected { Assert-NewPatMaintenanceNotCancelled $ready } 'cancelled handoff cannot proceed after the client closes'
    foreach ($case in @(
        @{ Name = 'normal-exit'; Code = 0; Cancelled = $false; Accepted = $false },
        @{ Name = 'failed-client'; Code = 1; Cancelled = $false; Accepted = $false },
        @{ Name = 'confirmed-handoff'; Code = 85; Cancelled = $false; Accepted = $true },
        @{ Name = 'cancelled-handoff'; Code = 85; Cancelled = $true; Accepted = $false }
    )) {
        $caseReady = Join-Path $project ('.runtime\maintenance\' + $case.Name + '\ready.json')
        if ($case.Cancelled) {
            Add-MaintenanceFile (Join-Path (Split-Path -Parent $caseReady) 'cancelled.json') '{}' | Out-Null
        }
        $clientStart = New-Object Diagnostics.ProcessStartInfo
        $clientStart.FileName = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $clientStart.Arguments = '-NoLogo -NoProfile -Command "exit ' + $case.Code + '"'
        $clientStart.UseShellExecute = $false
        $clientStart.CreateNoWindow = $true
        $client = [Diagnostics.Process]::Start($clientStart)
        $authorized = $false
        try {
            $null = $client.Handle
            try { Wait-NewPatMaintenanceClient $client $caseReady 20; $authorized = $true } catch { }
            Assert-Test ($authorized -eq $case.Accepted) ($case.Name + ': only explicit exit 85 without cancellation authorizes mutation')
        } finally {
            if (-not $client.HasExited) { $client.Kill(); $client.WaitForExit(5000) | Out-Null }
            $client.Dispose()
        }
    }
    Set-Item Function:Assert-NewPatRepairableInstallation -Value $repairFunction
    $source = Add-MaintenanceFile (Join-Path $project 'source.py') 'verified source'
    $payload = [pscustomobject]@{
        schema_version = 1; installation_channel = 'desktop'; source_commit = $manifest.source_commit
        files = [object[]]@([pscustomobject]@{ path = 'source.py'; sha256 = (Get-NewPatRepairFileHash $source) })
    }
    Add-MaintenanceFile (Join-Path $project '.distribution\application-files.json') ($payload | ConvertTo-Json -Depth 8) | Out-Null
    Assert-NewPatRepairableInstallation $project | Out-Null
    Add-MaintenanceFile $source 'modified source' | Out-Null
    Assert-Rejected { Assert-NewPatRepairableInstallation $project } 'repair refuses a modified payload before any bootstrap execution'
    [IO.File]::Delete($source)
    Assert-Rejected { Assert-NewPatRepairableInstallation $project } 'repair refuses incomplete payload and asks for reinstall'
    Write-Host "PASS: $checks installation maintenance checks."
} finally {
    Set-Item Function:Read-NewPatInstallerManifest -Value $manifestFunction
    Set-Item Function:Assert-NewPatRepairableInstallation -Value $repairFunction
    Set-Item Function:Get-NewPatMaintenanceBackups -Value $backupsFunction
    Set-Item Function:Get-NewPatRuntimeRemovalPlan -Value $planFunction
    Set-Item Function:Invoke-NewPatRuntimeRemoval -Value $removeFunction
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Recurse -Force }
}
