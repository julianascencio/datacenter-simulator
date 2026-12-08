:orphan:

Causal workload cohorts and physical buffer layers
==================================================

This replay follows a declared workload from correlated cohorts through separate
rack, UPS and site storage boundaries. Controllers have sensing delay, command
delay and first-order actuator response. Every battery has finite power and
inventory, directional losses and an explicit recharge policy. All useful work
and original load energy remain unchanged; no scheduler, throttling or dummy-load
policy is introduced.

Cohort timing and equal-work comparisons
----------------------------------------

``Cohort`` accepts a complete periodic trace in kW, a count, weight and integer
phase offsets. ``timing="common"`` gives every copy the common phase;
``timing="independent"`` requires one explicit offset per copy. The latter is a
deterministic diversity assumption, not proof of statistical independence.
``aggregate_cohorts`` cyclically shifts whole windows, preserving each copy's
energy. Count and weight scale both power and the explicitly declared useful
work units. No performance-versus-power relationship is inferred.

Two equal 50%-duty cohorts double the single-cohort peak when synchronized.
Opposite phases yield a constant aggregate with the same energy and declared
work. Existing workload traces can supply ``trace_kw``; cyclic wrapping assumes
the entire supplied window repeats. Do not wrap a nonperiodic job trace without
justifying that boundary condition. ``pulse_trace`` provides clearly synthetic
complete-period fixtures.

Causal controls and actual interval energy
------------------------------------------

Each ``BufferLayer`` has a unique physical ``storage_id`` and names its
measurement and upstream boundaries. Consecutive boundaries must match. Reusing
one storage inventory at two layers is rejected. Wires between named interfaces
are ideal in this bounded model: supply conversion losses in the appropriate
input/envelope instead of assuming they are inferred from a boundary label.

At each reporting interval start, a controller observes the current downstream
start power, after the downstream buffer's instantaneous action. It never uses
the downstream interval average that will become known only later. The
measurement and command delays are separate queues; both must be integer
multiples of the reporting interval. Fractional delays raise an error instead
of being rounded to a faster response. Before the simulation, measurement is
held at its initial value and the storage command is zero.

The sampled upstream reference follows the observed load within its declared
``grid_ramp_kw_per_s``. The storage command is observed load plus auxiliary
power minus that reference. This is a causal controller request, not a guarantee
that the actual upstream ramp will meet the reference. Delays, finite energy,
power clipping and interaction between controllers can prevent tracking.

For a held clipped command ``C``, previous actuator state ``A0`` and time
constant ``tau``, the actuator follows

.. math::

   A(t)=C+(A_0-C)e^{-t/\tau},\qquad
   \int_0^T A(t)dt=CT+(A_0-C)\tau(1-e^{-T/\tau}).

Zero ``tau`` means ideal instantaneous response. Integration splits at a power
zero crossing and at the exact SOC hit time. At a depleted/full inventory,
outward delivery stops while the actuator's requested state can continue; an
inward request can resume delivery. Each direction incurs its own efficiency.
The endpoint state is never substituted for interval-average delivered power.
A power-envelope reduction clips the prior actuator state immediately as a
declared protective limit; that discontinuity is exported as a reason.

``recharge_policy="none"`` adds no SOC recovery bias. Ramp smoothing can still
charge storage on a falling load. ``"target_soc"`` adds a bounded charging
request whenever inventory is below the declared target; ``recharge_tau_s``
sets the recovery time scale. Recharging uses actual upstream energy and can
compete with smoothing. No terminal reset or implicit free recharge occurs.
An optional ``terminal_soc`` is a minimum final-inventory condition and raises
an error if unmet.

Power, loss and service boundaries
----------------------------------

Storage power is positive discharge and negative charge, in kW at each layer's
interface. Battery inventory is kWh. With an interval of ``h`` hours:

.. math::

   E_{end}-E_{start}=-(P_{storage}+P_{loss})h,\qquad
   P_{upstream}=P_{downstream}+P_{aux}-P_{storage}.

Discharge loss is ``P*(1/eta_dis-1)``; charging loss is
``(-P)*(1-eta_charge)``. ``auxiliary_kw`` is additional upstream consumption and
heat. No battery loss is also charged a second time at the upstream meter.
Across all layers, upstream net energy plus inventory depletion equals original
load energy plus storage losses plus auxiliary energy.

The optional ``power_limits`` mapping supplies one DataFrame per layer, with
``time_s,max_charge_kw,max_discharge_kw``. Timestamps must match the input;
limits must be finite and nonnegative. They cap the existing ``Battery`` ratings
at the same physical interface, and can consume qualified converter/module/age
limits from other models. SOC and reserve assumptions remain explicit in the
effective Battery and initial inventory. This API does not itself infer a
temperature map, reserve entitlement or equipment qualification.

The original demand is always passed through. ``unmet_support_kwh`` integrates
the absolute delivery error against the applied delayed command. Queue lag is
visible in ``requested_power_kw`` versus ``delayed_command_kw``. The separate
``mean_reference_error_kwh`` measures the absolute interval-mean upstream error
from the controller's reference; it also exposes a pulse that arrived before
the delayed command. Neither metric is unserved IT energy, and summing errors
across different layers does not create an additional physical load.
Negative upstream residuals are
explicit export; grid acceptance and connection limits require a separate check.
Different physical batteries can temporarily overlap their support. Coordinated
replay means a causal chain, not proof of optimal coordination or absence of
overshoot. There is no unreported intentional load burning or lost useful work.

Sampling and the limits of ramp claims
--------------------------------------

The input DataFrame has ``time_s,load_kw`` with at least two uniformly spaced
rows beginning at zero. Every row, including the last, is a complete interval.
``SamplingSpec.semantics`` preserves whether the source is a prescribed
``interval_start_hold`` waveform, an ``interval_average`` measurement or an
``instantaneous`` sample. The latter two are replayed with an explicit held
approximation and marked as unable to establish subinterval peaks.

Acquisition interval, optional bandwidth, declared shortest event and required
bandwidth are preserved separately from reporting cadence. Finer reporting than
acquisition, insufficient samples for the declared event, and missing/insufficient
required bandwidth mark the result unresolved. ``require_resolved=True`` rejects
those claims. The default four samples per event is a configurable screening
assumption, not an instrument standard or general Nyquist qualification.
This model never resamples a trace to invent missing peaks.

``upstream_kw`` and ``delivered_power_kw`` are interval means. Separate ``*_start``
and ``*_end`` fields are instantaneous values of the specified held model, while
inventory fields are boundary states. Summary peaks distinguish start samples
from interval means; neither certifies an unmeasured physical subinterval peak.
``sampled_ramp_kw_per_s`` is the finite difference of interval means. A stepped
synthetic waveform has discontinuous edges, so this statistic is not a validated
instantaneous hardware ramp rate.

Offline gallery and replay
--------------------------

.. code-block:: bash

   MPLBACKEND=Agg python examples/analysis/plot_layered_buffering.py

The gallery compares synchronized/diverse timing with no, local, site and
three-layer buffering. It exports profiles, every layer and upstream trace,
summary, ``inputs.json`` and ``provenance.json`` under
``outputs/layered-buffering``. All numerical parameters are synthetic.
In this deliberately delayed example, buffered cases can have higher sampled
peaks than the unbuffered common load because charging and delayed response
overlap the next pulse. All such results and inventory depletion remain visible;
the three-layer policy is not presented as an optimized design.

.. code-block:: python

   import json
   from datacenter_simulator.methods.buffering import aggregate_cohorts, replay_buffers
   from datacenter_simulator.methods.energy import Battery
   from datacenter_simulator.models.buffering import BufferLayer, Cohort, SamplingSpec

   cfg = json.load(open("outputs/layered-buffering/inputs.json"))["common-coordinated"]
   cohorts = [Cohort(**item) for item in cfg["cohorts"]]
   profile = aggregate_cohorts(cohorts, dt_seconds=cfg["dt_seconds"]).profile
   layers = []
   for item in cfg["layers"]:
       item["battery"] = Battery(**item["battery"])
       layers.append(BufferLayer(**item))
   result = replay_buffers(profile, layers, input_boundary=cfg["input_boundary"],
                           sampling=SamplingSpec(**cfg["sampling"]))

See :doc:`../gallery/analysis/plot_layered_buffering` and
:doc:`../reference/buffering`. Verification includes hand-solvable energy and
phase fixtures, delay causality, repeated depletion/recharge, directional actuator
reversal, independent loss balances, envelope limits and the existing ideal ramp
sizing benchmark. These are numerical verification, not measured validation.

Evidence provenance
-------------------

`Issue 50 <https://github.com/julianascencio/datacenter-simulator/issues/50>`_
records the public syllabus and primary-source motivation for correlated load
and buffering studies. Hardware-specific examples were not imported as universal
parameters. This bounded replay makes no EMT, harmonic, grid-forming, thermal
equipment-qualification or controller-stability claim. Paid lecture contents
were not used to define the synthetic fixtures.
