:orphan:

Protected distribution paths
============================

``methods.protected_paths`` adds an operational layer to the existing modular
capacity and A/B contingency tools. A directed single-line network explicitly
connects sources, switches, breakers, bypasses, converters, buses and loads.
It determines permitted routes and allocates delivered usable kW once across
all consumers. It does not solve voltages, protection selectivity, transfer
transients or reliability probabilities, and does not award Tier certification.

Allocation and boundaries
-------------------------

``allocate_protected_paths`` maximizes served demand in ascending
``(priority, load id)`` order. Later loads may reroute earlier allocations while
preserving their delivered capacity. Route ties follow a declared deterministic
order. Node and link capacities constrain the sum of all route flows, so a
60 kW shared spare can cover either of two 40 kW requests but only 60 kW of their
simultaneous 80 kW demand. The SciPy linear program conserves flow on each route.

``DistributionState`` distinguishes failed components, maintenance isolation
and open switches. An isolated component blocks every route through it,
including a bypass. ``capacity_overrides_kw`` accepts externally calculated
usable/derated capacities at the same delivered-kW boundary, without inventing
converter performance. It cannot exceed a declared nameplate limit.

The result includes load service, all candidate routes with blocking reasons,
and shared resource usage/saturation. ``common_components`` identifies
single-component cuts present in every potential route. Hidden geographic,
control and protection common causes require explicit failure-dependency
labels. Component/link identities are globally unique; disconnected equipment,
unknown endpoints and ambiguous parallel edges are rejected. Separate parallel
breakers should be separate components. Simple path enumeration has an explicit
size guard; this screening model is not intended for large transmission graphs.

``network_from_power_feeds`` adapts existing ``PowerFeed`` / ``CriticalRack``
capacities and common-failure labels. Existing ``simulate_contingencies`` remains
available for simple time-domain cases. The new allocator alone does not model
transfer gaps, finite batteries or automatic failback.

Validation and example
----------------------

Run ``python examples/methods/plot_protected_paths.py`` offline. Its tables are
machine readable through Pandas ``to_json`` / ``to_csv``. Focused tests manually
enumerate paths and verify common-bus cuts, independent routes, bypass isolation,
shared-spare allocation, link/converter limits, and rerouting that avoids
stranding a second load. The example is synthetic, not a reconstruction of any
commercial course's diagrams.

Uptime Institute's public explanation distinguishes redundant capacity,
concurrent maintainability and fault tolerance, and does not assign predicted
annual downtime to Tier levels:
https://journal.uptimeinstitute.com/explaining-uptime-institutes-tier-classification-system/

.. automodule:: datacenter_simulator.methods.protected_paths
   :members:
