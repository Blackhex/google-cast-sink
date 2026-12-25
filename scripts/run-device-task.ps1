[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet("Install", "Launch")]
    [string]$Operation,

    [Parameter(Mandatory)]
    [ValidateSet("Debug", "Release")]
    [string]$Variant
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$envFile = Join-Path $repoRoot ".env"

if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
    throw "Missing $envFile. Copy .env.example to .env and set ANDROID_SERIAL."
}

$serialEntries = @(
    Get-Content -LiteralPath $envFile |
        Where-Object { $_ -match '^\s*ANDROID_SERIAL\s*=' }
)

if ($serialEntries.Count -ne 1) {
    throw "$envFile must contain exactly one ANDROID_SERIAL entry."
}

$serial = ($serialEntries[0] -split "=", 2)[1].Trim()
if (
    $serial.Length -ge 2 -and
    (($serial.StartsWith('"') -and $serial.EndsWith('"')) -or
     ($serial.StartsWith("'") -and $serial.EndsWith("'")))
) {
    $serial = $serial.Substring(1, $serial.Length - 2)
}

if ([string]::IsNullOrWhiteSpace($serial)) {
    throw "ANDROID_SERIAL is empty in $envFile."
}

& adb connect $serial | Write-Host
if ($LASTEXITCODE -ne 0) {
    throw "ADB could not connect to $serial."
}

$state = (& adb -s $serial get-state).Trim()
if ($LASTEXITCODE -ne 0 -or $state -ne "device") {
    throw "ADB target $serial is not ready (state: $state)."
}

switch ($Operation) {
    "Install" {
        $env:ANDROID_SERIAL = $serial
        Push-Location $repoRoot
        try {
            & .\gradlew.bat ":app:install$Variant" "--console=plain"
            if ($LASTEXITCODE -ne 0) {
                throw "Gradle failed to install the $Variant build on $serial."
            }
        }
        finally {
            Pop-Location
        }
    }
    "Launch" {
        & adb -s $serial shell am start -n "cz.blackhex.castreceiver/.CastActivity"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to launch the $Variant build on $serial."
        }
    }
}
