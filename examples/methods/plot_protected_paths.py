"""Protected paths and one shared spare
=====================================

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
