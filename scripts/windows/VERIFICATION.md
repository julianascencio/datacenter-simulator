# Windows RTX 4090 kit: implementation verification

Verified on 6 December 2026 in a Linux environment with Python 3.12.16.
The supported workstation installation recipe targets 64-bit Windows and
Python 3.11. This verification is not a Windows or GPU benchmark run.

## Source basis

- Repository: https://github.com/julianascencio/datacenter-simulator
- PR #60: https://github.com/julianascencio/datacenter-simulator/pull/60
- Exact base commit: `cb79cdd6eabc6f8fe4c8de02f5d48e22a4fc3a7b`
- The new code uses the existing GPU Lab collector, trace representation and
  deterministic digits reference, plus PR #60's measurement contracts,
  calibration fitting, same-boundary validation and replayable campaign exports.

## Checks performed

| Check | Observed result |
|---|---|
| Full Python test suite | 555 passed, 1 skipped |
| Skip | Optional PyPSA dependency was unavailable |
| New focused tests | 62 passed, included in the full suite |
| Ruff lint | Passed |
| Ruff formatting | 202 Python files formatted correctly |
| Mypy | Passed for all 128 source modules |
| Python package build | Source distribution and wheel built successfully |
| Offline demonstration | Executed without CUDA, NVML or model downloads |
| Gallery example | Executed; two figures explicitly labeled SYNTHETIC |
| Focused Sphinx build | Passed with `-W -E -a`; generated Python/notebook downloads |
| PowerShell scripts | Static review only; native command failures checked; ASCII-safe |

The focused Sphinx harness built the new guide and gallery with stub targets for
existing-guide links. This was not a full documentation-site build. The test
environment emitted one existing third-party AnyIO/Pytest deprecation warning.

The targeted tests cover analytical counter and power integration, counter
reset/missing data/gaps, invalid experiment plans, fixed model hashes, warm-up
exclusion, completed-task accounting, retained partial traces, device identity,
phase separation, frozen-model identity and chronology, raw-evidence integrity,
independent meter boundary and uncertainty checks, per-case repeat statistics,
and disagreement between a model's stored coefficient and PR #60 calibration.

## Not executed here

- Windows PowerShell execution or Windows driver/DLL loading.
- RTX 4090 CUDA inference, native NVML acquisition or energy-counter availability.
- Download or execution of the optional language model on the workstation.
- External meter acquisition or independent electrical validation.
- Any measured throughput, watts, joules per task or accuracy claim for the workstation.

The included demo, gallery and test evidence are synthetic verification fixtures.
Every hardware result must be generated locally using the documented commands.

## Reproduce software checks

After the Windows setup script, run from the source directory:

```powershell
$Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
& $Python -m pytest tests/test_windows_benchmark.py tests/test_workstation_validation.py -q
if ($LASTEXITCODE -ne 0) { throw 'Focused tests failed' }
& $Python -m datacenter_simulator.workstation_benchmark offline-demo `
    --output .\outputs\rtx4090-synthetic-verification
if ($LASTEXITCODE -ne 0) { throw 'Synthetic verification failed' }
```

Full software checks are `python -m pytest`, `python -m ruff check .`,
`python -m ruff format --check .`, `python -m mypy src` and
`python -m build --no-isolation` in the corresponding development environment.

Use the complete source ZIP or the feature-branch checkout for the PowerShell
scripts and guide; the Python wheel alone is not the complete Windows kit.
