:orphan:

Bounded DC fault transients
===========================

This separate API extends the existing independent RC/current-source
``fault_energy_screen`` with a coupled lumped circuit. It keeps the screening API
unchanged. Neither model supplies an arc-flash incident-energy calculation,
device certificate, protective selectivity proof or a complete EMT model.

Run and replay
--------------

.. code-block:: bash

   python -m datacenter_simulator.analysis.dc_fault --output outputs/dc-fault
   python -m datacenter_simulator.analysis.dc_fault \
     --inputs outputs/dc-fault/delayed_limit-inputs.json --output outputs/dc-fault-replay

Each case exports its original JSON circuit/settings, event CSV, voltage/current/
energy trace, summary and comparison table. The
:doc:`../gallery/analysis/plot_dc_fault_transient` compares explicitly synthetic
immediate/delayed source limiting and upstream isolation. Values are not inferred
from an equipment brochure or the public course syllabus.

Circuit and equations
---------------------

Every capacitor has an explicit physical location and one series R/L path to the
common fault bus. Location labels do not imply isolation: each branch specifies
its own disconnect time. The common fault impedance is resistive. Connected
inductive branches obey:

.. math::

   C_i\dot V_i=-I_i, \qquad
   L_i\dot I_i=V_i-V_f-R_iI_i, \qquad
   V_f=R_f\left(\sum I_i+\sum I_{source}\right).

For zero inductance, ``I=(Vcapacitor-Vfault)/R``. A zero-R/zero-L capacitor branch
is rejected because its ideal short-circuit current is unbounded. Ideal reverse
blocking is supported explicitly on resistive capacitor branches. Inductive
diode commutation requires another model and is rejected, not silently clipped.

Controlled sources use a supplied terminal I(V) characteristic:
``clip((open_circuit_voltage-Vfault)/droop_resistance, current bounds)``. Both the
pre-limit and post-delay bounds are finite inputs; source isolation and a
cumulative delivered bus-energy quota are optional. The droop resistance
describes the terminal characteristic, not an additional internal resistor whose
loss is claimed. Source energy is ``integral(Vfault * Isource dt)``. A delivered
energy quota is not a battery state-of-charge model and does not replenish after
absorption. Converter internal losses/control dynamics need separate evidence.

Energy and event semantics
--------------------------

The ledger tracks capacitor and inductor storage, branch/fault I-squared-R
dissipation, signed source energy at the bus and an explicit isolation clamp sink:

.. math::

   E_{initial}+E_{source}=E_{stored}+E_{fault}+E_{resistors}+E_{clamp}.

Inductive isolation requires an explicitly declared ideal absorbing clamp. At
opening, ``0.5*L*I**2`` enters that sink before branch current becomes zero. This
bounded instantaneous reset reports absorbed energy but does not calculate the
real switch's interruption voltage, arc, transient duration or clamp rating.
Disconnected capacitor energy remains stored; a local downstream capacitor
continues contributing while its path remains connected.

Scheduled current-limit/isolation events split the integration, and finite
source-energy exhaustion is located by an ODE event. Duplicate event times retain
the left and right circuit states. The horizon's final row is its left-limit
state; events after that observation require extending the replay. Reporting
samples are instantaneous, not interval means. Peak magnitudes use dense searches
within accepted solver steps; independently refine ``max_step_s`` to verify peaks.

Validity and independent verification
-------------------------------------

The solver uses adaptive DOP853 with explicit tolerances and an algebraic common
bus solution. Negative passive-RLC voltages/currents are allowed mathematically;
they do not imply that actual equipment can tolerate them. The model excludes
parasitic switching, grounding networks, converter PLL/control stability,
semiconductor recovery and device-specific protection. Sources and topology must
be qualified separately before engineering use.

Tests compare analytical RC, LC and damped-RLC solutions; a separate matrix
exponential checks two coupled RC branches. Further tests verify source terminal
power, finite energy, delayed current limiting, downstream capacitance, clamp
absorption, reverse blocking and timestep convergence. These are original
numerical verification fixtures, not measured hardware validation.

The `public Powering AI Data Centers syllabus
<https://bess.courses/courses/powering-ai-data-centers/>`_ motivated this bounded
extension; no gated course circuit or procedure is reproduced. Existing converter
envelopes can supply pre-fault terminal limits, and the paired measurement
pipeline can later compare suitable independent transient captures.

Component IDs are unique. ``bus`` and ``fault`` are reserved for aggregate trace
columns. Coincident source-energy exhaustion is resolved for every depleted
source within the declared integration tolerance; a terminal event cannot leave
another exhausted source enabled.

.. automodule:: datacenter_simulator.models.dc_fault
   :members:

.. automodule:: datacenter_simulator.methods.dc_fault
   :members:
