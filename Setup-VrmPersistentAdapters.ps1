param([switch]$Remove, [switch]$Disconnect, [switch]$BuildOnly)
$ErrorActionPreference = 'Stop'
$helper = Join-Path $PSScriptRoot 'bin/VrmPersistentAdapters.exe'
$source = Join-Path $PSScriptRoot 'prototypes/adapter/PersistentAdapters.c'
if (!(Test-Path -LiteralPath $helper) -or (Get-Item $source).LastWriteTimeUtc -gt (Get-Item $helper).LastWriteTimeUtc) {
    New-Item -ItemType Directory -Force (Split-Path $helper) | Out-Null
    & uv run --isolated --with ziglang==0.15.2 python -m ziglang cc $source -O2 -lsetupapi -lcfgmgr32 -o $helper
    if ($LASTEXITCODE) { throw 'Could not build the persistent adapter setup helper.' }
}
if ($BuildOnly) { exit 0 }
$action = if ($Remove) { 'remove' } elseif ($Disconnect) { 'disconnect-legacy' } else { 'install' }
$python = Join-Path $PSScriptRoot 'bin/webcam/venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python)) { $python = 'python' }
& $python -Bu (Join-Path $PSScriptRoot 'prototypes/webcam/persistent_setup.py') $action
exit $LASTEXITCODE
