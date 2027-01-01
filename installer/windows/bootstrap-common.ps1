Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-profile.ps1')

function Get-NewPatApplicationVersion {
    $versionFile = Join-Path $PSScriptRoot '../../src/newpat/__init__.py'
    $source = Get-Content -LiteralPath $versionFile -Raw -Encoding UTF8
    $match = [regex]::Match($source, '(?m)^__version__ = "((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))"\s*$')
    if (-not $match.Success) { throw 'Identita della build NewPat non valida.' }
    return $match.Groups[1].Value
}

function Read-NewPatInstallerManifest([string] $Path) {
    return Read-NewPatVersionManifest $Path (Get-NewPatApplicationVersion)
}

# Maintenance can inspect the assets of a different, pending ZIP version.
# Setup and launch always use the running build's version above.
function Read-NewPatVersionManifest([string] $Path, [string] $ExpectedVersion) {
    $manifest = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.schema_version -ne 1 -or $manifest.version -cne $ExpectedVersion -or
        $manifest.release_tag -cne ('v' + $manifest.version) -or
        $manifest.source_commit -cnotmatch '^[a-f0-9]{40}$' -or
        $manifest.runtime_image -cnotmatch '^sha256:[a-f0-9]{64}$') {
        throw 'Manifest installer non valido o di una versione non supportata.'
    }
    if ($null -eq $manifest.PSObject.Properties['installation_profile']) { throw 'Profilo di installazione assente dal manifest.' }
    Assert-NewPatInstallationProfile $manifest.installation_profile
    foreach ($name in @('rootfs', 'scientific_image')) {
        $asset = $manifest.assets.$name
        if ($asset.file -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz$' -or
            $asset.sha256 -cnotmatch '^[a-f0-9]{64}$' -or
            (($asset.size -isnot [int]) -and ($asset.size -isnot [long])) -or $asset.size -le 0) {
            throw "Metadati dell'asset $name non validi."
        }
        $expectedUrls = @(Get-NewPatOfficialRepositories | ForEach-Object {
            'https://github.com/' + $_ + '/releases/download/' + $manifest.release_tag + '/' + $asset.file
        })
        if ($expectedUrls -cnotcontains $asset.url) {
            throw "URL dell'asset $name non autorizzato: atteso il repository e il tag della release NewPat."
        }
    }
    if ($manifest.assets.rootfs.file -eq $manifest.assets.scientific_image.file) {
        throw 'I due asset devono avere nomi distinti.'
    }
    return $manifest
}

function Write-NewPatJsonAtomic([string] $Path, $Value) {
    $parent = Split-Path -Parent $Path
    [IO.Directory]::CreateDirectory($parent) | Out-Null
    $temporary = Join-Path $parent ('.write-' + [Guid]::NewGuid().ToString('N') + '.json')
    try {
        $json = ($Value | ConvertTo-Json -Depth 12) + "`n"
        [IO.File]::WriteAllText($temporary, $json, (New-Object Text.UTF8Encoding($false)))
        if ([IO.File]::Exists($Path)) {
            [IO.File]::Replace($temporary, $Path, [NullString]::Value)
        } else {
            [IO.File]::Move($temporary, $Path)
        }
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
}

function Test-NewPatAsset([string] $Path, $Asset) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $Path).Length -ne $Asset.size) { return $false }
    return ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -ceq $Asset.sha256)
}

function Get-NewPatAsset($Asset, [string] $CacheDirectory, [string] $AssetDirectory) {
    # The manifest always comes from the installed app. Offline folders supply bytes only.
    $cache = Join-Path $CacheDirectory ($Asset.sha256 + '-' + $Asset.file)
    if (Test-NewPatAsset $cache $Asset) { return $cache }
    if ($AssetDirectory) {
        $provided = Join-Path $AssetDirectory $Asset.file
        if (Test-Path -LiteralPath $provided -PathType Leaf) {
            Write-Host "Verifica asset locale: $($Asset.file)"
            if (-not (Test-NewPatAsset $provided $Asset)) {
                throw "Dimensione o SHA-256 non corrispondenti per $provided. Scaricare nuovamente l'asset della stessa release."
            }
            # Keep this file outside the app: resuming a setup must not require the installer medium.
            $temporaryCopy = $cache + '.copy-' + [Guid]::NewGuid().ToString('N')
            try {
                Copy-Item -LiteralPath $provided -Destination $temporaryCopy
                if (-not (Test-NewPatAsset $temporaryCopy $Asset)) { throw 'Copia asset non integra.' }
                Move-Item -LiteralPath $temporaryCopy -Destination $cache -Force
            } finally {
                if (Test-Path -LiteralPath $temporaryCopy) { Remove-Item -LiteralPath $temporaryCopy -Force }
            }
            return $cache
        }
    }
    Write-Host "Download verificato della release $($Asset.file) (puo' richiedere diversi minuti)..."
    $temporary = $cache + '.download-' + [Guid]::NewGuid().ToString('N')
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $releasePath = $Asset.url.Substring($Asset.url.IndexOf('/releases/download/'))
        $downloadUrl = (Get-NewPatOnlineRepository) + $releasePath
        Invoke-WebRequest -UseBasicParsing -Uri $downloadUrl -OutFile $temporary -TimeoutSec 3600
        if (-not (Test-NewPatAsset $temporary $Asset)) {
            throw "Dimensione o SHA-256 non corrispondenti per $($Asset.file). Nessun contenuto scaricato viene eseguito."
        }
        Move-Item -LiteralPath $temporary -Destination $cache -Force
        return $cache
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
    }
}

function Assert-NewPatWindowsPlatform([bool] $Is64BitOS, [bool] $Is64BitProcess,
    [string] $Architecture, [int] $Build, [int] $ProductType) {
    # Windows Server can have newer build numbers but is not a desktop target.
    if (-not $Is64BitOS -or -not $Is64BitProcess -or $Architecture -ine 'AMD64') {
        throw 'NewPat richiede Windows x64 Intel/AMD e PowerShell a 64 bit. Windows ARM e Windows a 32 bit non sono supportati.'
    }
    if ($ProductType -ne 1 -or ($Build -ne 19045 -and $Build -lt 22000)) {
        throw "NewPat richiede Windows 10 22H2 x64 (build 19045) oppure Windows 11 x64. Windows Server non e supportato. Build rilevata: $Build; ProductType: $ProductType."
    }
}

function Assert-NewPatWindowsUser {
    $architecture = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
    $build = [int](Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').CurrentBuildNumber
    $product = (Get-CimInstance -ClassName Win32_OperatingSystem).ProductType
    Assert-NewPatWindowsPlatform ([Environment]::Is64BitOperatingSystem) ([Environment]::Is64BitProcess) $architecture $build $product
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Avviare NewPat normalmente, senza Esegui come amministratore. Solo l abilitazione WSL richiede UAC; dati e distribuzione devono appartenere all utente normale.'
    }
}

function Get-NewPatWslReadiness {
    if (-not (Test-Path -LiteralPath $script:NewPatWsl -PathType Leaf)) {
        return [pscustomobject]@{ Ready = $false; Kind = 'missing'; Version = ''; Detail = 'WSL non installato.' }
    }
    $versionResult = Invoke-NewPatWsl @('--version') -AllowFailure -TimeoutSeconds 30
    # Later lines describe the kernel and Windows, not the WSL package version.
    # An empty pipeline produces AutomationNull in Windows PowerShell 5.1;
    # casting that value at a .NET method boundary can still pass a null input.
    # Keep an explicit string even when the executable produces no output.
    $line = ''
    foreach ($candidate in ([string] $versionResult.Text -split '[\r\n]+')) {
        if (-not [string]::IsNullOrWhiteSpace($candidate)) { $line = $candidate; break }
    }
    $match = [regex]::Match($line, '\b[0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?\b')
    if ($versionResult.ExitCode -ne 0 -or -not $match.Success -or [version] $match.Value -lt [version] '1.0.0') {
        return [pscustomobject]@{ Ready = $false; Kind = 'legacy'; Version = ''; Detail = 'WSL deve essere installato o aggiornato alla versione distribuita da Microsoft.' }
    }
    $status = Invoke-NewPatWsl @('--status') -AllowFailure -TimeoutSeconds 30
    $ready = $status.ExitCode -eq 0 -and $null -ne (Get-Service -Name vmcompute -ErrorAction SilentlyContinue)
    return [pscustomobject]@{ Ready = $ready; Kind = $(if ($ready) { 'ready' } else { 'configuration' }); Version = $match.Value; Detail = $status.Text }
}

function ConvertTo-NewPatNativeArgument([string] $Value) {
    # ProcessStartInfo.ArgumentList is unavailable in Windows PowerShell 5.1.
    # Apply Windows command-line quoting, including trailing backslashes.
    if ($Value -ne '' -and $Value -notmatch '[\s"]') { return $Value }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

function Stop-NewPatSetupCheck([Diagnostics.Process] $Process) {
    if (-not $Process.HasExited) {
        if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) {
            # Closing the Python supervisor closes its private job.
            $Process.Kill()
        } else {
            $Process.Kill($true)
        }
        if (-not $Process.WaitForExit(5000)) {
            throw 'Arresto del controllo di preparazione non confermato.'
        }
    }
}

function Invoke-NewPatSetupCheck([string] $Executable, [string[]] $Arguments,
    [string] $LogDirectory, [string] $Name, [int] $TimeoutSeconds = 0,
    [string] $SupervisorPython = $Executable) {
    if ($Name -cnotmatch '^[a-z][a-z0-9-]*$') { throw 'Nome del controllo di preparazione non valido.' }
    if ($TimeoutSeconds -eq 0) {
        $TimeoutSeconds = $(if ($Name -ceq 'doctor') { 300 } else { 1800 })
    }
    if ($TimeoutSeconds -lt 1 -or $TimeoutSeconds -gt 86400) { throw 'Limite del controllo non valido.' }
    [IO.Directory]::CreateDirectory($LogDirectory) | Out-Null
    $stdoutPath = Join-Path $LogDirectory ($Name + '.stdout.log')
    $stderrPath = Join-Path $LogDirectory ($Name + '.stderr.log')
    $exitPath = Join-Path $LogDirectory ($Name + '.exit-code.txt')
    if (Test-Path -LiteralPath $exitPath) { Remove-Item -LiteralPath $exitPath -Force }
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) { throw "Impossibile avviare il controllo $Name." }
    Write-Host ("NewPat: controllo $Name in corso (limite $TimeoutSeconds secondi). Diagnostica: $stdoutPath ; $stderrPath")
    $start = New-Object Diagnostics.ProcessStartInfo
    $waitMilliseconds = $TimeoutSeconds * 1000
    if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) {
        $source = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
        $supervisor = Join-Path $source 'src\newpat\windows_setup_check.py'
        $start.FileName = $SupervisorPython
        $Arguments = @('-X', 'utf8', '-u', $supervisor, [string]$TimeoutSeconds, '--', $Executable) + $Arguments
        # The supervisor enforces the check deadline. Allow bounded time for
        # interpreter startup, job termination and the final pipe drain.
        $waitMilliseconds += 10000
    } else {
        $start.FileName = $Executable
    }
    $start.Arguments = (($Arguments | ForEach-Object { ConvertTo-NewPatNativeArgument $_ }) -join ' ')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $start
    $encoding = New-Object Text.UTF8Encoding($false)
    $stdoutFile = $null
    $stderrFile = $null
    $started = $false
    $copyCancellation = New-Object Threading.CancellationTokenSource
    try {
        # A one-byte FileStream buffer prevents small diagnostics from waiting
        # for process exit. The streams are readable while both pipes drain.
        $stdoutFile = [IO.FileStream]::new($stdoutPath, [IO.FileMode]::Create,
            [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite, 1, [IO.FileOptions]::Asynchronous)
        $stderrFile = [IO.FileStream]::new($stderrPath, [IO.FileMode]::Create,
            [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite, 1, [IO.FileOptions]::Asynchronous)
        $watch = [Diagnostics.Stopwatch]::StartNew()
        if (-not $process.Start()) { throw "Impossibile avviare il controllo $Name." }
        $outputPipe = $process.StandardOutput.BaseStream
        $errorPipe = $process.StandardError.BaseStream
        $started = $true
        $stdout = $outputPipe.CopyToAsync($stdoutFile, 4096, $copyCancellation.Token)
        $stderr = $errorPipe.CopyToAsync($stderrFile, 4096, $copyCancellation.Token)
        $completed = $process.WaitForExit($waitMilliseconds)
        $remaining = [Math]::Max(0, $waitMilliseconds - [int]$watch.ElapsedMilliseconds)
        if ($completed) {
            # Descendants may inherit pipe handles. Draining must have the same
            # deadline as execution, even if the immediate child already exited.
            $completed = [Threading.Tasks.Task]::WaitAll([Threading.Tasks.Task[]]@($stdout, $stderr), $remaining)
        }
        $code = if ($completed) { $process.ExitCode } else { 124 }
        [IO.File]::WriteAllText($exitPath, ([string]$code + "`n"), $encoding)
    } finally {
        try {
            if ($started -and -not $process.HasExited) {
                Stop-NewPatSetupCheck $process
            }
        } finally {
            $copyCancellation.Cancel()
            if ($started) {
                $outputPipe.Close()
                $errorPipe.Close()
            }
            if ($null -ne $stdoutFile) { $stdoutFile.Dispose() }
            if ($null -ne $stderrFile) { $stderrFile.Dispose() }
            $copyCancellation.Dispose()
            $process.Dispose()
        }
    }
    if ($code -eq 124) {
        throw "Controllo $Name scaduto dopo $TimeoutSeconds secondi (codice 124). La preparazione puo essere ripresa. Dettagli: $stdoutPath ; $stderrPath"
    }
    foreach ($path in @($stdoutPath, $stderrPath)) {
        $text = [IO.File]::ReadAllText($path, [Text.Encoding]::UTF8)
        if ($text) { Write-Host $text }
    }
    Write-Host ("NewPat: controllo $Name terminato (codice $code).")
    if ($code -ne 0) {
        throw "Controllo $Name non superato (codice $code). Dettagli: $stdoutPath ; $stderrPath"
    }
}

function Invoke-NewPatWsl([string[]] $Arguments, [switch] $AllowFailure, [int] $TimeoutSeconds = 1800) {
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $script:NewPatWsl
    $start.Arguments = (($Arguments | ForEach-Object { ConvertTo-NewPatNativeArgument $_ }) -join ' ')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.Encoding]::UTF8
    $start.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $start
    try {
        $inputEncoding = New-Object Text.UTF8Encoding($false)
        $restoreConsoleEncoding = $false
        $previousInputEncoding = $null
        try {
            if ($null -ne $start.PSObject.Properties['StandardInputEncoding']) {
                $start.StandardInputEncoding = $inputEncoding
            } else {
                # .NET Framework uses Console.InputEncoding and AutoFlush when creating
                # StandardInput: even Start() can write a BOM to an otherwise empty pipe.
                # Bootstrap is single-threaded; restore the console immediately after Start.
                $previousInputEncoding = [Console]::InputEncoding
                [Console]::InputEncoding = $inputEncoding
                $restoreConsoleEncoding = $true
            }
            if (-not $process.Start()) { throw 'Impossibile avviare wsl.exe.' }
        } finally {
            if ($restoreConsoleEncoding) { [Console]::InputEncoding = $previousInputEncoding }
        }
        # No bytes (including a BOM) and EOF: never wait for an install/OOBE prompt.
        $process.StandardInput.Close()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            $process.Kill()
            throw "WSL non risponde entro $TimeoutSeconds secondi. Il setup puo essere ripreso; consultare il log e verificare WSL con il reparto IT."
        }
        $outputText = $stdout.GetAwaiter().GetResult().Replace([string][char]0, '').Trim()
        $errorText = $stderr.GetAwaiter().GetResult().Replace([string][char]0, '').Trim()
        $code = $process.ExitCode
        if ($code -ne 0 -and -not $AllowFailure) {
            throw "WSL non ha completato il comando (codice $code): $outputText $errorText"
        }
        return [pscustomobject]@{ ExitCode = $code; Text = $outputText; ErrorText = $errorText }
    } finally {
        $process.Dispose()
    }
}

function Get-NewPatWslNames {
    $result = Invoke-NewPatWsl @('--list', '--quiet') -TimeoutSeconds 30
    if (-not $result.Text) { return @() }
    return @($result.Text -split '\r?\n' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

function Get-NewPatLoadedImageId([string] $Output) {
    # The builder exports ONE image by ID, without tags. Use the receipt from
    # loading that verified archive, never an arbitrary image from docker image ls.
    # Graphdriver IDs are config digests; containerd IDs are manifest/index digests.
    if ($Output -cmatch '(?m)^Error\b') {
        throw "Docker segnala un errore nel caricamento dell immagine: $Output"
    }
    $receipts = @($Output -split '\r?\n' | Where-Object { $_ -cmatch '^Loaded image(?: ID)?:' })
    if ($receipts.Count -ne 1 -or
        $receipts[0] -cnotmatch '^Loaded image ID: (sha256:[a-f0-9]{64})$') {
        throw 'Il caricamento deve restituire un solo ID immutabile. Archivio o risposta Docker non riconosciuti; consultare setup.log.'
    }
    return $Matches[1]
}

function Invoke-NewPatRuntimeDocker([string] $Distro, [string[]] $Arguments, [int] $TimeoutSeconds = 120) {
    # Use only the dedicated local daemon, independently of Windows Docker settings.
    $prefix = @('--distribution', $Distro, '--user', 'root', '--exec',
        '/usr/bin/env', '-i', 'HOME=/root', 'LANG=C.UTF-8',
        'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
        'docker', '--host', 'unix:///var/run/docker.sock')
    return (Invoke-NewPatWsl ($prefix + $Arguments) -TimeoutSeconds $TimeoutSeconds)
}

function Install-NewPatScientificImage($Manifest, [string] $CacheDirectory, [string] $AssetDirectory, [string] $Distro) {
    # Reverify and load on each setup/resume. Ordinary launches use the stored ID.
    # This also recovers an interrupted setup without trusting a stale local mapping.
    $archive = Get-NewPatAsset $Manifest.assets.scientific_image $CacheDirectory $AssetDirectory
    $linuxArchive = Invoke-NewPatWsl @('--distribution', $Distro, '--user', 'root',
        '--exec', 'wslpath', '-a', '-u', $archive)
    Write-Host 'Caricamento dell archivio scientifico verificato...'
    $loaded = Invoke-NewPatRuntimeDocker $Distro @('image', 'load', '--input', $linuxArchive.Text) -TimeoutSeconds 3600
    Write-Host $loaded.Text
    if ($loaded.ErrorText) { Write-Host $loaded.ErrorText }
    $imageId = Get-NewPatLoadedImageId $loaded.Text
    $inspection = Invoke-NewPatRuntimeDocker $Distro @('image', 'inspect', '--format',
        '{{.Id}} {{.Os}} {{.Architecture}}', $imageId)
    if ($inspection.Text -cne ($imageId + ' linux amd64')) {
        throw 'L immagine appena caricata non corrisponde all ID restituito o alla piattaforma Linux amd64.'
    }
    Write-Host "Immagine della build: $($Manifest.runtime_image)"
    Write-Host "Immagine nel runtime locale: $imageId"
    return $imageId
}

function Assert-NewPatRuntimeBinding($Manifest, $State, $Configuration) {
    Assert-NewPatInstallationProfile $Manifest.installation_profile
    Assert-NewPatInstallationChannel $State 'Lo stato del runtime'
    Assert-NewPatInstallationChannel $Configuration 'La configurazione del runtime'
    $profile = Get-NewPatInstallationProfile
    foreach ($name in @('resolved_runtime_image', 'runtime_archive_sha256', 'wsl_distro', 'rootfs_sha256')) {
        if ($null -eq $State.PSObject.Properties[$name]) {
            throw ('Verifica del runtime da aggiornare: aprire ' + $profile.display_name + ' - Resume Setup dal menu Start.')
        }
    }
    foreach ($name in @('source_runtime_image', 'runtime_archive_sha256', 'wsl_distro', 'rootfs_sha256')) {
        if ($null -eq $Configuration.PSObject.Properties[$name]) {
            throw ('Configurazione del runtime da aggiornare: aprire ' + $profile.display_name + ' - Resume Setup dal menu Start.')
        }
    }
    $runtimeDirectory = ''
    if ($null -ne $Configuration.PSObject.Properties['runtime_dir']) {
        $runtimeDirectory = [string]$Configuration.runtime_dir
        foreach ($field in @('app_dir', 'runtime_dir', 'cache_dir', 'data_dir', 'runs_dir')) {
            if ($null -eq $Configuration.PSObject.Properties[$field] -or
                $null -eq $State.PSObject.Properties[$field] -or
                (Resolve-NewPatInstallPath $Configuration.$field) -ine (Resolve-NewPatInstallPath $State.$field)) {
                throw "Le destinazioni del runtime non corrispondono alla preparazione: $field."
            }
        }
    }
    Assert-NewPatRuntimeNamespace $Configuration.wsl_distro $Manifest.assets.rootfs.sha256 $runtimeDirectory
    if ($State.wsl_distro -cne $Configuration.wsl_distro -or
        $State.rootfs_sha256 -cne $Manifest.assets.rootfs.sha256 -or
        $Configuration.rootfs_sha256 -cne $Manifest.assets.rootfs.sha256 -or
        $Configuration.runtime_image -cnotmatch '^sha256:[a-f0-9]{64}$' -or
        $State.resolved_runtime_image -cne $Configuration.runtime_image -or
        $Configuration.source_runtime_image -cne $Manifest.runtime_image -or
        $State.runtime_image -cne $Manifest.runtime_image -or
        $Configuration.source_commit -cne $Manifest.source_commit -or
        $Configuration.release_tag -cne $Manifest.release_tag -or
        $State.runtime_archive_sha256 -cne $Manifest.assets.scientific_image.sha256 -or
        $Configuration.runtime_archive_sha256 -cne $Manifest.assets.scientific_image.sha256) {
        throw ('Il runtime configurato non corrisponde a questa release: aprire ' + $profile.display_name + ' - Resume Setup dal menu Start.')
    }
}

function Assert-NewPatDistroLocation([string] $Distro, [string] $ExpectedDirectory) {
    # WSL registration belongs to HKCU. Match its location before recovering an interrupted import.
    $registrations = @(Get-ChildItem -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' |
        ForEach-Object { Get-ItemProperty -LiteralPath $_.PSPath } |
        Where-Object { $_.DistributionName -eq $Distro })
    if ($registrations.Count -ne 1 -or $registrations[0].Version -ne 2) {
        throw "La distribuzione $Distro deve essere WSL2 e appartenere all utente attuale."
    }
    $actual = [string]$registrations[0].BasePath
    if ($actual.StartsWith('\\?\')) { $actual = $actual.Substring(4) }
    if ([IO.Path]::GetFullPath($actual).TrimEnd('\') -ine [IO.Path]::GetFullPath($ExpectedDirectory).TrimEnd('\')) {
        throw "Esiste gia' una distribuzione $Distro registrata altrove. NewPat non la modifica. Consultare il supporto per risolvere il conflitto di nome."
    }
}

function Open-NewPatResumeRegistry([switch] $Create) {
    $path = 'Software\Microsoft\Windows\CurrentVersion\RunOnce'
    if ($Create) { return [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($path) }
    return [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($path, $true)
}

function Register-NewPatResume([string] $Project) {
    Assert-NewPatInstallationLocation $Project
    $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $bootstrap = Join-Path $Project 'installer\windows\bootstrap.ps1'
    $command = '"' + $powershell + '" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "' + $bootstrap + '" -Resume'
    if ($command.Length -gt 260) {
        Write-Host ('Dopo il riavvio aprire ' + (Get-NewPatInstallationProfile).display_name + ' - Resume Setup dal menu Start (percorso troppo lungo per RunOnce).')
        return $false
    }
    $key = Open-NewPatResumeRegistry -Create
    try { $key.SetValue((Get-NewPatInstallationProfile).resume_key, $command, [Microsoft.Win32.RegistryValueKind]::String) }
    finally { $key.Dispose() }
    return $true
}

function Unregister-NewPatResume {
    $key = Open-NewPatResumeRegistry
    if ($null -ne $key) {
        try { $key.DeleteValue((Get-NewPatInstallationProfile).resume_key, $false) } finally { $key.Dispose() }
    }
}
