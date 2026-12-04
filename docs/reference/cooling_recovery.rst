:orphan:

Protected cooling and thermal recovery
======================================

``simulate_cooling_recovery`` couples the existing ``ThermalZone``,
``ComputeDevice`` and ``Job`` models to ``UPSController`` and the protected-path
allocator. It answers a specific screening question: after electrical power is
lost or restored, which connected zones still receive cooling, how long does
recovery take, and how does the resulting temperature affect compute progress?

Electrical and thermal boundaries
---------------------------------

Declare each pump, CDU, fan or complete cooling-package electrical demand as a
``CoolingAuxiliary``. Its ``protected`` flag selects either the shared UPS output
or a utility-only supply ahead of the UPS input. IT, protected auxiliaries,
inverter losses and DC auxiliaries use one ``Battery`` inventory through the
existing dispatch implementation. An auxiliary required by multiple circuits is
charged once. Utility-only auxiliaries consume declared utility headroom before
UPS load/recharge allocation and receive no assumed generator or battery path.
A different external supply arrangement needs an explicit adapter.

``Electrical`` device power is measured at its terminal boundary. The explicit
``it_delivery_efficiency`` converts UPS-output IT power to terminal power; its
default 1 declares ideal downstream delivery. Delivery losses are reported
separately and assumed outside the lumped IT zone. The UPS rectifier, inverter
and battery efficiencies remain active independently. Only actually served
terminal IT power becomes zone heat. Cooling electrical kW is declared in full;
it is not inferred from thermal kW or a hidden coefficient of performance.

A ``ZoneCoolingCircuit`` names its served zones and required auxiliaries. All of
those auxiliaries must receive their full declared electrical demand. A circuit
or any of its thermal dependencies can be disabled by ``FailureEvent``. A custom
UPS ``DistributionNetwork`` and each ``UPSInput.distribution_state`` can interrupt
protected cooling paths while leaving another IT branch energized. A powered
remote circuit contributes no cooling unless its declared map connects that zone.
The allocator counts each circuit's available capacity once across all its zones.
Explicit circuits replace ``ComputeDevice.cooling_capacity_kw`` in this replay.

Restart, thermal integration and compute progress
-------------------------------------------------

Each circuit declares a continuous-power restart delay and an optional linear
thermal ramp in kW/s. Power loss resets its restart timer. ``initially_running``
controls only the initial condition; it does not skip a later restart. Source
trajectory changes, declared failures, UPS transitions, battery bounds, job
release/completion and cooling restart/ramp completion split integration steps.

Constant IT heat and linear allocated cooling ramps integrate analytically using
the existing lumped-zone model. The implementation searches for an interior
extremum and temperature-limit crossings, so an overtemperature excursion is not
hidden just because the interval endpoint has recovered. The independent
adiabatic fixture is:

.. math::

   \Delta T = \frac{P t}{C} = \frac{30\ \mathrm{kW}\,10\ \mathrm{s}}
                                         {100\ \mathrm{kJ/K}} = 3\ \mathrm{K}.

The existing workload thermal throttle rule is shared through
``thermal_throttle_factor``. Its factor and resulting IT demand are held over each
integration interval. Power delivery and declared device power caps can further
limit progress. This API replays at most one job per device, with one or more
compute phases; transfer phases are rejected explicitly and remain the separate
communication-workload simulator's responsibility. Inactive devices draw their
idle terminal demand. Temperature-dependent feedback and control decisions need
step-size sensitivity checks even though each segment's temperature solution and
constant electrical energy accounting are analytic.

Finite thermal storage
----------------------

An optional ``LumpedThermalBuffer`` declares its heat capacity, minimum/maximum
and initial temperatures, absorption/restoration power limits and any required
powered auxiliaries. Stored heat is ``C * (T - Tmin)`` in kJ. Available heat room
is finite. The controller absorbs residual requested cooling up to its power and
remaining room, spread uniformly over the current interval. Therefore a coarser
control interval can choose a different absorption rate; this is a declared
average-rate dispatch policy, not an instantaneous thermostat model.

A buffer never absorbs and restores in the same interval. Restoration consumes
only spare capacity of circuits connected to that zone. During ramps, its constant
restoration power is limited by the minimum instantaneous residual circuit
capacity at the segment endpoints. Temperature and stored heat persist through
utility recovery; no restoration event resets either battery or thermal storage.
Roundoff is clipped only at the declared inventory bounds.

Results and interpretation
--------------------------

The returned data frames are directly exportable through pandas:

* ``electrical``: UPS states, source draw, one battery inventory, recharge/losses,
  unprotected auxiliary draw and total utility draw.
* ``loads``: protected and unprotected demand, actual service, interruptions and
  the explicit ``protected`` / ``auxiliary`` boundary flags.
* ``zones``: temperature trajectory and peak, time to the declared limit,
  integrated limit exposure, actual IT terminal heat, downstream delivery losses,
  mechanical/buffer cooling, throttle factor and completed work.
* ``cooling``: mapped zones, powered status, restart-ready time, available ramp
  endpoints, delivered thermal cooling and buffer restoration.
* ``buffers``: heat inventory, temperature, absorbed and restored power.
* ``jobs``: completion/start times, deadline status, remaining work and assigned
  terminal IT energy.

Summary quantities keep electrical unserved energy and interruption load-seconds
separate from thermal exposure zone-seconds and unfinished compute work.
``thermal_throttled_work_s`` counts potential compute opportunity lost to the
thermal factor during active phases. It is not additive with electrical losses:
thermal and electrical restrictions can overlap. A declared temperature threshold
is an exposure diagnostic, not an automatic trip or a certified survival limit.

Run ``python examples/methods/plot_cooling_recovery.py`` offline. The tutorial
checks the independent 3 K benchmark, compares protected and utility-only pumps,
and plots thermal recovery separately from battery depletion and electrical
interruption. All example settings are synthetic.

Evidence and exclusions
-----------------------

NERC's large-load incident review motivates tracking cooling equipment through
power disturbances, but supplies no universal thermal limit or restart curve:
https://www.nerc.com/globalassets/our-work/reports/event-reports/incident_review_large_load_loss.pdf

This model uses lumped zones and declared operating envelopes. It is not CFD,
chiller/refrigerant dynamics, a hydraulic model, equipment qualification or a
promise of safe runtime. Generator starting/fuel trajectories, water constraints
and measured calibration remain separate model responsibilities.

.. automodule:: datacenter_simulator.methods.cooling_recovery
   :members:
