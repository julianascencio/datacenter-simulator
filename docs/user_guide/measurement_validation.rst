:orphan:

Paired measurement and transient acceptance
===========================================

The campaign API compares a model prediction with an independent meter at the
same electrical boundary and exact UTC window. It does not add GPU joules to a
server meter that already includes the GPU. It exports residuals, coverage,
declared uncertainty bounds and joules per completed task, separately for board,
server and facility boundaries. Examples are synthetic numerical verification;
real validation needs independently collected operating evidence.

Run the offline example
----------------------

.. code-block:: bash

   python -m datacenter_simulator.analysis.measurement_validation \
     --output outputs/measurement-validation
   python -m datacenter_simulator.analysis.measurement_validation \
     --campaign outputs/measurement-validation/inputs/campaign.json \
     --calibration-point facility --output outputs/measurement-replay

The export contains original meter CSVs, a versioned campaign manifest, paired
energy residuals, a calibration artifact and independent held-out results. The
synthetic run also writes a response trace, criteria/capture JSON and pass/fail/
insufficient-evidence results. See the executable
:doc:`../gallery/analysis/plot_measurement_validation`.

Input contract and measurement boundaries
----------------------------------------

``MeasurementRun`` records workload, quality, hardware configuration and topology
hashes, operating conditions, completed tasks and disjoint UTC windows marked
calibration or validation. Measurement points identify physical scope, electrical
boundary, containment parent, source and measured/imported/synthetic evidence.
Containment is declared engineering input: sibling/root channels must represent
disjoint physical scopes before using ``nonoverlapping_total``. Parent/child
totals and duplicate scopes are rejected.

Each ``MeterTrace`` carries a ``CaptureSpec`` with device/firmware/control hashes,
clock uncertainty, bandwidth, allowed acquisition gap and power uncertainty.
The importer distinguishes:

* ``point_power``: timestamp and signed ``power_kw``; linear integration between
  valid samples. This does not reconstruct unobserved high-frequency peaks.
* ``interval_average``: timestamp at interval start, ``duration_s`` and
  ``power_kw``; exact overlap integration with a complete final interval.
* ``energy_counter``: timestamp and cumulative ``energy_kwh``. Counters must be
  monotonic and present at both window boundaries; reset-containing traces fail.

Missing values, excessive gaps, missing channels or excessive clock uncertainty
remain insufficient evidence. No zero filling or aggregate telemetry rollup is
used to manufacture an energy integral. Instrument and clock uncertainty bounds
are conservative supplied bounds, not statistically established confidence
intervals. Each prediction must name the same point, boundary, scope,
configuration and quality. Unknown conversion efficiency cannot be inferred by
silently comparing AC input with board or DC terminal energy.

Reuse with existing hardware collection
---------------------------------------

Use the existing read-only NVML workflow in :doc:`gpu_lab` for board observations
and an independently operated server/facility meter for the same workload
windows. Keep original meter exports and clock/scope evidence. The
``from_gpu_trace`` adapter reuses ``GPUTrace.intervals`` counter preference,
counter-reset rejection and gap checks, producing energy-comparison intervals.
It does not turn a low-rate GPU collector into a subsecond transient instrument.

Build ``MeasurementPoint`` and ``CaptureSpec`` records from each actual meter,
then ``MeterTrace(capture, pandas.read_csv(...))`` and ``write_campaign(...)``.
The API performs no live power controls and requires no GPU for core tests.
Time-varying independently observed non-GPU demand can use the existing
``server_terminal_power`` function before constructing same-boundary predictions.
If that demand is assumed, identify the assumption in ``model_reference``.

Calibration and independent validation
---------------------------------------

``calibrate_boundary`` fits one positive multiplicative energy gain using only
complete original calibration windows. The artifact records its source run,
evidence digest, training windows, exact electrical boundary and configuration
identity. It is an empirical boundary correction, not an inferred component
efficiency or transferable GPU performance model. Validation windows cannot
overlap training evidence, and changed workload, quality, topology, hardware,
firmware or control configuration requires reassessment. Applied gains are
explicitly flagged; uncalibrated and held-out residuals remain available.

Transient acceptance replay
----------------------------

``assess_response`` takes original point-power observations and explicit
``ResponseCriteria``; criteria are project-selected inputs, not universal grid
codes. It checks capture bandwidth, sample spacing, clocks and configuration
before estimating command-to-10% delay, 10-to-90% rise time, overshoot, last
entry into the target tracking band, sustained tracking, recovery and delivered
energy. Baseline is the median of stationary pre-command samples. Timing bounds
include one relevant acquisition gap and twice the declared clock uncertainty.
Results on a tolerance boundary remain insufficient evidence.

Optional reserve criteria require an independently sourced usable-energy
observation at the end of activation. A reported instantaneous peak cannot
satisfy a sustained-duration requirement. Actual saturation is only reported
when a ``saturated`` observation channel exists; it is not inferred from every
tracking error. Imported factory/site acceptance evidence and synthetic replay
do not constitute an executed commissioning test or equipment certification.

Primary references and provenance
---------------------------------

* `EPRI ESIC Energy Storage Test Manual (2021)
  <https://restservice.epri.com/publicdownload/000000003002021710/0/Product>`_:
  measurement boundaries, response timing and auxiliary energy context. The
  fixtures and acceptance implementation here are original, with supplied limits.
* `Powering AI Data Centers public syllabus
  <https://bess.courses/courses/powering-ai-data-centers/>`_: public topic motivation;
  no gated lecture material or proprietary test procedure was reproduced.
* `SDEA public label process <https://www.sdea.ch/label>`_: independent operating
  evidence motivates boundary validation; this package does not reproduce an
  SDEA score or claim certification.

.. automodule:: datacenter_simulator.models.measurement_validation
   :members:

.. automodule:: datacenter_simulator.methods.measurement_validation
   :members:

.. automodule:: datacenter_simulator.connectors.measurement_validation
   :members:
