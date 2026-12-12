param(
    [string]$PackageRoot = (Join-Path $env:LOCALAPPDATA 'VRM/VirtualDrivers/25.7.23'),
    [switch]$ThreePanes
)

$ErrorActionPreference = 'Stop'
$package = Join-Path $PackageRoot 'VDD.Control.25.7.23.zip'
$control = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$driver = Join-Path $control 'SignedDrivers/x86/VDD'
$installer = Join-Path $control 'Dependencies/devcon.exe'
$inf = Join-Path $driver 'MttVDD.inf'
$catalog = Join-Path $driver 'mttvdd.cat'
$log = Join-Path $PackageRoot 'install.log'

try {
    if (!(Test-Path -LiteralPath $package)) {
        throw 'The verified Virtual Display Driver package is missing. See the G7 test instructions in README.md.'
    }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $package).Hash -ne 'a701f2272e9fcf382849b24f913c6dd07597b3b1116525f2e90182f019609154') {
        throw 'The Virtual Display Driver package checksum did not match.'
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host 'Windows will ask to approve the Virtual Display Driver installation.'
        $arguments = '-NoProfile -File "{0}" -PackageRoot "{1}"' -f $PSCommandPath, $PackageRoot
        if ($ThreePanes) { $arguments += ' -ThreePanes' }
        $process = Start-Process -FilePath "$env:SystemRoot/System32/WindowsPowerShell/v1.0/powershell.exe" -Verb RunAs -WindowStyle Hidden -ArgumentList $arguments -PassThru
        $process.WaitForExit()
        if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log }
        exit $process.ExitCode
    }

    # Copy into this process's fresh directory before verifying and extracting the same bytes.
    New-Item -ItemType Directory -Path $control | Out-Null
    $localArchive = Join-Path $control 'verified.zip'
    Copy-Item -LiteralPath $package -Destination $localArchive
    if ((Get-FileHash -LiteralPath $localArchive).Hash -ne 'a701f2272e9fcf382849b24f913c6dd07597b3b1116525f2e90182f019609154') { throw 'Driver archive changed.' }
    # Setup uses only DevCon and the x86 VDD package from this pinned archive.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($localArchive)
    try {
        foreach ($fileName in @('Dependencies/devcon.exe', 'SignedDrivers/x86/VDD/mttvdd.cat',
                'SignedDrivers/x86/VDD/MttVDD.dll', 'SignedDrivers/x86/VDD/MttVDD.inf',
                'SignedDrivers/x86/VDD/vdd_settings.xml')) {
            $entry = $archive.GetEntry($fileName)
            if ($null -eq $entry) { throw "Driver archive is missing $fileName." }
            $destination = Join-Path $control $fileName
            $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination))
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destination)
        }
    } finally {
        $archive.Dispose()
    }
    foreach ($file in @($installer, $catalog)) {
        if ((Get-AuthenticodeSignature -LiteralPath $file).Status -ne 'Valid') {
            throw "Windows could not validate the signature of $file."
        }
    }

    "VRM virtual-display setup at $(Get-Date -Format o)" | Set-Content -LiteralPath $log -Encoding UTF8
    $configRoot = 'C:/VirtualDisplayDriver'
    $config = Join-Path $configRoot 'vdd_settings.xml'
    $isNewConfig = !(Test-Path -LiteralPath $config)
    if ($isNewConfig) {
        $xml = [xml](Get-Content -Raw -LiteralPath (Join-Path $driver 'vdd_settings.xml'))
        $xml.vdd_settings.monitors.count = '2'
        # The driver's default selects the available GPU.
        $resolutions = $xml.vdd_settings.resolutions
        $center = $resolutions.SelectSingleNode("resolution[width='1920' and height='1080']")
        $center.refresh_rate = '60'
        $null = $resolutions.PrependChild($center)
        $side = $xml.CreateElement('resolution')
        $side.InnerXml = '<width>944</width><height>1080</height><refresh_rate>60</refresh_rate>'
        $null = $resolutions.AppendChild($side)
    } else {
        $xml = [xml](Get-Content -Raw -LiteralPath $config)
        "Using existing display configuration at $config." | Add-Content -LiteralPath $log
    }

    $resolutions = $xml.vdd_settings.resolutions
    $profileChanged = $false
    $threePaneChanged = $false
    if ($ThreePanes) {
        if ($xml.vdd_settings.monitors.count -ne '3') {
            $xml.vdd_settings.monitors.count = '3'
            $threePaneChanged = $true
        }
        if (!$resolutions.SelectSingleNode("resolution[width='448' and height='800' and refresh_rate='60']")) {
            $side = $xml.CreateElement('resolution')
            $side.InnerXml = '<width>448</width><height>800</height><refresh_rate>60</refresh_rate>'
            $null = $resolutions.AppendChild($side)
            $threePaneChanged = $true
        }
    }
    $addedModes = @()
    $workspaceModes = @(
        @(1024, 1024), @(1080, 1080), @(1440, 1440),
        @(2560, 1080), @(3440, 1440), @(3840, 1600), @(5120, 2160),
        @(3840, 1080), @(5120, 1440), @(7680, 2160)
    )
    foreach ($mode in $workspaceModes) {
        $width, $height = $mode
        if (!$resolutions.SelectSingleNode("resolution[width='$width' and height='$height' and refresh_rate='60']")) {
            $entry = $xml.CreateElement('resolution')
            $entry.InnerXml = "<width>$width</width><height>$height</height><refresh_rate>60</refresh_rate>"
            $null = $resolutions.AppendChild($entry)
            $addedModes += "${width}x${height}"
        }
    }
    $profileChanged = $isNewConfig -or $threePaneChanged -or $addedModes.Count -gt 0
    if ($profileChanged) {
        if ($isNewConfig) {
            $null = New-Item -ItemType Directory -Force -Path $configRoot
        } else {
            $backupName = if ($threePaneChanged) { 'vdd_settings.before-three-panes.xml' } else { 'vdd_settings.before-workspace-modes.xml' }
            $backup = Join-Path $configRoot $backupName
            if (!(Test-Path -LiteralPath $backup)) { Copy-Item -LiteralPath $config -Destination $backup }
        }
        $xml.Save($config)
        if ($isNewConfig) { "Created $config." | Add-Content -LiteralPath $log }
        if ($threePaneChanged) { 'Configured three virtual outputs and a native 448x800 side mode.' | Add-Content -LiteralPath $log }
        if ($addedModes.Count) { "Configured 60 Hz modes: $($addedModes -join ', ')." | Add-Content -LiteralPath $log }
    }

    $existing = Get-PnpDevice -Class Display -PresentOnly | Where-Object {
        $ids = Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_HardwareIds' -ErrorAction SilentlyContinue
        $ids.Data -contains 'Root\MttVDD'
    }
    if ($existing) {
        if (@($existing | Where-Object Status -ne 'OK').Count) {
            throw 'A Virtual Display Driver device exists but Windows reports a problem. See Device Manager.'
        }
        if ($profileChanged -or ($ThreePanes -and @(Get-PnpDevice -Class Monitor -PresentOnly | Where-Object InstanceId -Like 'DISPLAY\MTT1337\*').Count -lt 3)) {
            $needsRestart = $false
            foreach ($adapter in $existing) {
                & "$env:SystemRoot/System32/pnputil.exe" /restart-device $adapter.InstanceId 2>&1 | Out-File -LiteralPath $log -Append -Encoding UTF8
                if ($LASTEXITCODE -eq 3010) { $needsRestart = $true }
                elseif ($LASTEXITCODE -ne 0) { throw "Windows could not restart $($adapter.InstanceId). PnPUtil returned $LASTEXITCODE." }
            }
            if ($needsRestart) { exit 3010 }
        }
        'Windows already has an active Virtual Display Driver adapter.' | Add-Content -LiteralPath $log
        exit 0
    }

    & "$env:SystemRoot/System32/pnputil.exe" /add-driver $inf 2>&1 | Out-File -LiteralPath $log -Append -Encoding UTF8
    if ($LASTEXITCODE -notin 0, 3010) { throw "Windows could not stage the driver. PnPUtil returned $LASTEXITCODE." }
    & $installer install $inf 'Root\MttVDD' 2>&1 | Out-File -LiteralPath $log -Append -Encoding UTF8
    if ($LASTEXITCODE -eq 1) {
        'The driver was installed. Windows requested a restart.' | Add-Content -LiteralPath $log
        exit 3010
    }
    if ($LASTEXITCODE -ne 0) { throw "DevCon returned $LASTEXITCODE." }
    'Windows installed the Virtual Display Driver.' | Add-Content -LiteralPath $log
    exit 0
} catch {
    $message = $_.Exception.Message
    if (Test-Path -LiteralPath $log) { Add-Content -LiteralPath $log -Value $message }
    Write-Error -ErrorAction Continue $message
    exit 1
} finally {
    if (Test-Path -LiteralPath $control) {
        $resolved = (Resolve-Path -LiteralPath $control).Path
        if ([IO.Path]::GetDirectoryName($resolved) -eq [IO.Path]::GetTempPath().TrimEnd([IO.Path]::DirectorySeparatorChar)) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
