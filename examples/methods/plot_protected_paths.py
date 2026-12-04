"""Protected paths and one shared spare
=====================================

**Level:** Intermediate | **Subject:** protected paths and shared capacity

An original synthetic single-line fixture compares either 40 kW load requesting
one 60 kW spare, then both requesting it. Capacity cannot be counted twice.
"""

import matplotlib.pyplot as plt

from datacenter_simulator.methods.protected_paths import (
    DistributionComponent,
    DistributionLink,
    DistributionNetwork,
    ProtectedDemand,
    allocate_protected_paths,
)

# %%
# Step 1: allocate two loads against one physical spare
# ----------------------------------------------------
# A source-to-load path establishes eligibility. Both paths consume the same
# source's rating, so their combined allocation is at most 60 kW.
network = DistributionNetwork(
    (
        DistributionComponent("spare", "source", 60),
        DistributionComponent("rack_a", "load"),
        DistributionComponent("rack_b", "load"),
    ),
    (DistributionLink("feed_a", "spare", "rack_a"), DistributionLink("feed_b", "spare", "rack_b")),
)
result = allocate_protected_paths(
    network, [ProtectedDemand("rack_a", 40), ProtectedDemand("rack_b", 40)]
)
print(result.loads.to_json(orient="records", indent=2))
print(result.paths.to_json(orient="records", indent=2))
ax = result.loads.set_index("load")[["served_kw", "unserved_kw"]].plot.bar(stacked=True)
ax.set(ylabel="Delivered output power (kW)", title="Two loads share one 60 kW spare")
plt.tight_layout()


# %%
# Step 2: compare individual and simultaneous contingency requests
# ----------------------------------------------------------------
# Each individual 40 kW load fits. Both together need 80 kW, so 20 kW remains
# unserved. A redundancy label does not create another 60 kW source.
scenarios = {"Rack A only": (40, 0), "Rack B only": (0, 40), "Both racks": (40, 40)}
delivered, missing = [], []
for first, second in scenarios.values():
    allocation = allocate_protected_paths(
        network, [ProtectedDemand("rack_a", first), ProtectedDemand("rack_b", second)]
    )
    delivered.append(allocation.served_kw)
    missing.append(first + second - allocation.served_kw)
assert delivered == [40, 40, 60]
fig, ax = plt.subplots(figsize=(7, 4), layout="constrained")
ax.bar(list(scenarios), delivered, label="Delivered")
ax.bar(list(scenarios), missing, bottom=delivered, label="Unserved")
ax.axhline(60, color="black", linestyle="--", label="One physical spare")
ax.set(ylabel="Total requested output power (kW)", title="Simultaneous demand shares one limit")
ax.legend()
