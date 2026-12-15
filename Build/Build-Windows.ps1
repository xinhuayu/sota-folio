[CmdletBinding()]
param(
    [ValidateSet('Run', 'Check', 'Portable')]
    [string]$Target = 'Run',
    [string]$Python,
    [string]$Cargo = 'cargo',
    [string]$PortableZip,
    [string]$SourceZip
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

if (-not [Environment]::Is64BitOperatingSystem -or $env:OS -ne 'Windows_NT') {
    throw 'Sota Folio builds require 64-bit Windows.'
}

$pythonArgs = @()
if (-not $Python) {
    if ($Target -eq 'Portable' -and (Test-Path -LiteralPath (Join-Path $root 'runtime\python.exe'))) {
        $Python = Join-Path $root 'runtime\python.exe'
    } elseif (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $Python = 'py.exe'
        $pythonArgs = @('-3.12')
    } else {
        $Python = 'python.exe'
    }
}

if (-not (Get-Command $Python -ErrorAction SilentlyContinue)) {
    throw 'Install 64-bit Python 3.12 with Tcl/Tk, or pass its executable with -Python.'
}

function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments, [string]$Operation)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Operation failed (exit code $LASTEXITCODE)."
    }
}

if ($Target -eq 'Portable') {
    if (-not $PortableZip -or -not $SourceZip) {
        throw 'Pass the previous portable and corresponding-source ZIPs with -PortableZip and -SourceZip.'
    }
    $PortableZip = (Resolve-Path -LiteralPath $PortableZip).Path
    $SourceZip = (Resolve-Path -LiteralPath $SourceZip).Path
}

Push-Location -LiteralPath $root
try {
    $verifyPython = "import platform, struct, sys; assert sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8 and platform.machine().upper() == 'AMD64', '64-bit x86 Python 3.12 is required'"
    Invoke-Checked $Python ($pythonArgs + @('-c', $verifyPython)) 'Python version check'
    if ($Target -eq 'Portable') {
        Invoke-Checked $Python ($pythonArgs + @('-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'make_release.py'), $PortableZip, $SourceZip, '--cargo', $Cargo)) 'Portable release build'
    } else {
        Invoke-Checked $Python ($pythonArgs + @('-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'prepare_ocr.py'))) 'Offline OCR preparation'
        $verifyTcl = "import tkinter; print(tkinter.Tcl().eval('info patchlevel'))"
        Invoke-Checked $Python ($pythonArgs + @('-c', $verifyTcl)) 'Tcl/Tk initialization'
        $venvPython = Join-Path $root '.venv\Scripts\python.exe'
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            Invoke-Checked $Python ($pythonArgs + @('-m', 'venv', '.venv')) 'Virtual environment setup'
        }
        Invoke-Checked $venvPython @('-m', 'pip', 'install', '--only-binary=:all:', '-r', 'requirements.txt') 'Python dependency installation'
        $nativeArgs = @{ Cargo = $Cargo }
        if (Test-Path -LiteralPath 'Source\boko\vendor' -PathType Container) {
            $nativeArgs.Offline = $true
        }
        & (Join-Path $PSScriptRoot 'Prepare-Windows.ps1') @nativeArgs

        if ($Target -eq 'Check') {
            Invoke-Checked $venvPython @('-B', '-X', 'utf8', 'Build/build.py', 'check') 'Windows build checks'
        } else {
            Invoke-Checked $venvPython @('-B', '-X', 'utf8', '-m', 'sota_folio') 'Sota Folio'
        }
    }
} finally {
    Pop-Location
}
