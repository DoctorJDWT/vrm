param(
    [switch]$Demo,
    [switch]$PhysicalMirrors,
    [switch]$ThreePanes,
    [switch]$Split,
    [ValidateRange(0, 3600)]
    [int]$Seconds = 0
)

$ErrorActionPreference = 'Stop'
$project = Join-Path $PSScriptRoot 'Vrm.csproj'
$app = Join-Path $PSScriptRoot 'bin/Release/net10.0-windows10.0.26100.0/Vrm.exe'
& dotnet build $project -c Release
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$screens = @(& $app --list)
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

function Get-ScreenIds([string]$Name, [int]$Width, [int]$Height, [int]$Count = 1) {
    $pattern = '^([0-9]+)\s+.*\s' + [regex]::Escape($Name) + '\s+desktop \{X=(-?[0-9]+),.*Width=' + $Width + ',Height=' + $Height + '\}'
    $displays = @($screens | ForEach-Object {
        if ($_ -match $pattern) { [pscustomobject]@{ Id = $Matches[1]; X = [int]$Matches[2] } }
    })
    if ($displays.Count -ne $Count) {
        $screens | Write-Host
        throw "Expected $Count $Name display(s) with a ${Width}x${Height} desktop. See the G7 test instructions in README.md."
    }
    return ($displays | Sort-Object X, Id).Id
}

$output = Get-ScreenIds 'Odyssey G7' 3840 2160
if ($PhysicalMirrors -and ($ThreePanes -or $Split)) { throw 'Choose either -PhysicalMirrors or a virtual display mode.' }
if ($PhysicalMirrors) {
    $sides = @(Get-ScreenIds 'LS24D60xU' 1440 2560 -Count 2)
    $appArguments = @('--output', $output, '--mirror-desktop', '--side', $sides[0], '--right-side', $sides[1])
    Write-Host "Mirroring the G7 desktop in the center and physical displays $($sides -join ' and ') on the right."
} elseif ($ThreePanes -or $Split) {
    $center = Get-ScreenIds 'VDD by MTT' 1920 1080
    if (@($screens -match 'VDD by MTT\s+desktop .*Width=1080,Height=1920').Count -eq 2) {
        $sides = @(Get-ScreenIds 'VDD by MTT' 1080 1920 -Count 2)
    } else {
        $sides = @(Get-ScreenIds 'VDD by MTT' 448 800 -Count 2)
    }
    $appArguments = @('--output', $output, '--source', $center, '--side', $sides[0], '--right-side', $sides[1])
    if ($Split) {
        $appArguments += '--split'
    } else {
        $appArguments += @('--size', '1920x1080')
    }
    Write-Host "Projecting virtual center $center and virtual sides $($sides -join ' and ') onto the G7."
} else {
    $center = Get-ScreenIds 'VDD by MTT' 1920 1080
    if ($screens -match 'VDD by MTT\s+desktop .*Width=944,Height=1080') {
        $side = Get-ScreenIds 'VDD by MTT' 944 1080
    } elseif (@($screens -match 'VDD by MTT\s+desktop .*Width=1080,Height=1920').Count -eq 2) {
        $side = @(Get-ScreenIds 'VDD by MTT' 1080 1920 -Count 2)[0]
        # The two-pane view uses a native crop for the portrait source.
    } else {
        $side = @(Get-ScreenIds 'VDD by MTT' 448 800 -Count 2)[0]
    }
    $appArguments = @('--output', $output, '--source', $center, '--side', $side, '--size', '1920x1080')
    Write-Host "Projecting virtual displays $center and $side onto Odyssey G7 display $output."
}
if ($Demo) {
    $appArguments += '--demo'
    if (!$PSBoundParameters.ContainsKey('Seconds')) { $Seconds = 12 }
}
if ($Seconds -gt 0) { $appArguments += @('--seconds', "$Seconds") }

& $app @appArguments
exit $LASTEXITCODE
