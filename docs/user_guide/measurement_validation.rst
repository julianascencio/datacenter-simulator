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
-----------------------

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
-----------------------------------------

``MeasurementRun`` records workload, quality, hardware configuration and topology
hashes, operating conditions, completed tasks and disjoint UTC windows marked
calibration or validation. Measurement points identify physical scope, electrical
boundary, containment parent, source and measured/imported/synthetic evidence.
Containment is declared engineering input: sibling/root channels must represent
disjoint physical scopes before using ``nonoverlapping_total``. Parent/child
totals and duplicate scopes are rejected. Totals also require the original
report's exact manifest digest, one finite assessed row per selected point, and
matching boundary, scope and window role. Reloaded CSV rows alone have no manifest
identity; replay the campaign through ``validate_campaign`` before summing.

Each ``MeterTrace`` carries a ``CaptureSpec`` with device/firmware/control hashes,
clock uncertainty, bandwidth, allowed acquisition gap and power uncertainty.
The importer distinguishes:

* ``point_power``: timestamp and signed ``power_kw``; linear integration between
  valid samples. This does not reconstruct unobserved high-frequency peaks.
* ``interval_average``: timestamp at interval start, ``duration_s`` and
  ``power_kw``; integrate complete original intervals only. Both window edges
  must align with interval boundaries. A clipped average is insufficient evidence:
  the whole-interval mean does not reveal the energy within a shorter subwindow.
* ``energy_counter``: timestamp and cumulative ``energy_kwh``. Counters must be
  monotonic and present at both window boundaries; reset-containing traces fail.

Missing values, excessive gaps, missing channels or excessive clock uncertainty
remain insufficient evidence. No zero filling or aggregate telemetry rollup is
used to manufacture an energy integral. Instrument and clock uncertainty bounds
are conservative supplied bounds, not statistically established confidence
intervals. Relative reading errors are accumulated from absolute reading
magnitudes, so imports and exports cannot cancel their error bounds. For point
captures, absolute original reading magnitudes are interpolated before integration;
this also bounds independent endpoint errors when nominal power crosses zero.
No fixed gain/bias correlation or error cancellation is assumed.

Each prediction must name the same point, boundary, scope, configuration and
quality. Unknown conversion efficiency cannot be inferred by silently comparing
AC input with board or DC terminal energy.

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
--------------------------------------

``calibrate_boundary`` fits one positive multiplicative energy gain using only
complete original calibration windows. The artifact records its source run,
evidence digest, training windows, exact electrical boundary and configuration
identity and originating ``model_reference``. Calibration windows must all use
one model reference; a changed reference is rejected when applying the correction,
even if hardware and physical scope are unchanged. Use a versioned reference that
identifies the actual prediction model. It is an empirical boundary correction,
not an inferred component efficiency or transferable GPU performance model.
Validation windows cannot overlap training evidence, and changed workload, quality, topology, hardware,
firmware or control configuration requires reassessment. Applied gains are
explicitly flagged; uncalibrated and held-out residuals remain available.

Transient acceptance replay
---------------------------

``assess_response`` takes original point-power observations and explicit
``ResponseCriteria``; criteria are project-selected inputs, not universal grid
codes. It checks capture bandwidth, sample spacing, clocks and configuration
before estimating command-to-10% delay, 10-to-90% rise time, overshoot, last
entry into the target tracking band, sustained tracking, recovery and delivered
energy. Baseline is the median of stationary pre-command samples. Its error bound
is the maximum declared error among those readings. Response-minus-baseline
amplitude envelopes include both uncertainties. Earliest possible and latest
guaranteed threshold crossings or band entries give conservative timing bounds;
nominal estimates remain available for inspection.

Each crossing bound additionally includes one relevant acquisition gap and twice
the declared clock uncertainty. Rise time combines the bounds of two crossings
and conservatively includes both timing margins. A timing check passes only when
its entire bound meets the limit, fails when its lower bound exceeds the limit,
and otherwise remains insufficient evidence. ``metrics.timing_bounds_s`` exports
these lower and upper values. An unobserved/unbounded upper value is JSON ``null``;
it is never serialized as infinity or converted into a successful event.

The declared point-capture interpolation is continuous and linear. Activation's
end value is therefore also its left limit: it participates in overshoot and
sustained-tracking checks, preventing an end-of-window excursion from disappearing.
The exact sustained-window start is included too, and at least two original
observations must lie in that window. Actual discontinuities at a command boundary
need suitably resolved, explicitly interpreted capture evidence. The interpolator
does not reconstruct unobserved steps or peaks.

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
