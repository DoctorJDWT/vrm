$ErrorActionPreference = 'Stop'
$exe = Join-Path ([System.IO.Path]::GetTempPath()) ("vrm-adapter-test-" + [guid]::NewGuid() + ".exe")
try {
    & uv run --isolated --with ziglang==0.15.2 python -m ziglang cc (Join-Path $PSScriptRoot 'test_persistent_adapters.c') -O2 -lcfgmgr32 -o $exe
    if ($LASTEXITCODE) { throw 'Native adapter test build failed.' }
    & $exe
    if ($LASTEXITCODE) { throw "Native adapter tests failed ($LASTEXITCODE)." }
} finally {
    Remove-Item -LiteralPath $exe -ErrorAction SilentlyContinue
}
