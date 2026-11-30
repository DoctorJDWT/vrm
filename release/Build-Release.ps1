[CmdletBinding(DefaultParameterSetName='Publisher')]
param(
    [Parameter(Mandatory, ParameterSetName='Test')][switch]$TestSigning,
    [Parameter(Mandatory, ParameterSetName='Publisher')][ValidatePattern('^[A-Fa-f0-9]{40}$')][string]$CertificateThumbprint,
    [string]$SignTool,
    [string]$BuildPython
)
$ErrorActionPreference = 'Stop'
if (!$SignTool) {
    $sdkTools = @((Join-Path "${env:ProgramFiles(x86)}" 'Windows Kits/10/bin'), (Join-Path $env:USERPROFILE '.nuget/packages/microsoft.windows.sdk.buildtools'))
    $SignTool = Get-ChildItem -Path $sdkTools -Filter signtool.exe -Recurse -ErrorAction SilentlyContinue |
        Where-Object DirectoryName -Like '*\x64' | Sort-Object FullName -Descending |
        Select-Object -First 1 -ExpandProperty FullName
}
if (!$SignTool) { throw 'Install the x64 Windows SDK signing tools or pass -SignTool.' }
$argsForBuild = @((Join-Path $PSScriptRoot 'build.py'), '--signtool', $SignTool)
try {
    if ($TestSigning) {
        $testCertificate = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=VRM Local Test Only' -CertStoreLocation Cert:\CurrentUser\My -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddDays(30)
        $CertificateThumbprint = $testCertificate.Thumbprint
        $argsForBuild += '--test'
    }
    if ($BuildPython) {
        $launcher = (Get-Command $BuildPython -CommandType Application -ErrorAction Stop).Source
    } else {
        $launcher = (Get-Command py -CommandType Application -ErrorAction Stop).Source
        $argsForBuild = @('-3.12') + $argsForBuild
    }
    try {
        # Windows PowerShell represents redirected native stderr as error records.
        $ErrorActionPreference = 'Continue'
        & $launcher @argsForBuild --thumbprint $CertificateThumbprint
        $buildExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = 'Stop'
    }
    if ($buildExit) { throw "Release build failed ($buildExit)." }
} finally {
    if ($testCertificate) { Remove-Item -LiteralPath "Cert:\CurrentUser\My\$($testCertificate.Thumbprint)" -DeleteKey }
}
