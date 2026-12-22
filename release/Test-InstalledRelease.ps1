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
$signInTask = 'VRM Workspace - ' + $identity.User.Value
if (Get-ScheduledTask -TaskName $signInTask -ErrorAction SilentlyContinue) { throw 'Existing VRM sign-in task.' }
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'VRM.lnk'
foreach ($path in @($app, $profile, $registry, $owned, $shortcuts, $startupLink)) {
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
function Test-PendingUninstall {
    # Simulate over-the-shoulder elevation: the account running unins000 has
    # no journals. Only this disposable, separately registered profile does.
    $root = Join-Path $env:TEMP ('vrm-profile-' + [guid]::NewGuid().ToString('N'))
    $data = Join-Path $root 'AppData\Local\VRM'
    $profiles = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
    $key = Join-Path $profiles "S-1-5-21-$(Get-Random)-$(Get-Random)-$(Get-Random)-1001"
    $names = @('desktop-recovery.json','physical-displays-recovery.json','driver-count-recovery')
    New-Item -ItemType Directory -Path $root | Out-Null
    try {
        New-Item -ItemType Directory -Path $data -Force | Out-Null
        New-Item -Path $key | Out-Null
        try {
            New-ItemProperty -LiteralPath $key -Name ProfileImagePath -Value $root -PropertyType ExpandString | Out-Null
            foreach ($mask in 1..7) {
                $files = @(foreach ($i in 0..2) {
                    if ($mask -band (1 -shl $i)) { Join-Path $data $names[$i] }
                })
                foreach ($journal in $files) { [IO.File]::WriteAllText($journal, 'fixture') }
                $log = Join-Path $release "blocked-uninstall-$mask.log"
                $proc = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$log`"") -WindowStyle Hidden -PassThru -Wait
                if ($proc.ExitCode -eq 0 -or !(Select-String -LiteralPath $log -SimpleMatch 'VRM recovery pending or profile inaccessible' -Quiet)) {
                    throw "Expected recovery refusal for mask $mask. See $log."
                }
                foreach ($path in @($registry, $python, $uninstaller, $shortcuts, (Join-Path $app 'python\pythonw.exe'))) {
                    if (!(Test-Path -LiteralPath $path)) { throw "Blocked uninstall removed $path." }
                }
                Get-ScheduledTask -TaskName $signInTask -ErrorAction Stop | Out-Null
                if ($ExerciseAdapters) {
                    Get-Service -Name VrmDisplayAdapters -ErrorAction Stop | Out-Null
                    & (Join-Path $app 'bin\VrmPersistentAdapters.exe') verify-sides
                    if ($LASTEXITCODE -ne 0) { throw 'Blocked uninstall disrupted adapters.' }
                }
                Test-InstalledInventory
                foreach ($journal in $files) {
                    if ([IO.File]::ReadAllText($journal) -ne 'fixture') { throw "Changed journal $journal." }
                    Remove-Item -LiteralPath $journal
                }
            }
        } finally { Remove-Item -LiteralPath $key -Force }
    } finally { Remove-Item -LiteralPath $root -Force -Recurse }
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
    # Exercise the installed Settings backend with the previous release's shortcut.
    $link = $shell.CreateShortcut($startupLink)
    $link.TargetPath = Join-Path $app 'python\pythonw.exe'
    $link.Arguments = '-E -s -B "' + (Join-Path $app 'prototypes\webcam\workspace.py') + '"'
    $link.Save()
    $startupCheck = @'
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "prototypes/webcam"))
import windows_startup as startup
assert startup.enabled()
startup.migrate_legacy()
assert startup.enabled() and not startup.legacy_shortcut().exists()
startup.set_enabled(False)
assert not startup.enabled()
startup.set_enabled(True)
'@
    $startupCheck | & $python -IsB - $app
    if ($LASTEXITCODE -ne 0) { throw 'Installed startup migration or toggle failed.' }
    $task = Get-ScheduledTask -TaskName $signInTask
    if ($task.Principal.LogonType -ne 'Interactive' -or $task.Principal.RunLevel -ne 'Limited' -or
        $task.Triggers.Count -ne 1 -or $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -or
        $task.Triggers[0].Delay -or $task.Actions[0].Execute -ne $link.TargetPath -or
        $task.Actions[0].Arguments -ne ($link.Arguments + ' --sign-in')) { throw 'Incorrect installed sign-in task.' }
    $result.steps.sign_in = 'passed'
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
        & $helper install-service-owned
        if ($LASTEXITCODE -ne 0) { throw "Display service installation failed ($LASTEXITCODE)." }
        $service = Get-CimInstance Win32_Service -Filter "Name='VrmDisplayAdapters'"
        if (!$service -or $service.StartMode -ne 'Manual' -or $service.State -ne 'Stopped') {
            throw 'Expected an idle demand-start display service.'
        }
        # Exercise the SCM entry point without touching a device. Service starts with
        # missing session arguments must return ERROR_INVALID_PARAMETER (87).
        & sc.exe start VrmDisplayAdapters | Out-Null
        $deadline = [datetime]::UtcNow.AddSeconds(15)
        do {
            $service = Get-CimInstance Win32_Service -Filter "Name='VrmDisplayAdapters'"
            if ($service.State -eq 'Stopped' -and $service.ServiceSpecificExitCode -eq 87) { break }
            Start-Sleep -Milliseconds 150
        } while ([datetime]::UtcNow -lt $deadline)
        if ($service.State -ne 'Stopped' -or $service.ServiceSpecificExitCode -ne 87) {
            throw 'The installed service did not reject an invalid session.'
        }
        $result.steps.display_service = 'passed'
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
    Test-PendingUninstall
    $result.steps.pending_uninstall = 'passed: all seven combinations in a separate profile'
    Invoke-Setup $uninstaller (Join-Path $release 'uninstall.log')
    if (Get-ScheduledTask -TaskName $signInTask -ErrorAction SilentlyContinue) { throw 'Uninstall left the VRM sign-in task.' }
    if (Get-Service -Name VrmDisplayAdapters -ErrorAction SilentlyContinue) {
        throw 'Uninstall left the VRM display service registered.'
    }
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
