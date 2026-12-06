# One frozen plan, calibration acquisition, fitting, held-out acquisition and report.
[CmdletBinding()]
param(
    [ValidateSet("digits", "llm")]
    [string]$Profile = "digits",
    [string]$ModelPath = "",
    [string]$OutputPath = "",
    [string]$VenvPath = ".venv-rtx4090",
    [string]$NvmlDevice = "0",
    [ValidateRange(0, 100)]
    [int]$CudaDevice = 0,
    [ValidateRange(2, 1000)]
    [int]$Repeats = 5,
    [ValidateRange(2, 1000)]
    [int]$CalibrationRepeats = 3,
    [ValidateRange(30, 86400)]
    [double]$MinWindowSeconds = 30,
    [ValidateRange(0, 2147483647)]
    [int]$Seed = 1729,
    [Nullable[double]]$HostClockUncertaintySeconds = $null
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

$PreviousCublas = [Environment]::GetEnvironmentVariable("CUBLAS_WORKSPACE_CONFIG", "Process")
$PreviousHashSeed = [Environment]::GetEnvironmentVariable("PYTHONHASHSEED", "Process")
Push-Location $RepositoryRoot
try {
    if (-not [System.IO.Path]::IsPathRooted($VenvPath)) {
        $VenvPath = Join-Path $RepositoryRoot $VenvPath
    }
    $Python = Join-Path $VenvPath "Scripts/python.exe"
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "Python environment is missing. Run Setup-RTX4090.ps1 first."
    }
    if ($Profile -eq "llm") {
        if ([string]::IsNullOrWhiteSpace($ModelPath)) {
            throw "LLM mode requires -ModelPath from the separate prepare-model command."
        }
        $ModelPath = (Resolve-Path -LiteralPath $ModelPath).Path
    }
    if ([string]::IsNullOrWhiteSpace($OutputPath)) {
        $OutputPath = Join-Path "outputs" ("rtx4090-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    }
    if (-not [System.IO.Path]::IsPathRooted($OutputPath)) {
        $OutputPath = Join-Path $RepositoryRoot $OutputPath
    }
    if (Test-Path -LiteralPath $OutputPath) {
        throw "Output already exists; choose a fresh -OutputPath to preserve prior evidence: $OutputPath"
    }
    New-Item -ItemType Directory -Path $OutputPath | Out-Null
    $env:CUBLAS_WORKSPACE_CONFIG = ":4096:8"
    $env:PYTHONHASHSEED = [string]$Seed
    $Module = @("-m", "datacenter_simulator.workstation_benchmark")
    $DeviceArguments = @("--nvml-device", $NvmlDevice, "--cuda-device", [string]$CudaDevice)
    $RunArguments = $DeviceArguments
    if ($null -ne $HostClockUncertaintySeconds) {
        $ClockBound = [double]$HostClockUncertaintySeconds
        if ([double]::IsNaN($ClockBound) -or [double]::IsInfinity($ClockBound) -or $ClockBound -lt 0) {
            throw "Host clock uncertainty must be a finite nonnegative bound established from clock evidence."
        }
        $RunArguments += @(
            "--host-clock-uncertainty-s",
            $ClockBound.ToString([Globalization.CultureInfo]::InvariantCulture)
        )
    }
    $PlanPath = Join-Path $OutputPath "plan.json"
    $CalibrationPath = Join-Path $OutputPath "calibration"
    $ValidationPath = Join-Path $OutputPath "validation"
    $FrozenModelPath = Join-Path $OutputPath "calibration-model.json"

    Invoke-Checked $Python ($Module + @(
        "preflight", "--output", (Join-Path $OutputPath "preflight.json")
    ) + $DeviceArguments)
    $PlanArguments = $Module + @(
        "plan", "--profile", $Profile, "--output", $PlanPath,
        "--repeats", [string]$Repeats,
        "--calibration-repeats", [string]$CalibrationRepeats,
        "--min-window-s", $MinWindowSeconds.ToString([Globalization.CultureInfo]::InvariantCulture),
        "--seed", [string]$Seed
    )
    if ($Profile -eq "llm") {
        $PlanArguments += @("--model", $ModelPath)
    }
    Invoke-Checked $Python $PlanArguments
    Invoke-Checked $Python ($Module + @(
        "run", "--plan", $PlanPath, "--phase", "calibration", "--output", $CalibrationPath
    ) + $RunArguments)
    Invoke-Checked $Python ($Module + @(
        "fit", "--results", (Join-Path $CalibrationPath "results.json"),
        "--output", $FrozenModelPath
    ))
    Invoke-Checked $Python ($Module + @(
        "run", "--plan", $PlanPath, "--phase", "validation", "--output", $ValidationPath,
        "--calibration-model", $FrozenModelPath
    ) + $RunArguments)
    Invoke-Checked $Python ($Module + @(
        "validate", "--results", (Join-Path $ValidationPath "results.json"),
        "--model", $FrozenModelPath, "--output", (Join-Path $OutputPath "validation-report")
    ))
    Write-Host "Campaign complete: $OutputPath"
    Write-Host "The report describes NVML telemetry validation. Independent hardware-meter evidence is separate."
}
finally {
    [Environment]::SetEnvironmentVariable("CUBLAS_WORKSPACE_CONFIG", $PreviousCublas, "Process")
    [Environment]::SetEnvironmentVariable("PYTHONHASHSEED", $PreviousHashSeed, "Process")
    Pop-Location
}
