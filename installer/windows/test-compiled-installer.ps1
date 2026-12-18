param(
    [Parameter(Mandatory = $true)][string] $CompilerPath,
    [Parameter(Mandatory = $true)][string] $StageDirectory,
    [Parameter(Mandatory = $true)][string] $AssetDirectory,
    [Parameter(Mandatory = $true)][string] $WorkDirectory,
    [string] $ReportDirectory = 'build/windows-installer-fixture'
)

# CI-only executable fixture. The production setup has no test/OS/runtime bypass.
# Server 2022 cannot run the supported Windows 10/11 installer. Only the fixture's
# OS/elevation gates and runtime bootstrap are replaced; installation, validation,
# repair, backups, locking, shortcuts and silent removal use the production code.
# The fixture substitutes the runner's Python for the compile-only interpreter;
# the production downloader processes three distinct payloads with ONE setup EXE.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'The compiled installer fixture may run only on an isolated Windows Actions runner.'
}
$registry = 'HKCU:\Software\NewPat\desktop'
if (Test-Path -LiteralPath $registry) { throw 'The fixture refuses an existing NewPat Desktop registration.' }
$reportRoot = [IO.Path]::GetFullPath($ReportDirectory)
[IO.Directory]::CreateDirectory($reportRoot) | Out-Null
$work = [IO.Path]::GetFullPath($WorkDirectory)
if (Test-Path -LiteralPath $work) { throw 'The fixture work directory must not exist.' }
[IO.Directory]::CreateDirectory($work) | Out-Null
$app = Join-Path $StageDirectory 'app'
$installed = Join-Path $work 'installed application'
$definition = Join-Path $PSScriptRoot 'NewPat.iss'
$original = [IO.File]::ReadAllText($definition)
$fixture = Join-Path $work 'fixture.iss'
$checks = [ordered]@{}
$report = [ordered]@{
    schema_version = 3; scenario = 'compiled-installer-fixture-on-server-2022'
    source_commit = (& git -C (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) rev-parse HEAD).Trim()
    production_setup_executed = $false; wsl_execution = $false
    smart_app_control = 'not-performed'; status = 'failed'
    source_definition_sha256 = (Get-FileHash -LiteralPath $definition -Algorithm SHA256).Hash.ToLowerInvariant()
    substitutions = @('Windows workstation/elevation setup gate', 'uninstaller elevation gate', 'synthetic runtime bootstrap and payload', 'host Python interpreter for fixture')
    checks = $checks
}
if ($LASTEXITCODE -ne 0 -or $report.source_commit -cnotmatch '^[a-f0-9]{40}$') { throw 'Fixture source commit unavailable.' }
$setupPattern = '(?s)function InitializeSetup\(\): Boolean;.*?(?=function NewPatPathHasReparsePoint)'
if ([regex]::Matches($original, $setupPattern).Count -ne 1) { throw 'The setup gate fixture anchor changed.' }
$fixtureSource = [regex]::Replace($original, $setupPattern,
    "function InitializeSetup(): Boolean;`nbegin`n  Result := True;`nend;`n`n")
$uninstallPattern = '(?s)(function InitializeUninstall\(\): Boolean;.*?begin\s*)Result := not IsAdmin;'
if ([regex]::Matches($fixtureSource, $uninstallPattern).Count -ne 1) { throw 'The uninstall gate fixture anchor changed.' }
$fixtureSource = [regex]::Replace($fixtureSource, $uninstallPattern, '${1}Result := True;')
$hostPython = (Get-Command python -CommandType Application).Source.Replace("'", "''")
$fixtureSource = $fixtureSource.Replace("ExpandConstant('{tmp}\newpat-bootstrap-python\python.exe')", ("'" + $hostPython + "'"))
[IO.File]::WriteAllText($fixture, $fixtureSource, (New-Object Text.UTF8Encoding($false)))
$report.fixture_definition_sha256 = (Get-FileHash -LiteralPath $fixture -Algorithm SHA256).Hash.ToLowerInvariant()
$bootstrap = @'
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:NEWPAT_SETUP_ACTIVITY_TOKEN -notmatch '^\d+:[a-f0-9]{32}$') { throw 'No live installer lease token.' }
$layout = Get-Content -LiteralPath (Join-Path $PSScriptRoot '..\..\.runtime\install-layout.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$lockPath = Join-Path $env:LOCALAPPDATA 'NewPat-Desktop\activity.lock'
$blocked = $false
try {
    $probe = [IO.File]::Open($lockPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    $probe.Dispose()
} catch [IO.IOException] { $blocked = $true }
if (-not $blocked) { throw 'Inno did not retain its exclusive installation lease during bootstrap.' }
[IO.File]::WriteAllText((Join-Path $layout.app_dir '.runtime\fixture-bootstrap.txt'), 'lease-held-runtime-not-executed')
if ($env:NEWPAT_FIXTURE_BOOTSTRAP_REBOOT -eq '1') { exit 3010 }
exit 0
'@
[IO.File]::WriteAllText((Join-Path $app 'installer\windows\bootstrap.ps1'), $bootstrap,
    (New-Object Text.UTF8Encoding($false)))
$profilePath = Join-Path $StageDirectory 'bootstrap\bootstrap-profile.iss'
$profile = [IO.File]::ReadAllText($profilePath)
# A unique uninstall identity prevents the fixture from masquerading as a release.
$fixtureId = [Guid]::NewGuid().ToString().ToUpperInvariant()
$profile = [regex]::Replace($profile, '(?m)^#define NewPatAppId .*$', '#define NewPatAppId "{{' + $fixtureId + '}"')
$sentinels = @{}
$createdRegistry = $false
$zipBuilder = Join-Path $work 'build-fixture-payload.py'
$zipScript = @'
import pathlib
import sys
import zipfile
stage, assets, output = map(pathlib.Path, sys.argv[1:])
with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_STORED) as archive:
    for root, prefix in ((stage / 'app', 'app'), (assets, 'assets')):
        for path in sorted(root.rglob('*')):
            if path.is_file():
                archive.write(path, prefix + '/' + path.relative_to(root).as_posix())
'@
[IO.File]::WriteAllText($zipBuilder, $zipScript, (New-Object Text.UTF8Encoding($false)))

function Invoke-FixtureProcess([string] $Path, [string[]] $Arguments, [string] $Label, [int] $ExpectedCode = 0) {
    $process = Start-Process -FilePath $Path -ArgumentList $Arguments -PassThru
    try {
        $null = $process.Handle
        if (-not $process.WaitForExit(120000)) {
            Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
            throw "$Label timed out."
        }
        if ($null -eq $process.ExitCode -or $process.ExitCode -ne $ExpectedCode) {
            throw "$Label failed with exit code $($process.ExitCode)."
        }
    } finally {
        $process.Dispose()
    }
}

function Write-FixtureInventory {
    $entries = @(
        Get-ChildItem -LiteralPath $app -Recurse -File -Force |
            Where-Object { $_.FullName -ne (Join-Path $app '.distribution\application-files.json') } |
            Sort-Object FullName | ForEach-Object {
                [ordered]@{ path = $_.FullName.Substring($app.Length + 1).Replace('\', '/')
                    sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
            }
    )
    $inventory = [ordered]@{ schema_version = 1; installation_channel = 'desktop'; source_commit = ('0' * 40); files = $entries }
    [IO.File]::WriteAllText((Join-Path $app '.distribution\application-files.json'),
        ($inventory | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))
}

function Write-FixtureManifest([string] $Version) {
    $assetRecords = [ordered]@{}
    foreach ($kind in @('rootfs', 'scientific_image')) {
        $name = if ($kind -eq 'rootfs') { 'rootfs-compile-only.tar.gz' } else { 'scientific-compile-only.tar.gz' }
        $path = Join-Path $AssetDirectory $name
        $assetRecords[$kind] = [ordered]@{ file = $name; size = (Get-Item -LiteralPath $path).Length
            sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() }
    }
    $manifest = [ordered]@{ schema_version = 1; version = $Version; source_commit = ('0' * 40)
        installation_profile = (Get-Content -LiteralPath (Join-Path $app 'installer\windows\install-profile.json') -Raw | ConvertFrom-Json)
        assets = $assetRecords }
    [IO.File]::WriteAllText((Join-Path $app '.distribution\installer-manifest.json'),
        ($manifest | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))
}

function Assert-FixtureSentinels {
    foreach ($path in $sentinels.Keys) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -cne $sentinels[$path]) {
            throw "Fixture data was removed or changed: $path"
        }
    }
}

try {
    New-Item -Path $registry -Force | Out-Null
    $createdRegistry = $true
    foreach ($role in @('app_dir', 'runtime_dir', 'cache_dir', 'data_dir', 'runs_dir')) {
        $path = if ($role -eq 'app_dir') { $installed } else { Join-Path $work $role }
        New-ItemProperty -LiteralPath $registry -Name $role -Value $path -PropertyType String -Force | Out-Null
        if ($role -in @('data_dir', 'runs_dir')) {
            [IO.Directory]::CreateDirectory($path) | Out-Null
            $sentinel = Join-Path $path 'research-fixture.txt'
            [IO.File]::WriteAllText($sentinel, 'synthetic user data must survive')
            $sentinels[$sentinel] = (Get-FileHash -LiteralPath $sentinel -Algorithm SHA256).Hash
        }
    }
    $output = Join-Path $work 'compiled-frozen-bootstrap'
    [IO.Directory]::CreateDirectory($output) | Out-Null
    [IO.File]::WriteAllText($profilePath, $profile, (New-Object Text.UTF8Encoding($false)))
    & $CompilerPath '/Qp' "/DStageDir=$StageDirectory" "/DRuntimeAssetsDir=$AssetDirectory" "/DOutputDir=$output" $fixture
    if ($LASTEXITCODE -ne 0) { throw 'Frozen fixture compilation failed.' }
    $setup = Join-Path $output 'NewPat-Setup.exe'
    $frozenHash = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
    $versions = @('0.9.99', '0.9.100', '1.0.0', '1.0.1', '1.0.10')
    foreach ($version in $versions) {
        # Bind the backup sentinel to this execution as well as the payload version.
        [IO.File]::WriteAllText((Join-Path $app 'fixture-version.txt'), "$fixtureId/$version")
        Write-FixtureManifest $version
        Write-FixtureInventory
        $payload = Join-Path $work ('payload-' + $version + '.zip')
        & python $zipBuilder $StageDirectory $AssetDirectory $payload
        if ($LASTEXITCODE -ne 0) { throw 'Fixture payload creation failed.' }
        $payloadHash = (Get-FileHash -LiteralPath $payload -Algorithm SHA256).Hash.ToLowerInvariant()
        $payloadSize = (Get-Item -LiteralPath $payload).Length
        $log = Join-Path $reportRoot ('install-' + $version + '.log')
        $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/SP-', '/NORESTART', "/DIR=`"$installed`"", "/LOG=`"$log`"",
            "/NEWPATPACKAGE=`"$payload`"", "/NEWPATVERSION=$version", ('/NEWPATSOURCE=' + ('0' * 40)),
            "/NEWPATSHA256=$payloadHash", "/NEWPATSIZE=$payloadSize")
        if ($version -ne $versions[0]) { $arguments += '/NEWPATUPDATE=1' }
        if ($version -eq '1.0.1') {
            $env:NEWPAT_FIXTURE_BOOTSTRAP_REBOOT = '1'
            try {
                Invoke-FixtureProcess $setup $arguments "Installation $version" 3010
                $checks.reboot_exit_code = $true
            } finally {
                Remove-Item Env:NEWPAT_FIXTURE_BOOTSTRAP_REBOOT -ErrorAction SilentlyContinue
            }
        } else {
            Invoke-FixtureProcess $setup $arguments "Installation $version"
        }
        $marker = Get-Content -LiteralPath (Join-Path $installed '.runtime\bootstrap-install.json') -Raw | ConvertFrom-Json
        if ($marker.installation_method -cne 'bootstrap' -or $marker.setup_sha256 -cne $frozenHash -or
            (Get-FileHash -LiteralPath (Join-Path $installed '.runtime\setup\NewPat-Setup.exe') -Algorithm SHA256).Hash.ToLowerInvariant() -cne $frozenHash -or
            (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant() -cne $frozenHash) {
            throw 'The same frozen installer must be retained for every payload version.'
        }
        $checks.frozen_setup_reused = $true
        $checks.bootstrap_marker = $true
        $uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{' + $fixtureId + '}_is1'
        if ((Get-ItemProperty -LiteralPath $uninstallKey -Name DisplayVersion).DisplayVersion -cne $version) {
            throw 'Windows must display the application payload version, not the bootstrap version.'
        }
        $checks.display_version_matches_payload = $true
        $manifest = Get-Content -LiteralPath (Join-Path $app '.distribution\installer-manifest.json') -Raw | ConvertFrom-Json
        foreach ($asset in @($manifest.assets.rootfs, $manifest.assets.scientific_image)) {
            $retained = Join-Path (Join-Path $work 'cache_dir') ($asset.sha256 + '-' + $asset.file)
            if ((Get-FileHash -LiteralPath $retained -Algorithm SHA256).Hash.ToLowerInvariant() -cne $asset.sha256) {
                throw 'Both runtime archives must remain in cache before a reboot.'
            }
        }
        $checks.resume_archives_cached = $true
        if ([IO.File]::ReadAllText((Join-Path $installed 'fixture-version.txt')) -cne "$fixtureId/$version" -or
            [IO.File]::ReadAllText((Join-Path $installed '.runtime\fixture-bootstrap.txt')) -cne 'lease-held-runtime-not-executed') {
            throw 'Installed payload or bootstrap lease differs from the fixture.'
        }
        $inventory = Get-Content -LiteralPath (Join-Path $app '.distribution\application-files.json') -Raw | ConvertFrom-Json
        foreach ($entry in $inventory.files) {
            $target = Join-Path $installed $entry.path.Replace('/', '\')
            if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant() -cne $entry.sha256) {
                throw "Installed fixture differs from compiler input: $($entry.path)"
            }
        }
        Assert-FixtureSentinels
        $checks[('installed_' + $version)] = $true
    }
    $history = Join-Path $env:LOCALAPPDATA 'NewPat-Desktop\installations\backups'
    $oldVersions = @(Get-ChildItem -LiteralPath $history -Filter 'fixture-version.txt' -Recurse -File |
        ForEach-Object { [IO.File]::ReadAllText($_.FullName) })
    foreach ($previous in $versions[0..($versions.Count - 2)]) {
        if ($oldVersions -cnotcontains "$fixtureId/$previous") { throw "Missing repair backup for $previous." }
        $checks[('backup_' + $previous.Replace('.', '_'))] = $true
    }
    $checks.upgrade_backup = $true
    $unknown = Join-Path $installed 'user-note.txt'
    [IO.File]::WriteAllText($unknown, 'unmanaged data')
    $sentinels[$unknown] = (Get-FileHash -LiteralPath $unknown -Algorithm SHA256).Hash
    $uninstaller = Join-Path $installed 'unins000.exe'
    $report.uninstaller_sha256 = (Get-FileHash -LiteralPath $uninstaller -Algorithm SHA256).Hash.ToLowerInvariant()
    Invoke-FixtureProcess $uninstaller @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
        "/LOG=`"$(Join-Path $reportRoot 'uninstall.log')`"") 'Silent fixture removal'
    if (Test-Path -LiteralPath (Join-Path $installed 'fixture-version.txt')) { throw 'Managed payload survived removal.' }
    Assert-FixtureSentinels
    $checks.silent_removal_preserves_data = $true
    $report.status = 'passed'
    Write-Host 'PASS: compiled fixture upgraded through 1.0.0, 1.0.1 and 1.0.10, backed up and uninstalled. User data preserved. WSL and SAC not tested.'
} catch {
    $report.error = $_.Exception.Message
    throw
} finally {
    [IO.File]::WriteAllText((Join-Path $reportRoot 'windows-installer-fixture-check.json'),
        ($report | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))
    if ($createdRegistry) { Remove-Item -LiteralPath $registry -Recurse -Force }
    # Deliberately retain failure logs in ReportDirectory; WorkDirectory is owned
    # by the outer compile-fixture test and removed only by that caller.
}
