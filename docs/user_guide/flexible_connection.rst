:orphan:

Flexible connections, useful work and shared battery reservations
=================================================================

Run the completely offline study::

   python -m datacenter_simulator.analysis.flexible_connection --output outputs/flexible-connection

Replay an edited export with ``--inputs outputs/flexible-connection/inputs.json``.
The study compares firm service, flexible workloads, BESS support and their
combination. A fifth case fixes the original jobs and removes battery support;
its constrained service is infeasible and receives no savings or programme
revenue. CSV exports retain jobs, event obligations, dispatch, reservations and
remaining capability. ``results.json`` preserves unavailable results as null,
and ``provenance.json`` separates references from numerical assumptions.

What the comparison guarantees
------------------------------

``FlexibleJob`` declares useful work, release/deadline, one physical resource
and quality-equivalent ``WorkMode`` alternatives. The first mode at the earliest
available start defines the explicit no-BESS baseline. Jobs are nonpreemptive;
choices reserve their resource for every interval, including a partial final
interval. A slower mode changes elapsed processing time and power, while useful
output and the declared quality remain identical. Its rate/power relation must
come from supplied measurements or be labelled illustrative. No universal DVFS
curve or workload equivalence is inferred.

This uses the existing ``DemandOption`` and ``optimize_dispatch`` MILP. Exactly
one choice completes each required job. Inflexible jobs retain their baseline
choice. The optimizer cannot turn arbitrary load shedding into deferred work.
An unsolved case reports unallocated outstanding work, not observed permanent
loss: no schedule has been executed. Feasible cases have zero outstanding and
permanently unserved work. Invalid baseline definitions raise an error instead
of quietly choosing a more favorable comparison.

Every feasible storage plan has exactly equal initial and final kWh. Work that
is merely postponed and energy borrowed from an initial battery cannot appear
as an energy saving. Electricity costs include generation, explicit facility
auxiliaries, battery auxiliaries and conversion loss. PUE multiplies base and
incremental IT once; separate auxiliaries are additional, so a supplied PUE must
exclude those separately entered loads. All commercial inputs share one user
currency. The scope is operating contribution, not connection capital NPV or
market qualification. No-BESS variants do not assess battery backup obligations;
their comparison concerns equivalent useful work and the connection event.

Connection terms and information timing
---------------------------------------

``FlexibleConnection`` contains firm capacity, requested meter reductions,
notice/response timing, event duration/count/cumulative limits, recovery caps
and explicitly assumed payments/shortfall costs. Slots are interval starts;
event and recovery end slots are exclusive. Input powers are interval averages
on one exact timezone-aware timeline. Every event and its complete recovery
window must fit the supplied service horizon.

The offline planner decides at slot zero and accepts only already announced
events. A later announcement is ineligible for that planning run, avoiding
clairvoyant charging or job movements. A new decision requires rebased inputs
with actual inventory and remaining jobs. Minimum notice is assessed from
announcement to event start; the declared control-response time must fit before
the response deadline. This is eligibility under supplied timing assumptions,
not an electromagnetic or controller-delay simulation.

Concurrent grid events use the most restrictive import cap and maximum requested
reduction in each interval. Cumulative hours and settlement use the interval
union; event-table views cannot be added to double-count delivery. Overlap is
rejected unless explicitly permitted. Recovery caps constrain the same facility
meter, including queued jobs and battery recharge. All contractual reductions
are hard constraints here; unmet promises make the plan infeasible rather than
earning payment for an incomplete programme.

The meter equation is generation plus import plus discharge equals facility
demand plus battery charge, with explicit conversion losses in the separate
inventory equation. Exports distinguish contracted, accepted and delivered
reductions. Available interval capability is evaluated at the selected
schedule's actual SOC and remaining converter/energy envelope. It is not a second
simultaneous commitment or a maximum sustainable duration claim. The scheduled
dispatch establishes duration compliance. ``rebound_kwh`` counts extra meter
import outside active events after the first event ends. Earlier anticipatory
imports and total non-event extra imports are separate fields; explicit recovery
window rebound is also exported. This separates preparation from post-event peaks.

One physical asset and a shared reserve ledger
----------------------------------------------

``BatteryCommitment`` declares an asset, service, interval window, charge and
discharge kW, usable bus kWh, activation duration, priority and provenance.
Empty ``exclusive_group`` means simultaneous obligations. Members of one named
group are explicitly alternative contingencies; the ledger protects the maximum
per dimension within the group and sums across groups. This conservative policy
does not assume opposite active/reactive requests cancel.

``compile_battery_reservations`` admits whole commitments in descending priority
and then ID order. A lower-priority obligation that exceeds joint MW, MWh or
converter capability is rejected with a reason; it never silently borrows another
service's allocation. Admission checks physical capacity, not readiness of the
actual SOC. Independent technical fit, acceptance and actual delivery remain
separate fields. Unactivated services have missing delivery rather than a
fictional fulfilled obligation.

For discharge-bus energy :math:`E_d`, charging-bus energy :math:`E_c`, efficiencies
:math:`\eta_d,\eta_c` and the physical stored-energy limits, the protected region is

.. math::

   E_{\min,protected}=E_{\min}+\frac{E_d+E_{aux}}{\eta_d},
   \qquad E_{\max,protected}=E_{\max}-\eta_c E_c.

Auxiliary autonomy is protected once for the longest simultaneously reserved
discharge activation. Charging headroom is a real ceiling, not just another
discharge reserve. Remaining power also protects both directions independently.
The optional ``storage_bounds`` extension narrows the existing dispatch MILP;
reserve inventory is enforced at both beginning and end of an interval, so cheap
energy arriving during an activation cannot substitute for pre-event readiness.

Supply a qualified operating point through ``BatteryLimits.battery`` or a bounded
``BatteryEnvelope.lookup`` from the battery-envelope API. Those absolute ratings
already include supplied temperature/health derates. This planner uses a fixed
qualified point and fixed efficiencies, without inventing a thermal trajectory.
Optional timestamped ``converter_capacity_kva`` and ``converter_active_limit_kw``
accept actual-voltage/current capability from a converter model with provenance.
Reserved Q reduces active capability to :math:`\sqrt{S^2-Q^2}`; a further supplied
active-current limit also applies. Pure Q reservations protect capacity; this
energy replay does not validate reactive control, grid formation or fault duty.

Activation and recharge from actual state
-----------------------------------------

``replay_reserved_activation`` takes actual pre-event stored kWh. A full nameplate
battery is never substituted. The active service can consume its own allocation;
other simultaneous obligations retain power, discharge inventory and charging
headroom. Mutually exclusive alternatives are released by the explicit scenario
rule. Current auxiliary power belongs to the one shared asset and is counted once
when other discharge commitments remain reserved. Their future auxiliary-energy
autonomy stays protected; releasing duplicated current power does not release
their stored-energy allocation. Conversion and auxiliary demand are accounted for.
A charging activation
requires externally supplied auxiliary energy in addition to its converter target.
Auxiliary demand has priority over useful service. Insufficient available kW or
actual inventory produces explicit served/unserved auxiliary and service fields;
any auxiliary deficit marks a shortfall, including a zero useful-service request.
Actual charge/discharge, external supply, curtailment and inventory residuals allow
the exported terminal-power and stored-energy balances to be reconstructed.

The offline study demonstrates this with a separate critical-backup stress at
the combined schedule's actual SOC. It then uses the existing optimizer to recharge
from the actual ending inventory under the connection/recovery cap. Activated
backup is unavailable during recovery; other obligations remain protected. The
export reports whether its reserve is restored. This stress assesses the declared
critical-service request, not whole-facility continuity or interrupted job recovery;
it is kept outside the normal-operation benefit comparison. Ideal electrical
availability does not establish UPS transfer performance, uptime or island stability.

Evidence, sensitivity and independent checks
--------------------------------------------

The JSON importer requires provenance for connection terms, work modes, facility
profiles, battery capability and obligations. EDI
`#343 <https://github.com/julianascencio/energy-data-insights/issues/343>`_ and
`#339 <https://github.com/julianascencio/energy-data-insights/issues/339>`_ are the
connection-term and demand/supply intake references. The packaged fixture
explicitly declares that no operational contract or trace has been imported.
Populate this same interface with disclosed evidence when available; citing an
issue or report is not calibration. No report demonstration percentage, market
eligibility rule or paid course material supplies the numerical defaults.

The default sensitivity crosses event duration, workload flexibility and BESS
availability. The longer-event cases use a separately declared 15 kW cap with no
paid reduction, and preserve job deadlines, backup and terminal inventory. They
expose infeasibility instead of truncating the recovery horizon.

Independent tests include hand-calculated MW/MWh conflicts, exclusive events,
P/Q/current limits, charge headroom, low actual SOC, start-boundary readiness,
work/quality conservation, exact partial-interval work energy, battery losses,
rebound, inflexible and prolonged service failures, insufficient notices,
overlapping/repeated events, exact replay and provenance retention.

.. automodule:: datacenter_simulator.models.flexible_connection
   :members:

.. automodule:: datacenter_simulator.methods.flexible_connection
   :members:

.. automodule:: datacenter_simulator.methods.battery_reservations
   :members:
