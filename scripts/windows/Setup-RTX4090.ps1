# Windows PowerShell 5.1 or PowerShell 7; run from an extracted source checkout.
[CmdletBinding()]
param(
    [string]$VenvPath = ".venv-rtx4090",
    [string]$PythonLauncher = "py"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $Executable $($Arguments -join ' ')"
    }
}

Push-Location $RepositoryRoot
try {
    if (-not [System.IO.Path]::IsPathRooted($VenvPath)) {
        $VenvPath = Join-Path $RepositoryRoot $VenvPath
    }
    $Python = Join-Path $VenvPath "Scripts/python.exe"
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        if (Test-Path -LiteralPath $VenvPath) {
            throw "The virtual environment path already exists without Scripts/python.exe: $VenvPath"
        }
        Invoke-Checked $PythonLauncher @("-3.11", "-m", "venv", $VenvPath)
    }
    Invoke-Checked $Python @(
        "-c",
        "import sys, struct; assert sys.version_info[:2] == (3, 11), 'This kit targets Python 3.11'; assert struct.calcsize('P') == 8, '64-bit Python is required'; assert sys.prefix != sys.base_prefix, 'Use an isolated virtual environment'"
    )
    # Install the CUDA-enabled wheel explicitly; no CUDA Toolkit is needed for it.
    Invoke-Checked $Python @(
        "-m", "pip", "install", "torch==2.9.1+cu128",
        "--index-url", "https://download.pytorch.org/whl/cu128"
    )
    Invoke-Checked $Python @("-m", "pip", "install", "-e", ".[dev,docs,windows-benchmark]")
    Invoke-Checked $Python @("-m", "pip", "check")
    Invoke-Checked $Python @("-m", "datacenter_simulator.workstation_benchmark", "--help")
    Write-Host "Environment ready: $Python"
    Write-Host "Next: .\scripts\windows\Invoke-RTX4090Benchmark.ps1 -Profile digits"
    Write-Host "Setup installs software only; preflight verifies the local GPU before collection."
}
finally {
    Pop-Location
}
