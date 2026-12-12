# Integration check: real worker processes and a recording executable, no WSL installation.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$temporary = Join-Path ([IO.Path]::GetTempPath()) ('newpat handoff & ' + [char]0x03A9 + '-' + [Guid]::NewGuid().ToString('N'))
$oldLocal = $env:LOCALAPPDATA
$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:Children = @()
$primaryFailure = $null

function Assert-Test([bool] $Condition, [string] $Description) {
    if (-not $Condition) { throw ('FAIL: ' + $Description) }
    Write-Host ('PASS: ' + $Description)
}
function Quote-Test([string] $Value) {
    return '"' + [regex]::Replace([regex]::Replace($Value, '(\\*)"', '$1$1\"'), '(\\+)$', '$1$1') + '"'
}
function Wait-TestFile([string] $File) {
    $limit = [DateTime]::UtcNow.AddSeconds(20)
    while (-not (Test-Path -LiteralPath $File)) {
        if ([DateTime]::UtcNow -gt $limit) { throw "Timed out waiting for $File" }
        Start-Sleep -Milliseconds 50
    }
}
function Write-TestJson([string] $File, $Object) {
    [IO.Directory]::CreateDirectory((Split-Path -Parent $File)) | Out-Null
    [IO.File]::WriteAllText($File, ($Object | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))
}
function Start-TestProcess([string] $Arguments, $Environment = @{}) {
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $powershell
    $start.Arguments = $Arguments
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    foreach ($key in $Environment.Keys) { $start.EnvironmentVariables[$key] = $Environment[$key] }
    $process = [Diagnostics.Process]::Start($start)
    $script:Children += $process
    return $process
}

function Wait-TestRelaunch([string] $Root) {
    foreach ($phase in @(@('reopened-process.json', 'reopened-observed', 'bridge'),
                        @('reopened-child-process.json', 'reopened-child-observed', 'windowed child'))) {
        $recordFile = Join-Path $Root $phase[0]
        Wait-TestFile $recordFile
        $record = Get-Content -LiteralPath $recordFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $process = [Diagnostics.Process]::GetProcessById([int]$record.pid)
        # Both detached processes wait for acknowledgement. Pin each real handle
        # before release and never attach cleanup to a reused, unrelated PID.
        $null = $process.Handle
        $started = $process.StartTime
        if ($null -eq $started -or $started.ToUniversalTime().Ticks -ne [long]$record.started_ticks) {
            $process.Dispose()
            throw 'Reopened fixture process identity does not match.'
        }
        $script:Children += $process
        [IO.File]::WriteAllText((Join-Path $Root $phase[1]), 'handle retained')
        Assert-Test ($process.WaitForExit(20000)) ('reopened fixture ' + $phase[2] + ' finishes before directory cleanup')
        $exitCode = $process.ExitCode
        Assert-Test ($null -ne $exitCode -and $exitCode -eq 0) ('reopened fixture ' + $phase[2] + " exits successfully (exit $exitCode)")
    }
}

try {
    [IO.Directory]::CreateDirectory($temporary) | Out-Null
    $env:LOCALAPPDATA = Join-Path $temporary 'user-local'
    [IO.Directory]::CreateDirectory((Join-Path $env:LOCALAPPDATA 'NewPat-Desktop')) | Out-Null
    $fixture = Join-Path $temporary 'recording-installer.exe'
    Add-Type -TypeDefinition @'
using System;
using System.IO;
class RecordingInstaller {
  static int Main(string[] args) {
    string root = Environment.GetEnvironmentVariable("NEWPAT_HANDOFF_FIXTURE");
    if (args.Length > 1 && args[1] == "extract-update") {
      File.WriteAllLines(Path.Combine(root,"extracted.txt"),args);
      string destination = args[Array.IndexOf(args,"--destination")+1];
      string scripts = Path.Combine(destination,"app","installer","windows");
      Directory.CreateDirectory(scripts);
      File.Copy(Path.Combine(root,"zip-worker.ps1"),Path.Combine(scripts,"install-zip.ps1"));
      return 0;
    }
    if (args.Length > 0 && (args[0] == "-m" || Path.GetFileName(args[0]) == "gui-launch.py")) {
      using (var process = System.Diagnostics.Process.GetCurrentProcess()) {
        string record = "{\"pid\":" + process.Id + ",\"started_ticks\":" + process.StartTime.ToUniversalTime().Ticks + "}";
        string temporary = Path.Combine(root,"reopened-child-process.tmp");
        File.WriteAllText(temporary,record);
        File.Move(temporary,Path.Combine(root,"reopened-child-process.json"));
        DateTime deadline = DateTime.UtcNow.AddSeconds(20);
        while (!File.Exists(Path.Combine(root,"reopened-child-observed"))) {
          if (DateTime.UtcNow > deadline) return 2;
          System.Threading.Thread.Sleep(20);
        }
      }
      File.WriteAllLines(Path.Combine(root,"reopened.txt"), args);
      return 0;
    }
    File.WriteAllLines(Path.Combine(root,"invoked.txt"), args);
    File.WriteAllText(Path.Combine(root,"invoked-location.txt"),System.Reflection.Assembly.GetExecutingAssembly().Location);
    string[] behavior = File.ReadAllLines(Path.Combine(root,"behavior.txt"));
    if (behavior[1] != "keep") {
      string app = Path.Combine(root,"app & space");
      string commit = new string('b',40);
      string runtime = "sha256:" + new string('c',64);
      string state = "{\"schema_version\":1,\"installation_channel\":\"desktop\",\"phase\":\""+behavior[1]+"\",\"version\":\""+behavior[2]+"\",\"source_commit\":\""+commit+"\",\"runtime_image\":\""+runtime+"\"}";
      File.WriteAllText(Path.Combine(app,".runtime","installer","state.json"),state);
      File.WriteAllText(Path.Combine(app,".distribution","installer-manifest.json"),state);
    }
    return Int32.Parse(behavior[0]);
  }
}
'@ -Language CSharp -OutputAssembly $fixture -OutputType ConsoleApplication
    $holder = Join-Path $temporary 'parent-holder.ps1'
    [IO.File]::WriteAllText($holder, @'
param([string]$Release,[int]$Code=85)
$limit=[DateTime]::UtcNow.AddMinutes(2)
while(-not(Test-Path -LiteralPath $Release)){if([DateTime]::UtcNow -gt $limit){exit 1};Start-Sleep -Milliseconds 50}
exit $Code
'@)
    foreach ($case in @('success', 'busy', 'tampered', 'canceled', 'unconfirmed', 'pending', 'reboot', 'failed', 'old-ready', 'wrong-version', 'bootstrap', 'bootstrap-tampered', 'zip', 'zip-failed')) {
        $root = Join-Path $temporary $case
        $zipCase = $case.StartsWith('zip')
        # Retain one historical update. Exercise bootstrap, ZIP and failure paths across the major version.
        $fromVersion = if ($case -eq 'success') { '0.9.99' } else { '0.9.100' }
        $targetVersion = if ($case -eq 'success') { '0.9.100' } else { '1.0.0' }
        $app = if ($zipCase) { Join-Path $root ('NewPat\versions\' + $fromVersion + '-' + ('a'*40)) } else { Join-Path $root 'app & space' }
        $work = Join-Path $root 'outside app worker'
        $data = Join-Path $root 'research data'
        foreach ($dir in @($work,$data,(Join-Path $app 'scripts\windows'),(Join-Path $app 'installer\windows'),
            (Join-Path $app '.runtime\installer'),(Join-Path $app '.distribution'))) {
            [IO.Directory]::CreateDirectory($dir) | Out-Null
        }
        $sentinel = Join-Path $data 'preserve.txt'
        [IO.File]::WriteAllText($sentinel,'research data stays unchanged')
        $preference = Join-Path $env:LOCALAPPDATA 'NewPat-Desktop\preferences.json'
        [IO.File]::WriteAllText($preference,'{"schema_version":1,"language":"en"}')
        $sentinelHash = (Get-FileHash -LiteralPath $sentinel -Algorithm SHA256).Hash
        $preferenceHash = (Get-FileHash -LiteralPath $preference -Algorithm SHA256).Hash
        Copy-Item -LiteralPath (Join-Path $projectRoot 'scripts\windows\run.ps1') -Destination (Join-Path $app 'scripts\windows\run.ps1')
        Copy-Item -LiteralPath (Join-Path $projectRoot 'scripts\windows\gui-launch.py') -Destination (Join-Path $app 'scripts\windows\gui-launch.py')
        Copy-Item -LiteralPath $fixture -Destination (Join-Path $app 'python-fixture.exe')
        # Model the windowed interpreter entry used by the production GUI
        # launcher; its actual no-console lease is tested with real pythonw.
        Copy-Item -LiteralPath $fixture -Destination (Join-Path $app 'pythonw.exe')
        [IO.File]::WriteAllText((Join-Path $app 'scripts\windows\common.ps1'), @'
$fixtureRoot = $env:NEWPAT_HANDOFF_FIXTURE
$fixtureProcess = [Diagnostics.Process]::GetCurrentProcess()
$fixtureRecord = @{pid=$PID;started_ticks=$fixtureProcess.StartTime.ToUniversalTime().Ticks} | ConvertTo-Json
$fixtureTemporary = Join-Path $fixtureRoot 'reopened-process.tmp'
[IO.File]::WriteAllText($fixtureTemporary,$fixtureRecord,(New-Object Text.UTF8Encoding($false)))
[IO.File]::Move($fixtureTemporary,(Join-Path $fixtureRoot 'reopened-process.json'))
$fixtureProcess.Dispose()
$fixtureDeadline = [DateTime]::UtcNow.AddSeconds(20)
while (-not (Test-Path -LiteralPath (Join-Path $fixtureRoot 'reopened-observed'))) {
    if ([DateTime]::UtcNow -gt $fixtureDeadline) { throw 'Relaunch observer did not acknowledge the process.' }
    Start-Sleep -Milliseconds 20
}
function Get-NewPatProject { return (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) }
function Set-NewPatEnvironment([string]$Project) {}
function Get-NewPatPython([string]$Project) { return (Join-Path $Project 'python-fixture.exe') }
'@)
        [IO.File]::WriteAllText((Join-Path $app 'installer\windows\bootstrap-common.ps1'), @'
function Read-NewPatInstallerManifest([string]$Path) { return (Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json) }
function Assert-NewPatRuntimeBinding($Manifest,$State,$Configuration) {
 if($Manifest.source_commit -cne $State.source_commit){throw 'binding mismatch'}
}
function Resolve-NewPatInstallPath([string]$Path) { return [IO.Path]::GetFullPath($Path) }
function Assert-NewPatInstallPathWithoutLinks([string]$Path) { Assert-LocalPath $Path | Out-Null }
'@)
        $state = [ordered]@{schema_version=1;installation_channel='desktop';phase='ready';version=$fromVersion;source_commit=('a'*40);runtime_image=('sha256:'+('c'*64))}
        Write-TestJson (Join-Path $app '.runtime\installer\state.json') $state
        Write-TestJson (Join-Path $app '.distribution\installer-manifest.json') $state
        Write-TestJson (Join-Path $app '.runtime\backend.json') @{schema_version=1}
        $code = if($case -eq 'reboot'){3010}elseif($case -eq 'failed'){1}else{0}
        $phase = if($case -eq 'pending'){'verifying_installation'}elseif($case -eq 'old-ready'){'keep'}else{'ready'}
        $reportedVersion = if ($case -eq 'wrong-version') { $fromVersion } else { $targetVersion }
        [IO.File]::WriteAllLines((Join-Path $root 'behavior.txt'),[string[]]@([string]$code,$phase,$reportedVersion))
        $bootstrapCase = -not $zipCase
        $packageName = if ($zipCase) { "NewPat-$targetVersion-Windows-complete.zip" } else { "NewPat-$targetVersion-Windows-payload.zip" }
        $package = Join-Path $root $packageName
        if ($bootstrapCase) {
            # This executable records argv; payload parsing is exercised by the
            # downloader/package tests. Here use non-executable payload bytes to
            # prove the worker runs the retained bootstrap, not the ZIP.
            [IO.File]::WriteAllText($package,'verified payload fixture')
            $retained = Join-Path $app '.runtime\setup\NewPat-Setup.exe'
            [IO.Directory]::CreateDirectory((Split-Path -Parent $retained)) | Out-Null
            Copy-Item -LiteralPath $fixture -Destination $retained
            $setupHash = (Get-FileHash -LiteralPath $retained -Algorithm SHA256).Hash.ToLowerInvariant()
            Write-TestJson (Join-Path $app '.runtime\bootstrap-install.json') @{
                schema_version=1;installation_method='bootstrap';setup_sha256=$setupHash
            }
        } else {
            [IO.File]::WriteAllText($package,'verified ZIP fixture')
            $zipRoot = Join-Path $root 'NewPat'
            Write-TestJson (Join-Path $zipRoot 'installation.json') @{
                schema_version=1;product='newpat-desktop';installation_method='zip'
            }
            Write-TestJson (Join-Path $zipRoot 'current.json') @{
                schema_version=1;version=$fromVersion;source_commit=('a'*40);app_dir=$app
            }
            Write-TestJson (Join-Path $app '.runtime\zip-install.json') @{
                schema_version=1;installation_method='zip';root=$zipRoot
            }
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'zip-common.ps1') -Destination (Join-Path $app 'installer\windows\zip-common.ps1')
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'activity-lock.ps1') -Destination (Join-Path $app 'installer\windows\activity-lock.ps1')
            [IO.Directory]::CreateDirectory((Join-Path $app '.runtime\python')) | Out-Null
            Copy-Item -LiteralPath $fixture -Destination (Join-Path $app '.runtime\python\python.exe')
            [IO.File]::WriteAllText((Join-Path $app 'installer\windows\zip_package.py'),'# extraction is recorded; archive verification has dedicated round-trip tests')
            [IO.File]::WriteAllText((Join-Path $root 'zip-worker.ps1'), @'
param([string]$BundleDirectory,[string]$InstallRoot)
$ErrorActionPreference='Stop'
$root=$env:NEWPAT_HANDOFF_FIXTURE
try {
if($InstallRoot -ine (Join-Path $root 'NewPat')) { throw 'ZIP update did not preserve the selected installation root' }
[IO.File]::WriteAllLines((Join-Path $root 'invoked.txt'),[string[]]@($BundleDirectory,$InstallRoot))
if((Split-Path -Leaf $root) -ceq 'zip-failed') { exit 1 }
$previous=Get-Content -LiteralPath (Join-Path $InstallRoot 'current.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$version=[IO.File]::ReadAllLines((Join-Path $root 'behavior.txt'))[2]
$app=Join-Path $InstallRoot ('versions\'+$version+'-'+('b'*40))
[IO.Directory]::CreateDirectory($app)|Out-Null
Copy-Item -LiteralPath (Join-Path $previous.app_dir 'scripts') -Destination $app -Recurse
Copy-Item -LiteralPath (Join-Path $previous.app_dir 'installer') -Destination $app -Recurse
Copy-Item -LiteralPath (Join-Path $previous.app_dir 'python-fixture.exe') -Destination $app
Copy-Item -LiteralPath (Join-Path $previous.app_dir 'pythonw.exe') -Destination $app
[IO.Directory]::CreateDirectory((Join-Path $app '.runtime\installer'))|Out-Null
[IO.Directory]::CreateDirectory((Join-Path $app '.distribution'))|Out-Null
$state=@{schema_version=1;installation_channel='desktop';phase='ready';version=$version;source_commit=('b'*40);runtime_image=('sha256:'+('c'*64))}|ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $app '.runtime\installer\state.json'),$state)
[IO.File]::WriteAllText((Join-Path $app '.distribution\installer-manifest.json'),$state)
[IO.File]::WriteAllText((Join-Path $app '.runtime\backend.json'),'{"schema_version":1}')
$pointer=@{schema_version=1;version=$version;source_commit=('b'*40);app_dir=$app}|ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $InstallRoot 'current.json'),$pointer)
exit 0
} catch {
    [IO.File]::WriteAllText((Join-Path $root 'zip-worker-error.txt'), ($_ | Out-String), (New-Object Text.UTF8Encoding($false)))
    throw
}
'@)
        }
        $release = Join-Path $root 'release-parent'
        $parentCode = if ($case -eq 'unconfirmed') { 0 } else { 85 }
        $parent = Start-TestProcess ('-NoLogo -NoProfile -ExecutionPolicy Bypass -File ' + (Quote-Test $holder) + ' -Release ' + (Quote-Test $release) + ' -Code ' + $parentCode)
        $descriptor = Join-Path $work 'handoff.json'
        $handoffRecord = [ordered]@{
            schema_version=1;installation_channel='desktop';parent_pid=$parent.Id;project_dir=$app;package=$package
            sha256=(Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash.ToLowerInvariant();size=(Get-Item -LiteralPath $package).Length
            version=$targetVersion;source_commit=('b'*40);data_dir=$data
        }
        if ($bootstrapCase) { $handoffRecord.installation_method = 'bootstrap'; $handoffRecord.setup_sha256 = $setupHash }
        if ($zipCase) { $handoffRecord.installation_method = 'zip' }
        Write-TestJson $descriptor $handoffRecord
        $workerPath = Join-Path $work 'update-handoff.ps1'
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'update-handoff.ps1') -Destination $workerPath
        # The bundled worker sets only its own process policy, also when the
        # launching process has the default Restricted policy. No machine policy changes.
        $worker = Start-TestProcess ('-NoLogo -NoProfile -ExecutionPolicy Bypass -File ' + (Quote-Test $workerPath) + ' -Descriptor ' + (Quote-Test $descriptor) + ' -NoPause') @{
            NEWPAT_HANDOFF_FIXTURE=$root; PSExecutionPolicyPreference='Restricted'
        }
        Wait-TestFile (Join-Path $work 'ready.json')
        Assert-Test (-not (Test-Path -LiteralPath (Join-Path $root 'invoked.txt'))) "$case waits for the current CLI to exit"
        $shared = $null
        try {
            if($case -eq 'busy') {
                $shared=[IO.File]::Open((Join-Path $env:LOCALAPPDATA 'NewPat-Desktop\activity.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::Read,[IO.FileShare]::ReadWrite)
            }
            if($case -eq 'tampered'){[IO.File]::AppendAllText($package,'modified after download')}
            if($case -eq 'bootstrap-tampered'){[IO.File]::AppendAllText($retained,'modified after offer')}
            if($case -eq 'canceled'){[IO.File]::WriteAllText((Join-Path $work 'cancel'),'cancel')}
            [IO.File]::WriteAllText($release,'exit')
            Assert-Test ($worker.WaitForExit(30000)) "$case worker completes"
        } finally {if($null -ne $shared){$shared.Dispose()}}
        if($case -in @('success','bootstrap','zip')) {
            if ($worker.ExitCode -ne 0) {
                foreach ($diagnostic in @('handoff.log','error.txt')) {
                    $file = Join-Path $work $diagnostic
                    if (Test-Path -LiteralPath $file) {
                        Write-Host ($diagnostic + ':')
                        Write-Host (Get-Content -LiteralPath $file -Raw -Encoding UTF8)
                    }
                }
                $zipError = Join-Path $root 'zip-worker-error.txt'
                if (Test-Path -LiteralPath $zipError) { Write-Host (Get-Content -LiteralPath $zipError -Raw -Encoding UTF8) }
                throw "The $case worker failed with exit $($worker.ExitCode); no relaunch is expected."
            }
            Wait-TestRelaunch $root
            Wait-TestFile (Join-Path $root 'reopened.txt')
        }
        if($case -in @('busy','tampered','canceled','unconfirmed','bootstrap-tampered')) {
            Assert-Test (-not(Test-Path -LiteralPath (Join-Path $root 'invoked.txt'))) "$case never starts an installer"
        } else {
            Assert-Test (Test-Path -LiteralPath (Join-Path $root 'invoked.txt')) "$case invokes the verified executable"
            $arguments=Get-Content -LiteralPath (Join-Path $root 'invoked.txt') -Encoding UTF8
            if ($zipCase) {
                Assert-Test ($arguments.Count -eq 2 -and $arguments[0] -ieq (Join-Path $work 'verified-zip') -and
                    $arguments[1] -ieq $zipRoot) 'ZIP worker receives separate bundle and persistent install roots'
                Assert-Test (-not (Test-Path -LiteralPath (Join-Path $work 'verified-zip\NewPat'))) 'ZIP update never installs under its temporary extraction directory'
                $pointer = Get-Content -LiteralPath (Join-Path $zipRoot 'current.json') -Raw -Encoding UTF8 | ConvertFrom-Json
                $expectedVersion = if ($case -ceq 'zip') { $targetVersion } else { $fromVersion }
                $expectedCommit = if ($case -ceq 'zip') { 'b'*40 } else { 'a'*40 }
                $expectedApp = Join-Path $zipRoot ('versions\' + $expectedVersion + '-' + $expectedCommit)
                Assert-Test ($pointer.version -ceq $expectedVersion -and $pointer.source_commit -ceq $expectedCommit -and
                    $pointer.app_dir -ieq $expectedApp) "$case selects the expected application after $fromVersion -> $targetVersion"
                $extracted = [IO.File]::ReadAllLines((Join-Path $root 'extracted.txt'))
                $expectedArgs = @('extract-update', '--package', $package, '--destination', $arguments[0],
                    '--version', $targetVersion, '--source', $handoffRecord.source_commit, '--sha256', $handoffRecord.sha256)
                Assert-Test (($extracted[1..($extracted.Length-1)] -join '|') -ceq ($expectedArgs -join '|')) 'ZIP extraction uses the exact accepted package identity'
            } else {
                Assert-Test ($arguments -ccontains ('/DIR='+$app) -and $arguments -ccontains '/NEWPATUPDATE=1') "$case preserves the application path as one argv value"
            }
            if ($bootstrapCase) {
                Assert-Test ($arguments -ccontains ('/NEWPATPACKAGE='+$package) -and
                    $arguments -ccontains ('/NEWPATVERSION='+$targetVersion) -and
                    $arguments -ccontains ('/NEWPATSOURCE='+('b'*40)) -and
                    $arguments -ccontains ('/NEWPATSHA256='+$handoffRecord.sha256) -and
                    $arguments -ccontains ('/NEWPATSIZE='+$handoffRecord.size)) 'bootstrap receives the exact accepted payload identity without latest lookup'
                $executed = [IO.File]::ReadAllText((Join-Path $root 'invoked-location.txt'))
                Assert-Test ($executed -ieq (Join-Path $work 'NewPat-Setup.exe')) 'bootstrap executes outside application before replacement'
                Assert-Test ((Get-FileHash -LiteralPath $executed -Algorithm SHA256).Hash.ToLowerInvariant() -ceq $setupHash) 'bootstrap executable bytes remain unchanged'
            }
        }
        if($case -in @('success','bootstrap','zip')) {
            Assert-Test ($worker.ExitCode -eq 0) 'two-version ready update reopens through production run.ps1'
        } else {
            Assert-Test (-not(Test-Path -LiteralPath (Join-Path $root 'reopened.txt'))) "$case does not reopen NewPat"
            Assert-Test ($worker.ExitCode -ne 0) "$case reports an incomplete handoff"
            if ($case -eq 'wrong-version') {
                Assert-Test ((Get-Content -LiteralPath (Join-Path $work 'error.txt') -Raw) -match 'Preparazione non conclusa') 'ready state with the right commit but wrong version is rejected'
            }
        }
        Assert-Test ((Get-FileHash -LiteralPath $sentinel -Algorithm SHA256).Hash -ceq $sentinelHash -and
            (Get-FileHash -LiteralPath $preference -Algorithm SHA256).Hash -ceq $preferenceHash) "$case preserves research data and user preferences"
    }
} catch {
    $primaryFailure = $_
    throw
} finally {
    # Stop only test-owned processes, in reverse start order so releasing the
    # parent cannot race a still-live worker into launching another fixture.
    for($index=$script:Children.Count-1;$index -ge 0;$index--) {
        $child=$script:Children[$index]
        try{if(-not $child.HasExited){$child.Kill();$child.WaitForExit(5000)|Out-Null};$child.Dispose()}catch{}
    }
    $env:LOCALAPPDATA=$oldLocal
    try {
        if(Test-Path -LiteralPath $temporary){Remove-Item -LiteralPath $temporary -Recurse -Force}
    } catch {
        if ($null -eq $primaryFailure) { throw }
        Write-Warning ('Cleanup after the original test failure also failed: ' + $_.Exception.Message)
    }
}
