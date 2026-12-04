:orphan:

Battery capability, ageing and warranty boundaries
==================================================

Run the completely offline comparison::

   python -m datacenter_simulator.analysis.battery_envelope --output outputs/battery-envelope

Edit the exported ``inputs.json`` and replay it with ``--inputs``. The packaged
example compares synthetic nominal, hot and aged conditions under the same
20 kW load and eight-hour outage. ``comparison.csv`` and ``dispatch.csv`` expose
the applied limits, service deficits, auxiliaries, remaining inventory and the
first deficit interval. ``provenance.json`` keeps the operating map's source,
applicability, supported domain and uncertainty. All numbers are illustrative.

One physical boundary and three entry points
--------------------------------------------

``BatteryEnvelope`` is a bounded bilinear map of supplied battery temperature
and state of health. Its points contain absolute stored DC capacity, external
converter-bus charge/discharge ratings and efficiencies, plus separate external
auxiliary demand. Temperature and health derating are already included; a
second multiplication by SOH or a UPS end-of-life factor is forbidden.

``battery_envelope_step`` accepts a signed converter power target. Positive
power discharges; negative power charges. Its net contribution to the site is
discharge minus charge minus auxiliaries. The same step serves
``replay_battery_targets`` at supported seconds-to-hours resolution and
``replay_envelope_dispatch`` for generation/battery/grid dispatch. Zero grid
capacity uses the latter as an outage adequacy replay. ``BatteryLimits.battery``
also adapts any supported point to the existing fixed-rating Battery API.

A map declares its minimum supported averaging interval. Passing a finer
trace raises an error; interpolation does not prove fast-pulse applicability.
Inputs outside temperature or health bounds are rejected, without extrapolation.
The first implementation supplies temperature trajectories; it does not infer
cell temperature from ambient weather or run an electrothermal model. SOC
limits apply explicitly to interpolated capacity; they are not an SOC-dependent
electrochemical power model.

Inventory and ageing
--------------------

Stored kWh stays unchanged when accessible capacity grows. When capacity or
the allowed ceiling shrinks below inventory, ``inventory_removed_kwh`` records
the inaccessible amount. It is not credited as exported electricity or claimed
to be thermal dissipation. An increased reserve never creates stored energy;
discharge stops until inventory exceeds that reserve. The independent balance
is ending inventory minus starting inventory, minus net charged DC energy,
plus explicitly removed inventory.

Use either supplied SOH at each interval start or ``LinearBatteryAgeing``.
The latter is an explicitly parameterized sensitivity: calendar loss per 8,760
hours plus loss per declared reference AC discharge kWh. Age advances while
idle, throughput does not. Its provenance must establish applicability; there
is no universal chemistry model or automatic extrapolation to repeated pulse
duty. A projected health outside the map stops the replay.

Warranty and replacement
------------------------

``BatteryWarranty`` screens supplied calendar, discharged-throughput, peak-power
and temperature terms. Missing terms remain ``not_assessed``. Passing supplied
terms is not a manufacturer's warranty adjudication. Requested power clipped
by the physical envelope is tracked separately from actual warranty exposure.

``BatteryReplacement`` identifies one asset, unique event and interval. It
retires and records old inventory, resets that asset's health/counters, occupies
the full interval, and supplies no useful service during commissioning. The
new asset starts empty and receives only declared external commissioning energy,
including auxiliaries and charging losses. Impossible commissioning energy is
rejected. Capital cost is exported once as an event for existing lifecycle
accounting; this module does not introduce another financing or NPV model.

Outage results assume an available, ideally islanded battery and do not prove
UPS transfer, grid-forming stability, fault protection or an uptime SLA. Hours
before the first deficit are bounded by the input interval resolution. Full
electrical service may fail immediately on power even with ample stored energy.

Source and validation boundaries
--------------------------------

The `public course syllabus <https://bess.courses/courses/powering-ai-data-centers/>`_
and `free ramp-sizing article <https://bess.courses/articles/sizing-bess-for-ai-data-center-load-ramps/>`_
motivate repeated-duty screening. No paid course content or manufacturer map
is reproduced. `BLAST-Lite <https://github.com/NatLabRockies/BLAST-Lite>`_ is a
possible future calibrated adapter, not an installed dependency or a claimed
validation of this synthetic model.

Independent tests cover fixed-map regression against existing dispatch,
hot power derating, identical energy with different peaks, subsecond use within
declared resolution, capacity-fade accounting, idle calendar age, auxiliaries,
unsupported domains, missing warranty evidence and non-free replacement charge.

.. automodule:: datacenter_simulator.models.battery_envelope
   :members:

.. automodule:: datacenter_simulator.methods.battery_envelope
   :members:
