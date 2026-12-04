"""
When a nominal battery rating cannot deliver the required service
=====================================================================

**Level:** Intermediate

Compare a synthetic 100 kWh battery at nominal conditions, supplied high
temperature, and reduced health. The absolute operating map already contains
temperature and health derates. Inspect the energy removed from accessible
inventory, conversion/auxiliary losses, and power-limited service shortfall.
No numerical value represents a manufacturer warranty or calibrated lifetime.
"""

import matplotlib.pyplot as plt
import pandas as pd

from datacenter_simulator.analysis.battery_envelope import export_battery_envelope_study

# %%
# Step 1: Replay the declared operating conditions
# -----------------------------------------------
# The exported inputs are editable and retain the supplied map's provenance.
comparison = export_battery_envelope_study("outputs/battery-envelope")
print(comparison.to_string())

# %%
# Step 2: Compare service delivery
# -------------------------------
# The first deficit occurs immediately in the hot case because its supplied
# power limit is below demand. The aged case can meet the power request, but
# for fewer intervals. Backup time is reported at the input interval resolution.
fig, axes = plt.subplots(1, 2, figsize=(10, 4), layout="constrained")
comparison["unserved_kwh"].plot.bar(ax=axes[0], rot=0, color="#b95b39")
axes[0].set(ylabel="Unserved facility + auxiliary energy (kWh)", xlabel="")
comparison["first_shortfall_after_hours"].plot.bar(ax=axes[1], rot=0, color="#267d8e")
axes[1].set(ylabel="Hours before first deficit interval", xlabel="")
plt.show()

# %%
# Step 3: Inspect accessible inventory through the outage
# ------------------------------------------------------
# Equal initial nameplate SOC does not guarantee equal accessible stored energy.
# The trace distinguishes capacity removed at the operating boundary from the
# subsequent energy used to serve the load and converter/auxiliary losses.
dispatch = pd.read_csv("outputs/battery-envelope/dispatch.csv")
fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
for name, trajectory in dispatch.groupby("scenario", sort=False):
    ax.step(range(1, len(trajectory) + 1), trajectory["energy_end_kwh"], where="post", label=name)
ax.set(xlabel="End of outage interval (hours)", ylabel="Accessible stored energy (kWh)")
ax.legend(title="Supplied operating condition")
plt.show()
