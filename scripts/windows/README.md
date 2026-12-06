# RTX 4090 Windows benchmark kit

Run these commands **on the workstation**, from the delivered source directory. No RTX 4090 readings are bundled. The gallery and offline demonstration use clearly identified synthetic fixtures.

The kit uses native Windows, Python 3.11, PyTorch CUDA 12.8 wheels, the existing GPU Lab NVML collector, and PR #60's measurement validation interfaces. It does not need Zeus, WSL, administrator privileges for collection, or a separately installed CUDA Toolkit. A compatible NVIDIA driver is required and is checked locally. Scripts do not change driver settings, power limits, clocks, fans or execution policy.

## 1. Install

Extract the delivered source to `C:\work\datacenter-simulator`, open PowerShell and run:

```powershell
Set-Location 'C:\work\datacenter-simulator'
py -0p
nvidia-smi -L
.\scripts\windows\Setup-RTX4090.ps1
```

The script creates `.venv-rtx4090`, explicitly installs `torch==2.9.1+cu128` from PyTorch's CUDA 12.8 wheel index, installs the kit dependencies, and checks dependency consistency. Keep the environment separate from existing inference services.

If execution policy prevents scripts, use the direct Python commands in [the complete guide](../../docs/user_guide/windows_gpu_benchmark.rst). Do not weaken an organizational policy to run the kit.

## 2. Check the software workflow

```powershell
$Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
& $Python -m datacenter_simulator.workstation_benchmark offline-demo `
    --output .\outputs\rtx4090-synthetic-demo
if ($LASTEXITCODE -ne 0) { throw 'Offline demonstration failed' }
& $Python -m pytest tests/test_windows_benchmark.py tests/test_workstation_validation.py -q
if ($LASTEXITCODE -ne 0) { throw 'Focused tests failed' }
```

This verifies the accounting and evidence workflow with synthetic data. It does not measure the GPU or test electrical accuracy.

## 3. Collect the first real campaign

Close competing GPU compute workloads. Keep the Windows power plan, monitor state, cooling and room conditions consistent. Record actual operating conditions and any unknowns in `lab-notes.txt` alongside the campaign.

```powershell
.\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
    -Profile digits `
    -OutputPath .\outputs\rtx4090-digits-01
```

The script runs preflight, creates the complete plan, collects calibration windows, fits and freezes the model, then collects and validates the held-out windows. Every native command's exit code is checked. Existing output directories are rejected so prior evidence is preserved.

Default digits cases use batches of 128 and 450, FP32 inference, the existing fixed digits split/weights and CPU output reference. The 128-record case repeats the first 128 held-out records; the 450-record case repeats the full held-out set. Each input subset is fixed and hashed, and the cases remain separate. Defaults are **3 calibration + 5 validation repetitions per case**, with at least **30 seconds per measurement window**, five seconds of warm-up and two seconds of cooldown. Digits therefore has at least eight minutes of measured acquisition plus overhead. Completed batches may extend a window beyond its minimum duration.

```powershell
# Longer acquisition, with a new output directory.
.\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
    -Profile digits -MinWindowSeconds 60 -Repeats 10 -CalibrationRepeats 5 `
    -OutputPath .\outputs\rtx4090-digits-02
```

For multiple GPUs, `-NvmlDevice` accepts the physical NVML index or full GPU UUID; `-CudaDevice` selects the CUDA-visible index. The kit verifies that they identify the same physical GPU. Windows process reporting may be incomplete, and NVML energy includes all activity on that board.

## 4. Run controlled language-model inference

Prepare the model once, outside measurement:

```powershell
$Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
& $Python -m datacenter_simulator.workstation_benchmark prepare-model `
    --model-id Qwen/Qwen2.5-0.5B-Instruct `
    --output .\models\qwen2.5-0.5b-instruct
if ($LASTEXITCODE -ne 0) { throw 'Model preparation failed' }

.\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
    -Profile llm -ModelPath .\models\qwen2.5-0.5b-instruct `
    -OutputPath .\outputs\rtx4090-llm-01
```

Preparation records the immutable Hub commit and file hashes. Supply that recorded full commit with `prepare-model --revision` to reproduce it later. Timed runs verify the local files, perform no model download and do not execute remote model code.

The LLM cases fix FP16, greedy decoding and token lengths:

| Case | Batch | Input tokens per sequence | Generated tokens per sequence |
|---|---:|---:|---:|
| `llm-b1-i128-o32` | 1 | 128 | 32 |
| `llm-b2-i128-o32` | 2 | 128 | 32 |
| `llm-b1-i512-o64` | 1 | 512 | 64 |

Each completed sequence must have the expected token length and match its precomputed token reference. This establishes output repeatability, not semantic answer quality. The existing workstation's 27B quantized model is not silently reused; that runtime would need its own validated adapter. The default LLM campaign has 24 windows, or at least 12 minutes of measurement plus overhead.

## 5. Interpret the results

The main files are `plan.json`, `preflight.json`, `calibration/results.json`, `calibration-model.json`, `validation/results.json`, raw NVML CSVs with metadata sidecars, and `validation-report/validation-summary.json` with `nvml-held-out.csv` and `case-summary.csv`. The case summary includes repeat counts, mean, sample standard deviation, range, frozen prediction and residuals. Repeat spread is not instrument uncertainty; five seconds of warm-up does not establish thermal equilibrium.

- **Energy per completed task:** gross GPU-board joules divided by successfully completed, quality-accepted tasks. Different cases remain separate. Loading and warm-up are excluded; dispatch, synchronization and output verification inside the window are included.
- **NVML evidence:** prefer available cumulative-energy differences; otherwise use the declared power integration. Missing readings, counter resets and excessive gaps do not become zero energy. The RTX 4090 power getter is documented as a one-second average, so polling every 0.2 seconds does not create 0.2-second electrical resolution.
- **Held-out validation:** the model is fitted only to calibration windows and frozen before later validation acquisition. Testing against later NVML windows is internal telemetry validation. It does not independently establish NVML accuracy.
- **No best-run selection:** retain failed and incomplete windows and all repetitions. A favorable ratio from failed work is not an efficiency improvement.

## 6. Add genuine independent meter evidence

Use the full protocol and CSV schema in [the complete guide](../../docs/user_guide/windows_gpu_benchmark.rst). The [meter template](independent-meter.template.json) intentionally contains unknown values and cannot validate until actual instrument facts replace them.

For a GPU-board comparison, an independent instrument must cover the exact GPU's **all supply paths, including the PCIe slot and external connector**. A whole-workstation AC meter measures a different boundary. Its AC joules per task are reported separately; the kit never relabels a GPU-board prediction as workstation AC energy. Two applications reading NVML are not independent instruments.

Record meter model, serial, calibration dates/reference, firmware, acquisition settings, physical scope, original file SHA-256, uncertainty and clock alignment. Unknown accuracy is not zero. Import instantaneous point power, genuine interval averages, or energy counters according to their actual meaning. Interval averages require complete aligned intervals; counters require actual readings at both exact window boundaries.

Host UTC uncertainty must also be established before the campaign. Its default is unknown. For an independent-meter campaign, start the external logger and run with the actual documented bound:

```powershell
$HostClockBound = [double](Read-Host 'Documented host UTC uncertainty in seconds')
.\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
    -Profile digits -HostClockUncertaintySeconds $HostClockBound `
    -OutputPath .\outputs\rtx4090-independent-01
```

After saving genuine `meter.csv` and completing `meter-manifest.json`, validate with them:

```powershell
& $Python -m datacenter_simulator.workstation_benchmark validate `
    --results .\outputs\rtx4090-independent-01\validation\results.json `
    --model .\outputs\rtx4090-independent-01\calibration-model.json `
    --meter-manifest .\meter-evidence\meter-manifest.json `
    --output .\outputs\rtx4090-independent-01\independent-report
if ($LASTEXITCODE -ne 0) { throw 'Independent evidence validation failed' }
```

Preserve the complete campaign and original meter records. A successful software report is not equipment certification, and the synthetic gallery is never evidence of measured RTX 4090 performance.
