param(
    [string]$Cargo = 'cargo',
    [switch]$Offline
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$boko = Join-Path $root 'Source\boko'
$runtime = Join-Path $root 'runtime'
$bokoRuntime = Join-Path $runtime 'boko'
$toolchain = Get-Command $Cargo -ErrorAction Stop
$framework = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'The Windows x64 .NET Framework C# compiler is required for the Kindle USB helper.'
}

New-Item -ItemType Directory -Path $bokoRuntime -Force | Out-Null
$targetDir = Join-Path $boko 'target'
$cargoArgs = @('build', '--manifest-path', (Join-Path $boko 'Cargo.toml'), '--target-dir',
    $targetDir, '--locked', '--release', '--bin', 'boko')
if ($Offline) { $cargoArgs += '--offline' }
Push-Location -LiteralPath $boko
try {
    & $toolchain.Source @cargoArgs
    if ($LASTEXITCODE -ne 0) { throw "Boko build failed with exit code $LASTEXITCODE." }
} finally {
    Pop-Location
}

Copy-Item -LiteralPath (Join-Path $targetDir 'release\boko.exe') -Destination $bokoRuntime -Force
Copy-Item -LiteralPath (Join-Path $root 'Source\fonts\STIXTwoMath-Regular.otf') -Destination $bokoRuntime -Force
$usbHelper = Join-Path $runtime 'kindle_usb.exe'
& $compiler '/nologo' '/platform:x64' '/optimize+' "/reference:$framework\System.Web.Extensions.dll" "/out:$usbHelper" (Join-Path $PSScriptRoot 'KindleUsb.cs')
if ($LASTEXITCODE -ne 0) { throw "Kindle USB helper build failed with exit code $LASTEXITCODE." }
Write-Output 'Boko and the Kindle USB helper are ready.'
