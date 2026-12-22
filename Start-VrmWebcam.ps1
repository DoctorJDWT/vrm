param(
    [int]$Camera = 0,
    [double]$ScreenWidth = 0.70,
    [switch]$Windowed,
    [switch]$LiveApp,
    [switch]$Desktops,
    [switch]$IsolatedAdapters,
    [switch]$PersistentAdapters,
    [switch]$VerifyRefresh,
    [switch]$CenterOnly,
    [switch]$Windows,
    [switch]$WindowMode,
    [switch]$HybridMode,
    [switch]$PrepareMonitor,
    [switch]$SignIn
)

$ErrorActionPreference = 'Stop'
$modelHash = '8F2383E4DD3CFBB4553EA8718107FC0423210DC964F9F4280604804ED2552FA4'
$modelDir = Join-Path $PSScriptRoot 'bin/webcam'
$python = Join-Path $modelDir 'venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    $python = 'python'
}
if (!$PrepareMonitor -and ($WindowMode -or $HybridMode -or $PersistentAdapters) -and !$VerifyRefresh -and !$CenterOnly -and !$IsolatedAdapters) {
    $env:VRM_PREPARE_MONITOR = $PSCommandPath
    $options = @('--persistent-adapters', '--camera', $Camera, '--screen-width', $ScreenWidth.ToString([Globalization.CultureInfo]::InvariantCulture))
    if ($SignIn) { $options += '--sign-in' }
    if ($HybridMode) { $options += '--hybrid-mode' }
    elseif ($WindowMode) { $options += '--window-mode' }
    elseif ($Desktops) { $options += '--monitor-mode' }
    & $python -Bu (Join-Path $PSScriptRoot 'prototypes/webcam/desktop_session.py') @options
    exit $LASTEXITCODE
}
$model = Join-Path $modelDir 'face_detection_yunet_2023mar.onnx'
if (!(Test-Path -LiteralPath $model)) {
    New-Item -ItemType Directory -Path $modelDir -Force | Out-Null
    $download = "$model.download"
    try {
        $uri = 'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx'
        Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $download
        if ((Get-FileHash -LiteralPath $download).Hash -ne $modelHash) { throw 'YuNet model checksum differs from the expected file.' }
        Move-Item -LiteralPath $download -Destination $model
    } finally {
        if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download }
    }
}
if ((Get-FileHash -LiteralPath $model).Hash -ne $modelHash) { throw 'YuNet model checksum differs from the expected file.' }
if ($PrepareMonitor) {
    & "$env:SystemRoot/System32/WindowsPowerShell/v1.0/powershell.exe" -NoProfile -File (Join-Path $PSScriptRoot 'Setup-VrmPersistentAdapters.ps1') -BuildOnly
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    & dotnet build (Join-Path $PSScriptRoot 'Vrm.csproj') -c Release
    exit $LASTEXITCODE
}
$script = Join-Path $PSScriptRoot 'prototypes/webcam/preview.py'
$arguments = @($script, '--camera', $Camera, '--screen-width', $ScreenWidth.ToString([Globalization.CultureInfo]::InvariantCulture))
if ($Windowed) { $arguments += '--windowed' }
if ($Desktops -or $IsolatedAdapters -or $PersistentAdapters -or $VerifyRefresh -or $CenterOnly) {
    if ($Desktops) { $arguments += '--monitor-mode' }
    if ($PersistentAdapters) { $arguments += '--persistent-adapters' }
    if ($CenterOnly) {
        if ($IsolatedAdapters) { throw 'A center-only test uses the installed adapter directly.' }
        $arguments += '--center-only'
    }
    if ($IsolatedAdapters) {
        $helper = Join-Path $PSScriptRoot 'bin/VrmTemporaryAdapters.exe'
        $source = Join-Path $PSScriptRoot 'prototypes/adapter/TemporaryAdapters.c'
        if (!(Test-Path -LiteralPath $helper) -or (Get-Item $source).LastWriteTimeUtc -gt (Get-Item $helper).LastWriteTimeUtc) {
            & uv run --isolated --with ziglang==0.15.2 python -m ziglang cc $source -O2 -o $helper
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
        $arguments += '--isolated-adapters'
    }
    & dotnet build (Join-Path $PSScriptRoot "Vrm.csproj") -c Release
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if ($PersistentAdapters -and !$IsolatedAdapters) {
        $env:VRM_PREPARE_MONITOR = $PSCommandPath
    }
    if ($VerifyRefresh) {
        & dotnet build (Join-Path $PSScriptRoot 'benchmarks/desktop/DesktopMotion.csproj') -c Release
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $arguments += '--verify-refresh'
    }
    $session = Join-Path $PSScriptRoot "prototypes/webcam/desktop_session.py"
    & $python -Bu $session @($arguments | Select-Object -Skip 1)
    exit $LASTEXITCODE
}
if ($LiveApp -or $Windows) {
    $capturePackages = Join-Path $modelDir 'python'
    if (!(Test-Path -LiteralPath (Join-Path $capturePackages 'windows_capture'))) {
        & $python -m pip install --only-binary=:all: --no-deps --target $capturePackages windows-capture==2.0.1
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    if (!(Test-Path -LiteralPath (Join-Path $capturePackages 'pygame')) -or
        !(Test-Path -LiteralPath (Join-Path $capturePackages 'moderngl'))) {
        & $python -m pip install --only-binary=:all: --target $capturePackages pygame-ce==2.5.7 moderngl==5.12.0 glcontext==3.1.0
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    $project = Join-Path $PSScriptRoot 'Vrm.csproj'
    & dotnet build $project -c Release
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if ($Windows) { $arguments += '--pick-windows' } else { $arguments += '--live-app' }
}
& $python -B @arguments
exit $LASTEXITCODE
