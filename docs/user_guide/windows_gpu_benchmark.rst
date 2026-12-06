Windows RTX 4090 benchmark kit
==============================

This kit runs controlled, repeated inference experiments on one physical NVIDIA
RTX 4090 in native Windows. It reuses the GPU Lab's ``NVMLCollector`` and ``GPUTrace``
and the measurement contracts from `PR #60
<https://github.com/julianascencio/datacenter-simulator/pull/60>`_. The implementation
is based on PR #60 commit ``cb79cdd6eabc6f8fe4c8de02f5d48e22a4fc3a7b``.

**No workstation access or measured RTX 4090 results are included.** Hardware
collection occurs only when you run the commands below. The
:doc:`../gallery/gpu_lab/plot_windows_benchmark` and ``offline-demo`` contain
explicitly synthetic fixtures for checking software behavior.

What the kit measures
---------------------

The unit of useful work is one completed digit classification or one completed
fixed-length text sequence whose output passes the configured reference gate.
Report each workload case separately. GPU-board energy per completed task is

.. math::

   e = \frac{E_{\mathrm{GPU,window}}}{N_{\mathrm{completed,valid}}}.

Energy is **gross** board energy during the declared window. It includes dispatch,
synchronization, output verification and other GPU activity inside that window.
Model loading, CPU training, initial transfers, reference generation, warm-up and
cooldown occur outside the measurement window. Idle energy is not subtracted.
The LLM profile additionally retains actual generated-token counts; J/token and
J/sequence answer different questions.

The existing small digits workload is a useful instrumentation baseline. The
optional local causal-language-model workload provides controlled autoregressive
inference. Neither profile measures network serving, request queuing, RAG,
concurrent tenants, training, semantic answer quality or whole-facility energy.

Prerequisites and source directory
----------------------------------

Use the delivered source directory, including ``scripts/windows`` and the PR #60
measurement modules. Extract it to a writable path such as
``C:\work\datacenter-simulator``. Running these commands against an older
``main`` checkout without this kit will not work.

The supported installation recipe uses 64-bit Python 3.11, Windows PowerShell
5.1 or PowerShell 7, and an NVIDIA driver compatible with the selected PyTorch
CUDA 12.8 wheel. The installer does not install or alter a driver, CUDA settings,
power limits, clocks, fans, Windows power plans or execution policy. The bundled
PyTorch CUDA wheel does not require a separate CUDA Toolkit installation.
Hardware capability is checked locally rather than inferred from the machine's
advertised specifications. See the primary sources below for installation and
driver guidance.

Open PowerShell and run:

.. code-block:: powershell

   Set-Location 'C:\work\datacenter-simulator'
   py -0p
   nvidia-smi -L
   .\scripts\windows\Setup-RTX4090.ps1

``Setup-RTX4090.ps1`` creates ``.venv-rtx4090``, installs the CUDA-enabled
``torch==2.9.1+cu128`` wheel from PyTorch's CUDA 12.8 index, installs the kit's declared
Windows benchmark dependencies, and runs ``pip check``. Python environments do
not need to be activated; every command invokes their interpreter explicitly.
Dependency versions are recorded again during acquisition. Internet access is
needed for installation and for an explicitly requested model download.

If local policy blocks PowerShell script execution, use these equivalent
commands under your existing policy:

.. code-block:: powershell

   py -3.11 -m venv .venv-rtx4090
   $Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
   & $Python -m pip install torch==2.9.1+cu128 --index-url https://download.pytorch.org/whl/cu128
   if ($LASTEXITCODE -ne 0) { throw 'PyTorch installation failed' }
   & $Python -m pip install -e '.[dev,docs,windows-benchmark]'
   if ($LASTEXITCODE -ne 0) { throw 'Kit installation failed' }
   & $Python -m pip check
   if ($LASTEXITCODE -ne 0) { throw 'Dependency check failed' }

Check the workflow without a GPU measurement
--------------------------------------------

The following command creates synthetic verification artifacts. It never falls
back to pretending those values are measured evidence:

.. code-block:: powershell

   $Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
   & $Python -m datacenter_simulator.workstation_benchmark offline-demo `
       --output .\outputs\rtx4090-synthetic-demo
   if ($LASTEXITCODE -ne 0) { throw 'Offline demonstration failed' }
   & $Python -m pytest tests/test_windows_benchmark.py tests/test_workstation_validation.py -q
   if ($LASTEXITCODE -ne 0) { throw 'Focused tests failed' }
   & $Python .\examples\gpu_lab\plot_windows_benchmark.py

Synthetic fixtures verify accounting, partitioning and error handling. They do
not verify Windows driver behavior, CUDA execution, electrical accuracy or
workstation performance. A Linux test run does not establish a successful
Windows run.

First real campaign: digits
---------------------------

Close competing compute workloads and pause background jobs that use the GPU.
Keep the monitor/display state, cooling, Windows power plan and room conditions
consistent. Record any remaining background activity and environmental changes
in ``lab-notes.txt`` alongside the campaign. Do not invent an ambient temperature
when it was not measured. On Windows, process enumeration may be incomplete;
NVML board energy covers every process using that board.

Run the complete workflow:

.. code-block:: powershell

   .\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
       -Profile digits `
       -OutputPath .\outputs\rtx4090-digits-01

The wrapper stops on any failing command and refuses to reuse an output
directory. It performs preflight, writes the full experiment plan, collects only
calibration windows, freezes the fitted model, then collects and validates the
held-out windows. It restores the process environment variables it changed.
Use a new output directory for each campaign; preserve failed campaigns too.

Preflight verifies CUDA availability, the RTX 4090 identity, at least 20 GiB of
reported device memory, and that CUDA and physical NVML identify the same GPU.
``-NvmlDevice`` selects the physical NVML index or
full GPU UUID; ``-CudaDevice`` selects a CUDA-visible index. These orders can
differ when ``CUDA_VISIBLE_DEVICES`` is set. Failure to establish the physical
identity is an error. Unsupported optional telemetry fields remain unavailable.

.. list-table:: Default controlled cases
   :header-rows: 1
   :widths: 23 28 49

   * - Profile / case
     - Fixed work
     - Completion and quality contract
   * - digits-b128
     - FP32 classification; batch size 128
     - First 128 records of the fixed held-out split; each valid image is a task
   * - digits-b450
     - FP32 classification; batch size 450
     - All 450 held-out records; same learned weights, precision and reference checks
   * - llm-b1-i128-o32
     - FP16; batch 1; 128 input and 32 generated tokens
     - Greedy fixed-length output; exact token-reference match for each sequence
   * - llm-b2-i128-o32
     - FP16; batch 2; 128 input and 32 generated tokens
     - Same per-sequence token budget; batching is an explicit separate case
   * - llm-b1-i512-o64
     - FP16; batch 1; 512 input and 64 generated tokens
     - Separate longer-context case; no pooling with the shorter cases

Each digits case repeats its own fixed, hashed input subset. The input subsets
differ across the two batch sizes, so this is not an experiment that isolates
batch size while holding the complete input set identical.

Defaults are three calibration repetitions and five validation repetitions per
case. Each window lasts at least 30 seconds; each whole batch is allowed to
complete, so actual duration can exceed that target. The plan declares a five
second warm-up and two second cooldown per window. Case order is shuffled within
each repetition using the recorded seed, before any measurements are observed.
All repetitions are retained. The plan contains both phase orders before the
calibration phase starts.

At these defaults, the digits profile has 16 windows: at least eight minutes of
measurement plus warm-up, cooldown, initialization and checks. The LLM profile
has 24 windows: at least 12 minutes of measurement plus those overheads. These
are planned minimum durations, not measured runtime predictions.

Longer acquisition is explicit:

.. code-block:: powershell

   .\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
       -Profile digits -MinWindowSeconds 60 -Repeats 10 -CalibrationRepeats 5 `
       -OutputPath .\outputs\rtx4090-digits-02

Warm-up duration is a protocol setting, not proof of thermal equilibrium. Review
temperature, clocks and repeat trends, and use a longer preconditioning procedure
in a separately documented protocol when the intended application needs it.

Controlled local language-model inference
-----------------------------------------

The LLM profile loads a verified local model snapshot. Downloading is a separate,
explicit preparation step. The example uses Qwen2.5-0.5B-Instruct as a manageable
initial workload; its size is not a claim that it saturates an RTX 4090.

.. code-block:: powershell

   $Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
   & $Python -m datacenter_simulator.workstation_benchmark prepare-model `
       --model-id Qwen/Qwen2.5-0.5B-Instruct `
       --output .\models\qwen2.5-0.5b-instruct
   if ($LASTEXITCODE -ne 0) { throw 'Model preparation failed' }
   .\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
       -Profile llm -ModelPath .\models\qwen2.5-0.5b-instruct `
       -OutputPath .\outputs\rtx4090-llm-01

Preparation resolves the model to an immutable full Hub commit and hashes the
downloaded files in ``model-manifest.json``. To reproduce a previously prepared
snapshot, supply its recorded 40-character commit as ``--revision`` when
preparing a new directory. ``run`` uses local files only, rejects modified or
unrecorded model files, disables remote model code and uses safetensors weights.
Keep the model's license and model-card records with the snapshot.

The profile fixes input token IDs, model bytes, FP16 precision, batch sizes,
greedy decoding, output lengths and seed. Reference tokens are produced outside
the measured windows. A completed sequence must have the expected token length
and reproduce that reference. This gate establishes computational repeatability
at the declared configuration. It is not a factuality, usefulness, language
quality or benchmark-accuracy score.

Changing a model, tokenizer, input, precision or batch size defines a different
case or campaign. The kit does not load the workstation's existing Qwen 27B
quantized runtime automatically: its engine, quantization and memory requirements
would need a separately implemented and validated workload adapter.

Exact phase-by-phase execution
------------------------------

These are the Python commands used by the wrapper. They also allow you to inspect
the plan and calibration output between phases. Start with a new directory name:

.. code-block:: powershell

   $Python = (Resolve-Path '.\.venv-rtx4090\Scripts\python.exe').Path
   $env:CUBLAS_WORKSPACE_CONFIG = ':4096:8'
   $env:PYTHONHASHSEED = '1729'
   $Campaign = '.\outputs\rtx4090-manual-01'
   if (Test-Path $Campaign) { throw 'Choose a new campaign directory' }
   New-Item -ItemType Directory -Path $Campaign | Out-Null

   & $Python -m datacenter_simulator.workstation_benchmark preflight `
       --nvml-device 0 --cuda-device 0 --output "$Campaign\preflight.json"
   if ($LASTEXITCODE -ne 0) { throw 'Preflight failed' }

   & $Python -m datacenter_simulator.workstation_benchmark plan `
       --profile digits --repeats 5 --calibration-repeats 3 --min-window-s 30 `
       --seed 1729 --output "$Campaign\plan.json"
   if ($LASTEXITCODE -ne 0) { throw 'Plan failed' }

   & $Python -m datacenter_simulator.workstation_benchmark run `
       --plan "$Campaign\plan.json" --phase calibration `
       --nvml-device 0 --cuda-device 0 --output "$Campaign\calibration"
   if ($LASTEXITCODE -ne 0) { throw 'Calibration acquisition failed' }

   & $Python -m datacenter_simulator.workstation_benchmark fit `
       --results "$Campaign\calibration\results.json" `
       --output "$Campaign\calibration-model.json"
   if ($LASTEXITCODE -ne 0) { throw 'Calibration fit failed' }

   & $Python -m datacenter_simulator.workstation_benchmark run `
       --plan "$Campaign\plan.json" --phase validation `
       --calibration-model "$Campaign\calibration-model.json" `
       --nvml-device 0 --cuda-device 0 --output "$Campaign\validation"
   if ($LASTEXITCODE -ne 0) { throw 'Held-out acquisition failed' }

   & $Python -m datacenter_simulator.workstation_benchmark validate `
       --results "$Campaign\validation\results.json" `
       --model "$Campaign\calibration-model.json" `
       --output "$Campaign\validation-report"
   if ($LASTEXITCODE -ne 0) { throw 'Held-out validation failed' }

CUDA synchronization ensures queued device work completes at the declared
boundaries. It also makes the benchmark include synchronization overhead.
Deterministic settings and fixed software reduce variation; they do not guarantee
bitwise agreement across different GPUs, libraries or drivers. A changed identity
requires a new calibration campaign.

NVML collection and energy interpretation
-----------------------------------------

The collector requests telemetry every 0.2 seconds and records the actual
timestamps and query duration. The default maximum accepted telemetry gap is one
second. Available cumulative-energy differences are preferred over trapezoidal
power integration. Counter resets, missing energy/power endpoints and excessive
gaps invalidate the corresponding evidence; the kit does not fill them with zero.
The trace CSV and mandatory metadata sidecar must stay together.

For RTX 4090's architecture, NVIDIA documents ``nvmlDeviceGetPowerUsage`` as a
one-second averaged reading. A 0.2-second polling interval does not produce five
independent electrical measurements per second. Counter support is detected
locally and is not assumed. Power-only energy estimates retain the endpoint and
averaging limitations of the source. A 30-second minimum is a protocol guardrail,
not an electrical-accuracy guarantee. This kit makes no subsecond transient,
peak-demand, demand-response or equipment-certification claim.

NVML reports the GPU and associated board circuitry. It does not measure the
CPU, RAM, motherboard, drives, PSU conversion losses, workstation AC input or
room cooling. Never add NVML energy to a wall-meter total that already includes
the GPU.

Calibration and held-out validation
-----------------------------------

The fitted model is deliberately modest: a separate empirical energy-per-task
coefficient for each fixed workload case. Calibration observations are the only
inputs used to estimate it. Validation windows are acquired after the model is
frozen, are disjoint from calibration, and cannot be relabelled calibration data
to improve the reported error. The artifact records source identities and
training evidence so accidental mixing is rejected.

An NVML held-out report answers whether that fixed per-task estimate predicts
later NVML energy for the same configuration. It does **not** independently
validate NVML's electrical accuracy. Report every held-out residual alongside
window duration, completed work and provenance. Repeated windows can reveal
variation and drift, but their spread does not estimate an unknown instrument
bias. Define application-specific acceptance criteria before inspecting results;
this kit does not invent a universal acceptable-error percentage.

``case-summary.csv`` and the summary JSON retain each case's repeat count, mean,
sample standard deviation, minimum and maximum J/task, frozen prediction and
relative errors. Sample standard deviation describes repeat variability; it is
neither an instrument uncertainty bound nor a confidence interval. The fixed
five-second warm-up is not evidence that thermal equilibrium was reached.

The PR #60 adapters preserve exact electrical boundary, physical scope, UTC
windows, workload/configuration/quality identities, completed tasks and declared
uncertainty. Its independent-meter integration is used only when real independent
evidence has been supplied.

Independent meter requirements
------------------------------

Choose the physical question before choosing or installing a meter:

.. list-table:: Independent measurement scope
   :header-rows: 1
   :widths: 23 39 38

   * - Boundary
     - Required coverage
     - Permitted conclusion
   * - GPU board
     - All supply paths of that exact GPU, including the PCIe slot and external connector
     - Compare frozen GPU-board predictions with independently measured board energy
   * - Workstation AC
     - The defined workstation AC input, with connected peripherals and UPS boundary documented
     - Report whole-workstation energy/task separately; board predictions are not AC predictions

Use purpose-built metering suitable for the electrical installation. Metering
only an external GPU power cable omits any power supplied through the PCIe slot.
A household smart plug may be useful for long-duration whole-workstation energy,
but its suitability depends on documented acquisition, timing, resolution and
accuracy. An app graph or a display-only instantaneous number is insufficient for
the CSV workflow.

Real independent evidence requires all of the following:

* An independent instrument, not another application reading NVML or the same
  underlying GPU counter. Record model, serial, firmware, acquisition settings,
  calibration record, calibration date and validity interval.
* A precisely described electrical scope. For a board comparison,
  ``capture.scope_id`` must match ``provenance.gpu_uuid`` in the collected
  results. For AC, use a stable identifier for the actual metered workstation.
* Original unrounded exports and a SHA-256 digest of the actual CSV, plus an
  explanation of what each row represents. Timestamped display averages must
  not be relabelled instantaneous samples.
* UTC timestamps with a measured or conservatively established clock-alignment
  bound. Record how the instrument's clock was aligned to the acquisition host,
  including offset, drift and synchronization evidence. Setting both displays
  to the same minute is not evidence of subsecond alignment.
* Documented amplitude uncertainty and resolution for the relevant range, and
  the acquisition-gap limit declared before analysis. Unknown uncertainty is
  not zero. Preserve the basis for the relative and absolute bounds.
* Capture that spans the exact workload windows and has sufficient resolution.
  A slow meter requires longer appropriately aligned windows; interpolating
  missing high-frequency data does not improve the measurement.

Establish the host's UTC uncertainty before acquisition too. The default is
unknown; a local monotonic timer alone does not establish synchronization to an
independent instrument. Use the same documented bound for both phases. For an
independent-meter campaign, start the external logger and use a new campaign
directory with the bound you actually established:

.. code-block:: powershell

   $HostClockBound = [double](Read-Host 'Documented host UTC uncertainty in seconds')
   .\scripts\windows\Invoke-RTX4090Benchmark.ps1 `
       -Profile digits -HostClockUncertaintySeconds $HostClockBound `
       -OutputPath .\outputs\rtx4090-independent-01

The equivalent Python option is ``run --host-clock-uncertainty-s``. Supply it
to both calibration and validation acquisition. Host uncertainty and the
independent meter's clock uncertainty both matter. Without a documented host
bound, the NVML-only workflow remains usable, but same-window independent
comparison is insufficient evidence. Do not retrofit a guessed clock bound
after inspecting a discrepancy. The default paired-run budget is 0.1 seconds
for the combined host, meter and query-timing bound; evidence exceeding it remains
insufficient.

The import template is intentionally incomplete and fails validation until you
replace all required nulls with documented instrument facts:

.. code-block:: powershell

   New-Item -ItemType Directory -Path .\meter-evidence | Out-Null
   Copy-Item .\scripts\windows\independent-meter.template.json `
       .\meter-evidence\meter-manifest.json
   # Save the genuine export as .\meter-evidence\meter.csv.
   # Fill meter-manifest.json using the instrument and calibration records.
   (Get-FileHash .\meter-evidence\meter.csv -Algorithm SHA256).Hash.ToLowerInvariant()

Put the printed digest in ``raw_sha256``. Set ``evidence_kind`` to ``measured``
and ``independent_of_nvml`` to ``true`` only when those statements are supported
by the evidence. Device/firmware/control hashes must identify preserved records
of the actual instrument and acquisition configuration. ``bandwidth_hz`` may
remain null for an energy comparison when bandwidth is unknown; that does not
establish transient-response evidence.

The CSV contract depends on ``capture.interpretation``:

.. list-table:: Meter CSV fields
   :header-rows: 1
   :widths: 24 31 45

   * - Interpretation
     - Columns
     - Window requirement
   * - point_power
     - timestamp, power_kw
     - Actual instantaneous point samples bracketing the window; bounded gaps permit linear integration
   * - interval_average
     - timestamp, duration_s, power_kw
     - Timestamp is interval start; both edges must align to complete original intervals
   * - energy_counter
     - timestamp, energy_kwh
     - Cumulative counter with actual readings at both exact window boundaries; no resets

There is no provided measured CSV. Units are kW and kWh for independent meter
imports, unlike the GPU trace's W and J. Partial intervals, missing boundary
readings, clock uncertainty beyond the paired-run limit or incomplete coverage
remain insufficient evidence. Consult the exported window boundaries before
designing the meter acquisition; a periodic external logger may not be able to
support an arbitrary short GPU window without additional synchronization.

After collecting and documenting independent evidence, replay the validation
with it. Use a fresh report directory:

.. code-block:: powershell

   & $Python -m datacenter_simulator.workstation_benchmark validate `
       --results .\outputs\rtx4090-independent-01\validation\results.json `
       --model .\outputs\rtx4090-independent-01\calibration-model.json `
       --meter-manifest .\meter-evidence\meter-manifest.json `
       --output .\outputs\rtx4090-independent-01\independent-report
   if ($LASTEXITCODE -ne 0) { throw 'Independent evidence validation failed' }

A server-AC import reports separate measured AC J/task and its uncertainty.
It does not calibrate away the difference between board and wall energy. A
predictive AC model would need explicitly justified non-GPU consumption and
conversion losses at the same scope before a same-boundary validation is valid.

Artifacts to retain
-------------------

Keep the complete campaign directory, prepared model manifest, applicable model
snapshot and original independent-meter records. The central files are:

.. list-table:: Campaign outputs
   :header-rows: 1
   :widths: 38 62

   * - File or directory
     - Purpose
   * - preflight.json
     - Locally observed hardware/software and capability checks
   * - plan.json
     - Fixed workload cases, phase assignments, seeds and acquisition settings
   * - calibration/results.json
     - Calibration observations, completion, timing, provenance and raw-trace references
   * - calibration-model.json
     - Frozen per-case model and training-evidence identity
   * - validation/results.json
     - Later held-out observations bound to the frozen model
   * - Trace CSVs and metadata sidecars
     - Original NVML readings, query statuses, monotonic timing and UTC anchors
   * - validation-report/nvml-held-out.csv
     - Per-window internal telemetry validation residuals
   * - validation-report/validation-summary.json
     - Aggregate evidence status and scope limitations
   * - independent-report/independent-meter.csv
     - Optional independently metered evidence at its declared boundary

Failed, incomplete or quality-rejected work stays visible and does not become a
successful throughput observation. A collector or workload error requires
inspection before starting a new campaign. Never silently omit a failed window,
reuse a previous trace, substitute synthetic energy or select only the fastest
repetitions.

Troubleshooting
---------------

* **CUDA unavailable:** check that the environment contains the CUDA 12.8 PyTorch
  wheel and that the installed NVIDIA driver supports it. A CPU-only Torch wheel
  cannot collect this GPU benchmark. Keep the failed preflight report.
* **NVML unavailable:** check ``nvidia-smi`` and the NVIDIA driver installation.
  The Python binding alone does not provide NVIDIA's driver library.
* **GPU identity mismatch:** inspect CUDA-visible ordering and choose matching
  selectors. Do not disable the identity check to make the run pass.
* **No energy counter:** inspect recorded capability status. A usable power
  signal can support the declared power-integration estimate; it does not gain
  counter precision merely because polling is frequent.
* **Out of memory or output mismatch:** retain the failed evidence. Use the
  documented small model first. Different cases, precision or model bytes require
  a new plan and calibration; silently retrying at lower quality is invalid.
* **Meter evidence rejected:** check actual units, scope, UTC alignment, original
  sample interpretation, missing intervals and the calibration record. Correct
  the acquisition or metadata from real evidence; do not reduce uncertainty or
  relabel interval averages to force acceptance.

Primary sources and limits
--------------------------

The following upstream documentation supports the implemented protocol and
installation choices. The installed package versions and actual local driver
capabilities remain part of each campaign's provenance.

* NVIDIA, `NVML Device Queries
  <https://docs.nvidia.com/deploy/nvml-api/latest/api/group__nvmlDeviceQueries.html>`_:
  power scope, one-second averaging behavior, energy-counter units and support.
* PyTorch, `previous versions and CUDA wheel commands
  <https://pytorch.org/get-started/previous-versions/>`_ and
  `Windows installation
  <https://pytorch.org/get-started/locally/>`_.
* PyTorch, `CUDA synchronization
  <https://docs.pytorch.org/docs/stable/generated/torch.cuda.synchronize.html>`_
  and `reproducibility
  <https://docs.pytorch.org/docs/stable/notes/randomness.html>`_.
* Hugging Face, `snapshot downloads
  <https://huggingface.co/docs/huggingface_hub/guides/download>`_ and
  `generation parameters
  <https://huggingface.co/docs/transformers/main_classes/text_generation>`_.
* Qwen, `Qwen2.5-0.5B-Instruct model card
  <https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct>`_.
* The existing :doc:`gpu_lab` and :doc:`measurement_validation` explain the reused
  physical boundaries, uncertainty treatment and interval/counter contracts.

Software tests, the synthetic gallery and a successful import do not establish
hardware accuracy or certification. Real claims must cite the actual retained
measurement artifacts and their limits.
