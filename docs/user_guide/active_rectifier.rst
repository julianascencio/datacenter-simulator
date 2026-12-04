:orphan:

Active rectifier: shared load and grid-support capacity
=======================================================

``simulate_active_rectifier`` places one grid-following active front end between
the existing weak-grid PCC and an explicitly specified DC bus. The same hardware
must feed the DC demand, charge or discharge an optional battery, and supply
reactive power. P/Q priority therefore changes which service is constrained.
All example equipment parameters are synthetic; no manufacturer operating map
or hardware-specific simultaneous P/Q capability is inferred.

Physical boundaries and signs
-----------------------------

* AC ``delivered_p_mw`` and ``delivered_q_mvar`` are balanced three-phase
  injections at the receiving PCC: positive P exports and positive Q injects VARs.
  The existing ``solve_pcc`` accepts consumption, so its net demand is background
  load minus those injections. Upstream grid losses stay in the grid model.
* DC ``dc_converter_kw`` is positive from the rectifier into the DC bus. The DC
  load is nonnegative. ``storage_power_kw`` is positive battery discharge at that
  bus; negative power charges it. Converter and battery losses are separate.
* Rectification gives ``P_dc = -1000*P_ac*eta_rect``; inversion gives
  ``P_dc = -1000*P_ac/eta_inv``. Converter loss is ``-1000*P_ac-P_dc`` in kW.
* Battery inventory is kWh. At discharge it falls by ``P_storage*dt_h/eta_dis``;
  charging increases it by ``(-P_storage)*dt_h*eta_charge``. Initial inventory
  comes from ``Battery.initial_soc`` or explicit ``initial_energy_kwh``. It is
  never reset between rows. Optional ``terminal_soc`` is a minimum final-inventory
  acceptance condition; failing it raises an error.

P priority preserves real power first. Q priority preserves VAR support first
and can reduce DC service. An available battery first covers that service deficit
within its power and inventory limits. Every remaining deficit appears as
``unserved_dc_kw``; no workload is silently reported served. Discretionary active
export is restricted to the declared battery's remaining deliverability after
the mandatory DC load. No flexible workload entitlement is created here.

Capacity and algebraic feasibility
----------------------------------

The shared ``ACConverterEnvelope`` evaluates

.. math::

   S_{available}=\min\left(f S_{rated},
       \sqrt{3} V_{LL,nom} |V_{pu}| f I_{max}/1000\right),

where voltage is kV, current A, and the result MVA. The optional module
``available_fraction=f`` scales qualified AC MVA/current and DC current once.
It is a boundary for an external module-bank envelope, not an inferred module
reliability calculation. Provide the aggregate ratings before applying that
fraction; do not derate both the ratings and the fraction for the same outage.

The PCC voltage and delivered capability are solved together. Damped iteration
with a bracketed fallback must satisfy the voltage residual; an unsolvable or
nonconvergent point raises ``ValueError``. This does not prove dynamic stability.
A nominal 100 MVA current limit gives only 80 MVA at 0.8 pu; at 60 MW, remaining
Q is at most ``sqrt(80**2-60**2) = 52.915 Mvar``. Actual PCC voltage can differ
from source voltage and is used in each delivery calculation.

DC voltage is an input, not a regulated dynamic state. The converter respects
its qualified voltage range and ``V_dc*I_dc,max*f`` limit. An out-of-range bus
disables conversion and storage delivery at that unqualified boundary. There is
no DC-link capacitance, switching, PLL, transfer, grid-forming, islanding, harmonic
or fault-ride-through model. Nonzero reactive capability supplies no active energy.
``current_limit_a=None`` is an explicit legacy mode with only the MVA constraint.

Inputs, outputs and offline replay
----------------------------------

Inputs are a DataFrame with ``time_s,dc_load_kw,dc_voltage_v,q_request_mvar``.
Optional columns are ``storage_request_kw`` (default zero), ``available_fraction``
(one), and ``background_p_mw,background_q_mvar`` (zero). At least two uniformly
spaced rows beginning at zero are required. Each row, including the last, is a
complete held interval. The battery command is limited to power it can sustain
for the entire interval; this model reports interval power, not subinterval
empty-time dynamics. Use sufficiently resolved inputs for the question.

Outputs include requested/delivered P/Q, unmet VARs, actual voltage/current,
available MVA, DC served/unserved power, requested/actual battery power, inventory,
directional conversion losses, binding constraints and independent balance
residuals. Net AC import plus inventory depletion equals served DC energy plus
converter and battery losses. Reactive and standby losses are not included.

Run the fully offline gallery example:

.. code-block:: bash

   MPLBACKEND=Agg python examples/analysis/plot_active_rectifier.py

It exports ``outputs/active-rectifier/profile.csv``, all case traces, summary,
``inputs.json`` and ``provenance.json``. To replay a saved case:

.. code-block:: python

   import json
   import pandas as pd
   from datacenter_simulator.methods.active_rectifier import simulate_active_rectifier
   from datacenter_simulator.methods.energy import Battery
   from datacenter_simulator.models.active_rectifier import ACConverterEnvelope, ActiveRectifier
   from datacenter_simulator.models.power_quality import WeakGrid

   config = json.load(open("outputs/active-rectifier/inputs.json"))["q-battery"]
   rectifier = config["converter"]
   rectifier["ac"] = ACConverterEnvelope(**rectifier["ac"])
   result = simulate_active_rectifier(
       pd.read_csv("outputs/active-rectifier/profile.csv"),
       WeakGrid(**config["grid"]),
       ActiveRectifier(**rectifier),
       battery=Battery(**config["battery"]),
   )

The synthetic verification suite covers independent P/Q geometry, voltage
headroom, both Q signs, module and DC limits, absent/depleted batteries, reversal,
terminal inventory, energy balances and no-support regression. See
:doc:`../gallery/analysis/plot_active_rectifier` and :doc:`../reference/active_rectifier`.

Evidence provenance
-------------------

`Issue 40 <https://github.com/julianascencio/datacenter-simulator/issues/40>`_
records the primary-source architecture motivation and its qualifications.
The interface is technology-neutral: these functions may be provided by a
conventional transformer plus active rectifier as well as an SST architecture.
Numerical examples and control priorities are assumptions, not product claims.
The public course syllabus prompted the related current-limit audit; paid course
lecture material was not used to define these models.
