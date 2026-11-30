[CmdletBinding()]
param([Parameter(Mandatory)][string]$ReleaseDirectory, [switch]$ExerciseAdapters, [switch]$ExerciseWatchdog,
      [switch]$ApproveDriverPublisher)

# Run on a disposable, elevated Windows test machine. Never adopt an existing installation.
$ErrorActionPreference = 'Stop'
$release = (Resolve-Path -LiteralPath $ReleaseDirectory).Path
$reports = @(Get-ChildItem -LiteralPath $release -Filter '*-build-results.json')
if ($reports.Count -ne 1) { throw 'Select one build output directory.' }
$report = Get-Content -Raw -LiteralPath $reports[0].FullName | ConvertFrom-Json
$installer = Join-Path $release $report.installer
if ((Get-FileHash -LiteralPath $installer).Hash -ne $report.installer_sha256) { throw 'Installer checksum mismatch.' }
$app = Join-Path $env:ProgramFiles 'VRM Workspace'
$profile = Join-Path $env:LOCALAPPDATA 'VRM'
$registry = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{3656607B-F4EB-426F-A360-64A33609FF42}_is1'
$owned = 'HKLM:\SYSTEM\CurrentControlSet\Enum\ROOT\VRMWORKSPACE'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (!([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Installer qualification requires an elevated disposable test machine.'
}
$shortcuts = Join-Path ([Environment]::GetFolderPath('CommonPrograms')) 'VRM Workspace'
foreach ($path in @($app, $profile, $registry, $owned, $shortcuts)) {
    if (Test-Path -LiteralPath $path) { throw "Disposable machine already has VRM state at $path." }
}
function Invoke-Setup([string]$Executable, [string]$Log) {
    $proc = Start-Process -FilePath $Executable -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$Log`"") -WindowStyle Hidden -PassThru -Wait
    if ($proc.ExitCode -ne 0) { throw "$Executable exited with $($proc.ExitCode). See $Log." }
}
$result = [ordered]@{installer_sha256=$report.installer_sha256; windows=[Environment]::OSVersion.VersionString; steps=[ordered]@{}}
$manifest = Join-Path $app 'components.json'
$python = Join-Path $app 'python\python.exe'
$uninstaller = Join-Path $app 'unins000.exe'
$addedPublisher = $null
function Test-InstalledInventory {
    & $python -IsB (Join-Path $PSScriptRoot 'verify_install.py') $app --report $reports[0].FullName
    if ($LASTEXITCODE -ne 0) { throw 'Installed payload failed qualification inventory verification.' }
}
try {
    Invoke-Setup $installer (Join-Path $release 'install.log')
    if (!(Test-Path -LiteralPath $registry) -or (Get-FileHash -LiteralPath $manifest).Hash -ne $report.components_sha256) {
        throw 'Installed product registration or inventory mismatch.'
    }
    Test-InstalledInventory
    $shell = New-Object -ComObject WScript.Shell
    foreach ($entry in @('VRM Workspace','Restore physical desktop','VRM Hybrid mode','VRM Window mode')) {
        $linkPath = Join-Path $shortcuts "$entry.lnk"
        if (!(Test-Path -LiteralPath $linkPath) -or $shell.CreateShortcut($linkPath).TargetPath -ne (Join-Path $app 'python\pythonw.exe')) {
            throw "Missing or incorrect launcher $entry."
        }
    }
    & $python -IsB (Join-Path $PSScriptRoot 'smoke.py') $app
    if ($LASTEXITCODE -ne 0) { throw 'Installed runtime smoke test failed.' }
    $result.steps.install = 'passed'
    # Prove that reinstalling replaces a damaged shipped file and preserves user settings.
    New-Item -ItemType Directory -Force -Path $profile | Out-Null
    $settings = Join-Path $profile 'monitors.json'
    Set-Content -LiteralPath $settings -Value '{"Center":{"orientation":0}}' -Encoding ASCII
    $settingsHash = (Get-FileHash -LiteralPath $settings).Hash
    $file = Join-Path $app 'prototypes\webcam\layout_preview.py'
    $fileHash = (Get-FileHash -LiteralPath $file).Hash
    Set-Content -LiteralPath $file -Value '# qualification repair fixture'
    Invoke-Setup $installer (Join-Path $release 'repair.log')
    Test-InstalledInventory
    if ((Get-FileHash -LiteralPath $file).Hash -ne $fileHash -or (Get-FileHash -LiteralPath $settings).Hash -ne $settingsHash) {
        throw 'Repair failed to restore payload or preserve profile.'
    }
    $result.steps.repair = 'passed'
    if ($ExerciseWatchdog) {
        $watchdogResult = Join-Path $release 'watchdog-results.json'
        & $python -IsB (Join-Path $PSScriptRoot 'qualify_watchdog.py') --report $watchdogResult --installer-sha256 $report.installer_sha256
        $watchdogCode = $LASTEXITCODE
        $result.steps.watchdog = Get-Content -Raw -LiteralPath $watchdogResult | ConvertFrom-Json
        if ($watchdogCode -ne 0 -and $watchdogCode -ne 77) { throw "Installed watchdog check returned $watchdogCode." }
    }
    if ($ExerciseAdapters) {
        $helper = Join-Path $app 'bin\VrmPersistentAdapters.exe'
        if ($ApproveDriverPublisher) {
            # On a fresh interactive PC, Windows asks the operator about this publisher.
            # The unattended test explicitly approves only the signer of the pinned catalog.
            $signature = Get-AuthenticodeSignature -LiteralPath (Join-Path $app 'bin\driver\mttvdd.cat')
            $cert = $signature.SignerCertificate
            if ($signature.Status -ne 'Valid' -or $cert.Thumbprint -ne '3CF8CF26D8BA266C3A483AB7D26D4A818E317D76') {
                throw 'Unexpected driver catalog signature.'
            }
            if (!(Test-Path -LiteralPath "Cert:\LocalMachine\TrustedPublisher\$($cert.Thumbprint)")) {
                $store = [Security.Cryptography.X509Certificates.X509Store]::new('TrustedPublisher', 'LocalMachine')
                try {
                    $store.Open('ReadWrite')
                    $store.Add($cert)
                    $addedPublisher = $cert.Thumbprint
                } finally { $store.Close() }
            }
            $result.steps.approved_driver_publisher = $cert.Thumbprint
        }
        foreach ($pass in @('provision', 'repeat_provision')) {
            $deviceSetup = Start-Process -FilePath $helper -ArgumentList 'provision-center' -PassThru -WindowStyle Hidden
            if (!$deviceSetup.WaitForExit(180000)) {
                $deviceSetup.Kill()
                throw "Native adapter setup exceeded three minutes on $pass."
            }
            if ($deviceSetup.ExitCode -ne 0) { throw "Native adapter setup returned $($deviceSetup.ExitCode) on $pass." }
            $deadline = [datetime]::UtcNow.AddSeconds(90)
            do {
                $devices = @(Get-PnpDevice -PresentOnly -Class Display | Where-Object InstanceId -like 'ROOT\VRMWORKSPACE\*')
                if ($devices.Count -eq 6 -and !($devices | Where-Object Status -ne 'OK')) { break }
                Start-Sleep -Seconds 2
            } while ([datetime]::UtcNow -lt $deadline)
            if ($devices.Count -ne 6 -or ($devices | Where-Object Status -ne 'OK')) {
                throw "Expected six started VRM display adapters on $pass. Observed: $($devices | Out-String)"
            }
            & $helper verify-sides
            if ($LASTEXITCODE -ne 0) { throw "Native adapter health check returned $LASTEXITCODE." }
            $result.steps[$pass] = @($devices.InstanceId | Sort-Object)
        }
    }
    Invoke-Setup $uninstaller (Join-Path $release 'uninstall.log')
    if ((Test-Path -LiteralPath $registry) -or (Test-Path -LiteralPath $python) -or (Test-Path -LiteralPath $shortcuts) -or
        (Get-FileHash -LiteralPath $settings).Hash -ne $settingsHash) { throw 'Uninstall postconditions failed.' }
    $result.steps.uninstall = 'passed'
    if ($ExerciseAdapters) {
        $remaining = @(Get-PnpDevice -PresentOnly -Class Display | Where-Object InstanceId -like 'ROOT\VRMWORKSPACE\*')
        if ($remaining) { throw "Uninstall left VRM display devices present: $($remaining.InstanceId)." }
        $result.steps.adapter_removal = 'passed'
    }
} catch {
    $result.error = $_.Exception.Message
    if ($ExerciseAdapters) {
        Get-Content -LiteralPath (Join-Path $env:SystemRoot 'inf\setupapi.dev.log') -Tail 350 -ErrorAction SilentlyContinue |
            Set-Content -LiteralPath (Join-Path $release 'device-setup.log')
    }
    throw
} finally {
    if ($addedPublisher) { Remove-Item -LiteralPath "Cert:\LocalMachine\TrustedPublisher\$addedPublisher" }
    $result | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $release 'installed-results.json') -Encoding UTF8
}
