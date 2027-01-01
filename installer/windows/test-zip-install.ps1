# Lifecycle guards with real local files; no WSL, registry or menu modifications.
. (Join-Path $PSScriptRoot 'zip-common.ps1')
$temporary = Join-Path ([IO.Path]::GetTempPath()) ('NewPat ZIP lifecycle & ' + [char]0x00e8 + '-' + [Guid]::NewGuid().ToString('N'))
$oldLocal = $env:LOCALAPPDATA
function Assert-Test([bool] $Condition, [string] $Message) {
    if (-not $Condition) { throw "FAIL: $Message" }
    Write-Host "PASS: $Message"
}
function Assert-Rejected([scriptblock] $Action, [string] $Message) {
    $failed = $false
    try { & $Action | Out-Null } catch { $failed = $true }
    Assert-Test $failed $Message
}
function Set-FixtureFunction([string] $Path, [string] $Name, [string] $Body) {
    $source = [IO.File]::ReadAllText($Path)
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
    $node = $ast.Find({ param($item) $item -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $item.Name -ceq $Name }, $true)
    if ($null -eq $node) { throw "Missing fixture boundary $Name" }
    $source = $source.Substring(0, $node.Extent.StartOffset) + $Body + $source.Substring($node.Extent.EndOffset)
    [IO.File]::WriteAllText($Path, $source, (New-Object Text.UTF8Encoding($false)))
}
function Write-FixtureManifest([string] $App, [string] $Assets, [string] $Version, [string] $Commit) {
    [IO.File]::WriteAllText((Join-Path $App 'src\newpat\__init__.py'), ('__version__ = "' + $Version + '"'))
    $distribution = Join-Path $App '.distribution'
    if (Test-Path -LiteralPath $distribution) { Remove-Item -LiteralPath $distribution -Recurse -Force }
    $sourceHashes = [ordered]@{}
    foreach ($file in Get-ChildItem -LiteralPath $App -Recurse -Force -File) {
        $sourceHashes[$file.FullName.Substring($App.Length + 1).Replace('\', '/')] = (Get-FileHash -LiteralPath $file.FullName).Hash.ToLowerInvariant()
    }
    $assetsRecord = [ordered]@{}
    foreach ($key in @('rootfs', 'scientific_image')) {
        $path = Join-Path $Assets ($key + '.tar.gz')
        [IO.File]::WriteAllText($path, "fixture bytes for $key")
        $assetsRecord[$key] = [ordered]@{ file = ($key + '.tar.gz'); size = (Get-Item -LiteralPath $path).Length
            sha256 = (Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant()
            url = ('https://github.com/GregorioDalia/NewPat-Desktop/releases/download/v' + $Version + '/' + $key + '.tar.gz') }
    }
    Write-NewPatJsonAtomic (Join-Path $distribution 'installer-manifest.json') ([ordered]@{
        schema_version = 1; version = $Version; release_tag = ('v' + $Version); source_commit = $Commit
        runtime_image = ('sha256:' + ('d' * 64)); installation_profile = (Get-NewPatInstallationProfile)
        assets = $assetsRecord; source_sha256 = $sourceHashes
    })
    $files = @()
    foreach ($file in Get-ChildItem -LiteralPath $App -Recurse -Force -File) {
        $files += [ordered]@{ path = $file.FullName.Substring($App.Length + 1).Replace('\', '/'); sha256 = (Get-FileHash -LiteralPath $file.FullName).Hash.ToLowerInvariant() }
    }
    Write-NewPatJsonAtomic (Join-Path $distribution 'application-files.json') ([ordered]@{ schema_version = 1; installation_channel = 'desktop'; source_commit = $Commit; files = $files })
}
try {
    $env:LOCALAPPDATA = $temporary
    $root = Join-Path $temporary "Cartella estratta & locale\NewPat"
    [IO.Directory]::CreateDirectory($root) | Out-Null
    [IO.File]::WriteAllText((Join-Path $root 'foreign.txt'), 'keep')
    Assert-Rejected { Assert-NewPatZipRoot $root -Create } 'nonempty unowned directory rejected'
    Assert-Test ([IO.File]::ReadAllText((Join-Path $root 'foreign.txt')) -ceq 'keep') 'foreign file retained'
    Remove-Item -LiteralPath (Join-Path $root 'foreign.txt')
    Assert-NewPatZipRoot $root -Create
    Assert-NewPatZipRoot $root
    $old = [pscustomobject]@{ schema_version = 1; version = '0.8.99'; source_commit = ('a' * 40); app_dir = (Get-NewPatZipProject $root '0.8.99' ('a' * 40)) }
    $next = [pscustomobject]@{ schema_version = 1; version = '0.9.0'; source_commit = ('b' * 40); app_dir = (Get-NewPatZipProject $root '0.9.0' ('b' * 40)) }
    Write-NewPatJsonAtomic (Join-Path $old.app_dir '.runtime\zip-install.json') ([ordered]@{ schema_version = 1; installation_method = 'zip'; root = $root })
    Assert-Test ((Get-NewPatZipRoot $old.app_dir) -ceq $root) 'installed ZIP resolves its local root'
    $foreignRoot = Join-Path $temporary 'foreign-owned-root'
    Assert-NewPatZipRoot $foreignRoot -Create
    Write-NewPatJsonAtomic (Join-Path $old.app_dir '.runtime\zip-install.json') ([ordered]@{ schema_version = 1; installation_method = 'zip'; root = $foreignRoot })
    Assert-Rejected { Get-NewPatZipRoot $old.app_dir } 'ZIP marker cannot select another owned root'
    Write-NewPatJsonAtomic (Join-Path $old.app_dir '.runtime\zip-install.json') ([ordered]@{ schema_version = 1; installation_method = 'zip'; root = $root })
    Write-NewPatJsonAtomic (Join-Path $root 'current.json') $old
    Assert-Test ((Get-NewPatZipInstallRoot (Join-Path $temporary 'new extraction') '') -ceq (Join-Path $temporary 'new extraction\NewPat')) 'fresh extraction chooses adjacent NewPat directory'
    Assert-Test ((Get-NewPatZipInstallRoot (Join-Path $temporary 'download') $root) -ceq $root) 'explicit update retains installed root'
    Assert-Rejected { Get-NewPatZipInstallRoot (Join-Path $temporary 'download') (Join-Path $temporary 'unowned') } 'explicit update rejects unowned destination'
    Write-NewPatJsonAtomic (Join-Path $root 'pending.json') $next
    $stateFile = Join-Path $next.app_dir '.runtime\installer\state.json'
    foreach ($phase in @('starting', 'awaiting_reboot', 'failed')) {
        Write-NewPatJsonAtomic $stateFile ([ordered]@{ phase = $phase; version = $next.version; source_commit = $next.source_commit; installation_channel = 'desktop' })
        Assert-Rejected { Complete-NewPatZipActivation $root $next } "no activation when $phase"
        Assert-Test ((Read-NewPatZipPointer $root).app_dir -ceq $old.app_dir) "previous version preserved when $phase"
        Assert-Test ((Read-NewPatZipPointer $root 'pending.json').app_dir -ceq $next.app_dir) "resume pointer retained when $phase"
    }
    Write-NewPatJsonAtomic $stateFile ([ordered]@{ phase = 'ready'; version = $next.version; source_commit = ('c' * 40); installation_channel = 'desktop' })
    Assert-Rejected { Complete-NewPatZipActivation $root $next } 'ready state from another source rejected'
    Write-NewPatJsonAtomic $stateFile ([ordered]@{ phase = 'ready'; version = $next.version; source_commit = $next.source_commit; installation_channel = 'desktop' })
    Complete-NewPatZipActivation $root $next
    Assert-Test ((Read-NewPatZipPointer $root).app_dir -ceq $next.app_dir) 'ready version activated atomically'
    Assert-Test (-not (Test-Path -LiteralPath (Join-Path $root 'pending.json'))) 'pending pointer removed after activation'
    $bad = [pscustomobject]@{ schema_version = 1; version = $next.version; source_commit = $next.source_commit; app_dir = (Join-Path $temporary 'foreign-app') }
    Write-NewPatJsonAtomic (Join-Path $root 'current.json') $bad
    Assert-Rejected { Read-NewPatZipPointer $root } 'pointer outside managed versions rejected'
    Assert-Rejected { Get-NewPatZipProject $root '../outside' ('a' * 40) } 'version traversal rejected'
    $link = Join-Path $temporary 'linked-root'
    New-Item -ItemType Junction -Path $link -Target $root | Out-Null
    Assert-Rejected { Assert-NewPatZipRoot $link } 'junction root rejected'
    [IO.Directory]::Delete($link)

    # Real installer processes and real activity lease. Only OS prerequisites,
    # WSL/bootstrap operations and Python runtime selection are fixture boundaries.
    Remove-Item -LiteralPath $root -Recurse -Force
    $bundle = Join-Path $temporary 'extracted & space'
    $root = Join-Path $bundle 'NewPat'
    $app = Join-Path $bundle 'app'
    $assets = Join-Path $bundle 'assets'
    [IO.Directory]::CreateDirectory($assets) | Out-Null
    $sourceRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $relativeFiles = @('installer/windows/install-zip.ps1', 'installer/windows/zip-common.ps1',
        'installer/windows/bootstrap-common.ps1', 'installer/windows/activity-lock.ps1',
        'installer/windows/repair-installation.ps1', 'installer/windows/install-profile.ps1',
        'installer/windows/install-layout.ps1', 'installer/windows/install-profile.json',
        'src/newpat/windows_install_activity.py', 'scripts/windows/common.ps1', 'src/newpat/__init__.py',
        'assets/branding/newpat-icon.ico')
    foreach ($relative in $relativeFiles) {
        $target = Join-Path $app $relative
        [IO.Directory]::CreateDirectory((Split-Path -Parent $target)) | Out-Null
        Copy-Item -LiteralPath (Join-Path $sourceRoot $relative) -Destination $target
    }
    # This boundary runs after the extracted bundle has passed its source checks.
    Set-FixtureFunction (Join-Path $app 'installer/windows/bootstrap-common.ps1') 'Assert-NewPatWindowsUser' @'
function Assert-NewPatWindowsUser {
    $app = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $icon = Join-Path $app 'assets\branding\newpat-icon.ico'
    if ($env:NEWPAT_ZIP_FIXTURE_STAGING -ceq 'copy') {
        $script:lockedIcon = [IO.File]::Open($icon, 'Open', 'Read', 'None')
    } elseif ($env:NEWPAT_ZIP_FIXTURE_STAGING -ceq 'validation') {
        [IO.File]::AppendAllText($icon, 'changed after preflight')
    }
}
'@
    Set-FixtureFunction (Join-Path $app 'installer/windows/activity-lock.ps1') 'Get-NewPatActivityRuntime' @'
function Get-NewPatActivityRuntime([string] $Directory = $PSScriptRoot) {
    return [pscustomobject]@{
        Python = (Get-Command python.exe -CommandType Application).Source
        Helper = (Join-Path (Split-Path -Parent (Split-Path -Parent $Directory)) 'src\newpat\windows_install_activity.py')
        Temporary = $null
    }
}
'@
    @'
param([switch] $ManualResume, [switch] $Resume)
. (Join-Path $PSScriptRoot 'zip-common.ps1')
if (-not $ManualResume) { throw 'ZIP must not register or remove the EXE RunOnce key.' }
$project = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$manifest = Read-NewPatInstallerManifest (Join-Path $project '.distribution\installer-manifest.json')
$lease = Enter-NewPatInstallationActivity
try {
    if (-not $lease.Borrowed) { throw 'Bootstrap must inherit the live installer lease.' }
    Write-NewPatJsonAtomic (Join-Path $project '.runtime\installer\state.json') ([ordered]@{
        phase = $env:NEWPAT_ZIP_FIXTURE_PHASE; version = $manifest.version; source_commit = $manifest.source_commit; installation_channel = 'desktop'
    })
} finally { Exit-NewPatInstallationActivity $lease }
if ($env:NEWPAT_ZIP_FIXTURE_PHASE -ceq 'ready') { exit 0 }
if ($env:NEWPAT_ZIP_FIXTURE_PHASE -ceq 'awaiting_reboot') { exit 3010 }
exit 1
'@ | Set-Content -LiteralPath (Join-Path $app 'installer/windows/bootstrap.ps1') -Encoding UTF8
    $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    Write-FixtureManifest $app $assets '0.9.100' ('a' * 40)
    $env:NEWPAT_ZIP_FIXTURE_PHASE = 'awaiting_reboot'
    & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $app 'installer/windows/install-zip.ps1') -BundleDirectory $bundle
    Assert-Test ($LASTEXITCODE -eq 3010) 'first ZIP installation returns reboot code'
    Assert-Test (-not (Test-Path -LiteralPath (Join-Path $root 'current.json'))) 'reboot does not activate incomplete installation'
    Assert-Test (@(Get-ChildItem -LiteralPath (Join-Path $root 'cache') -Filter '*.tar.gz').Count -eq 2) 'both scientific archives cached before reboot'
    $pending = Read-NewPatZipPointer $root 'pending.json'
    $env:NEWPAT_ZIP_FIXTURE_PHASE = 'ready'
    [IO.Directory]::Move($app, ($app + '-removed'))
    [IO.Directory]::Move($assets, ($assets + '-removed'))
    & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $pending.app_dir 'installer/windows/install-zip.ps1') -Resume
    Assert-Test ($LASTEXITCODE -eq 0) 'installed resume completes without extracted bundle'
    [IO.Directory]::Move(($app + '-removed'), $app)
    [IO.Directory]::Move(($assets + '-removed'), $assets)
    Assert-Test ((Read-NewPatZipPointer $root).version -ceq '0.9.100') 'first ready installation activated'
    Assert-Test ((Get-NewPatZipRoot (Read-NewPatZipPointer $root).app_dir) -ceq $root) 'local root persisted in installed marker'
    foreach ($launcher in @('2_LAUNCH.cmd', '1_RESUME_SETUP.cmd', 'NewPat.lnk')) {
        Assert-Test (Test-Path -LiteralPath (Join-Path $root $launcher)) ("local launcher created: $launcher")
    }
    $appShortcut = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $root 'NewPat.lnk'))
    Assert-Test ($appShortcut.TargetPath -ieq $powershell) 'normal shortcut uses the system PowerShell interpreter'
    Assert-Test ($appShortcut.Arguments.Contains('-WindowStyle Hidden') -and $appShortcut.Arguments.EndsWith('-Mode auto')) 'normal shortcut hides the bridge and selects automatic setup/launch'
    $history = Join-Path $root 'runs\previous-analysis'
    Write-NewPatJsonAtomic (Join-Path $history 'run.json') ([ordered]@{
        schema_version = 1; run_name = 'previous-analysis'; run_id = 'a' * 32; workflow = 'analysis'; status = 'interrupted'
    })
    [IO.Directory]::CreateDirectory((Join-Path $history 'output')) | Out-Null
    $previousOutput = Join-Path $history 'output\partial.tsv'
    [IO.File]::WriteAllText($previousOutput, "chr`tpos`r`nchr1`t100`r`n")
    $historyHash = (Get-FileHash -LiteralPath (Join-Path $history 'run.json')).Hash
    $outputHash = (Get-FileHash -LiteralPath $previousOutput).Hash
    [IO.Directory]::CreateDirectory((Join-Path $root 'data')) | Out-Null
    [IO.File]::WriteAllText((Join-Path $root 'data\preserve.txt'), 'research data')
    $bundle = Join-Path $temporary 'next separate extraction'
    [IO.Directory]::CreateDirectory($bundle) | Out-Null
    Copy-Item -LiteralPath $app -Destination (Join-Path $bundle 'app') -Recurse
    Copy-Item -LiteralPath $assets -Destination (Join-Path $bundle 'assets') -Recurse
    $app = Join-Path $bundle 'app'
    $assets = Join-Path $bundle 'assets'
    Write-FixtureManifest $app $assets '1.0.0' ('b' * 40)
    $versions = Join-Path $root 'versions'
    $otherStaging = Join-Path $versions ('.staging-' + ('c' * 32))
    [IO.Directory]::CreateDirectory($otherStaging) | Out-Null
    [IO.File]::WriteAllText((Join-Path $otherStaging 'keep.txt'), 'another attempt')
    $sourceIcon = Join-Path $app 'assets\branding\newpat-icon.ico'
    $originalIcon = [IO.File]::ReadAllBytes($sourceIcon)
    foreach ($failure in @('copy', 'validation')) {
        $env:NEWPAT_ZIP_FIXTURE_STAGING = $failure
        $messages = & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $app 'installer/windows/install-zip.ps1') -BundleDirectory $bundle -InstallRoot $root
        Assert-Test ($LASTEXITCODE -eq 1 -and ($messages -join ' ') -match 'ERRORE:') "ZIP reports the $failure failure"
        if ($failure -ceq 'validation') {
            Assert-Test (($messages -join ' ') -match 'File ZIP mancante o modificato: assets/branding/newpat-icon\.ico') 'staged validation identifies the changed file'
        }
        $remaining = @(Get-ChildItem -LiteralPath $versions -Directory -Force -Filter '.staging-*')
        Assert-Test ($remaining.Count -eq 1 -and $remaining[0].FullName -ceq $otherStaging) "failed $failure removes only its own staging directory"
        Assert-Test ([IO.File]::ReadAllText((Join-Path $otherStaging 'keep.txt')) -ceq 'another attempt') 'other staging contents preserved'
        Assert-Test ((Read-NewPatZipPointer $root).version -ceq '0.9.100') "old ZIP remains active after $failure"
        Assert-Test (-not (Test-Path -LiteralPath (Get-NewPatZipProject $root '1.0.0' ('b' * 40)))) 'no partial version is installed'
        Assert-Test (-not (Test-Path -LiteralPath (Join-Path $root 'pending.json'))) 'no partial version is scheduled for resume'
        [IO.File]::WriteAllBytes($sourceIcon, $originalIcon)
    }
    Remove-Item Env:NEWPAT_ZIP_FIXTURE_STAGING
    $env:NEWPAT_ZIP_FIXTURE_PHASE = 'failed'
    & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $app 'installer/windows/install-zip.ps1') -BundleDirectory $bundle -InstallRoot $root
    Assert-Test ($LASTEXITCODE -eq 1) 'failed upgrade reported as failure'
    Assert-Test ((Read-NewPatZipPointer $root).version -ceq '0.9.100') 'failed upgrade retains previous active version'
    Assert-Test ((Get-Content -LiteralPath (Join-Path $root '2_LAUNCH.cmd') -Raw).Contains('0.9.100-' + ('a' * 40))) 'failed upgrade launcher retains previous worker'
    Assert-Test (-not (Test-Path -LiteralPath (Join-Path $bundle 'NewPat'))) 'update extraction does not create another installation'
    $pending = Read-NewPatZipPointer $root 'pending.json'
    Assert-Test ($pending.version -ceq '1.0.0' -and $pending.source_commit -ceq ('b' * 40)) 'failed update can resume the exact accepted package'
    Assert-Test ((Get-FileHash -LiteralPath (Join-Path $history 'run.json')).Hash -ceq $historyHash -and
        (Get-FileHash -LiteralPath $previousOutput).Hash -ceq $outputHash) 'failed upgrade preserves the existing experiment'
    $env:NEWPAT_ZIP_FIXTURE_PHASE = 'ready'
    & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $pending.app_dir 'installer/windows/install-zip.ps1') -Resume
    Assert-Test ($LASTEXITCODE -eq 0 -and (Read-NewPatZipPointer $root).version -ceq '1.0.0') 'successful upgrade activates the new app directory'
    Assert-Test (-not (Test-Path -LiteralPath (Join-Path $root 'pending.json'))) 'successful resume clears the pending version'
    Assert-Test ((Get-Content -LiteralPath (Join-Path $root '2_LAUNCH.cmd') -Raw).Contains('1.0.0-' + ('b' * 40))) 'successful upgrade refreshes local launcher'
    $appShortcut = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $root 'NewPat.lnk'))
    Assert-Test ($appShortcut.Arguments.Contains('1.0.0-' + ('b' * 40))) 'app shortcut follows the activated version'
    $activated = (Read-NewPatZipPointer $root).app_dir
    $icon = Join-Path $activated 'assets\branding\newpat-icon.ico'
    $shortcutIcon = ($appShortcut.IconLocation -replace ',\s*0$', '').Trim('"')
    Assert-Test ($shortcutIcon -ieq $icon -and (Test-Path -LiteralPath $icon -PathType Leaf)) 'shortcut uses the icon in the activated installation'
    $layout = Read-NewPatInstallLayout $activated
    Assert-Test ($layout.runs_dir -ieq (Join-Path $root 'runs') -and $layout.data_dir -ieq (Join-Path $root 'data')) 'candidate still opens the historical results and inputs directories'
    # Present a valid older bundle again after activation. It must leave the active version untouched.
    Write-FixtureManifest $app $assets '0.9.100' ('a' * 40)
    $messages = & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $app 'installer/windows/install-zip.ps1') -BundleDirectory $bundle -InstallRoot $root
    Assert-Test ($LASTEXITCODE -eq 1 -and ($messages -join ' ') -match 'versione precedente non consentita') 'ZIP downgrade to 0.9.100 is refused'
    Assert-Test ((Read-NewPatZipPointer $root).app_dir -ceq $activated -and
        -not (Test-Path -LiteralPath (Join-Path $root 'pending.json'))) 'rejected downgrade leaves 1.0.0 active with no pending update'
    # Exercise the first post-1.0 patch and a jump to a double-digit patch.
    $update = Join-Path $app 'installer/windows/install-zip.ps1'
    foreach ($patch in @('1.0.1', '1.0.10')) {
        $source = if ($patch -ceq '1.0.1') { 'c' * 40 } else { 'e' * 40 }
        Write-FixtureManifest $app $assets $patch $source
        if ($patch -ceq '1.0.1') {
            $env:NEWPAT_ZIP_FIXTURE_PHASE = 'awaiting_reboot'
            & $powershell -NoProfile -ExecutionPolicy Bypass -File $update -BundleDirectory $bundle -InstallRoot $root
            Assert-Test ($LASTEXITCODE -eq 3010 -and (Read-NewPatZipPointer $root).app_dir -ceq $activated) '1.0.0 stays active while 1.0.1 needs a reboot'
            $pending = Read-NewPatZipPointer $root 'pending.json'
            Assert-Test ($pending.version -ceq $patch -and $pending.source_commit -ceq $source) 'resume is bound to the 1.0.1 payload'
            $env:NEWPAT_ZIP_FIXTURE_PHASE = 'ready'
            & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $pending.app_dir 'installer/windows/install-zip.ps1') -Resume
        } else {
            & $powershell -NoProfile -ExecutionPolicy Bypass -File $update -BundleDirectory $bundle -InstallRoot $root
        }
        Assert-Test ($LASTEXITCODE -eq 0) "$patch finishes successfully"
        $active = Read-NewPatZipPointer $root
        Assert-Test ($active.version -ceq $patch -and $active.source_commit -ceq $source -and
            $active.app_dir -ieq (Get-NewPatZipProject $root $patch $source)) "$patch activates the expected version and source"
        Assert-Test (-not (Test-Path -LiteralPath (Join-Path $root 'pending.json'))) "$patch clears pending.json"
        $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $root 'NewPat.lnk'))
        Assert-Test ($shortcut.Arguments.Contains($patch + '-' + $source)) "$patch updates the shortcut"
        Assert-Test ((Get-FileHash -LiteralPath (Join-Path $history 'run.json')).Hash -ceq $historyHash -and
            (Get-FileHash -LiteralPath $previousOutput).Hash -ceq $outputHash) "$patch preserves the interrupted experiment and output"
    }
    Write-FixtureManifest $app $assets '1.0.1' ('c' * 40)
    $messages = & $powershell -NoProfile -ExecutionPolicy Bypass -File $update -BundleDirectory $bundle -InstallRoot $root
    Assert-Test ($LASTEXITCODE -eq 1 -and ($messages -join ' ') -match 'versione precedente non consentita') '1.0.10 refuses a downgrade to 1.0.1'
    Assert-Test ((Read-NewPatZipPointer $root).app_dir -ceq $active.app_dir -and
        -not (Test-Path -LiteralPath (Join-Path $root 'pending.json'))) 'rejected downgrade preserves 1.0.10 and its activation state'
    Assert-Test ((Get-FileHash -LiteralPath (Join-Path $history 'run.json')).Hash -ceq $historyHash) 'upgrade retains the interrupted experiment record byte for byte'
    Assert-Test ((Get-FileHash -LiteralPath $previousOutput).Hash -ceq $outputHash) 'upgrade retains the existing scientific output byte for byte'
    Assert-Test ([IO.File]::ReadAllText((Join-Path $root 'data\preserve.txt')) -ceq 'research data') 'update retains research data'
} finally {
    $env:LOCALAPPDATA = $oldLocal
    Remove-Item Env:NEWPAT_ZIP_FIXTURE_PHASE -ErrorAction SilentlyContinue
    Remove-Item Env:NEWPAT_ZIP_FIXTURE_STAGING -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Recurse -Force }
}
