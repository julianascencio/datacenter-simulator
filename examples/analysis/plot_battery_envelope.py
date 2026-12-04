"""
When a nominal battery rating cannot deliver the required service
================================================================

**Level:** Intermediate

Compare a synthetic 100 kWh battery at nominal conditions, supplied high
temperature, and reduced health. The absolute operating map already contains
temperature and health derates. Inspect the energy removed from accessible
inventory, conversion/auxiliary losses, and power-limited service shortfall.
No numerical value represents a manufacturer warranty or calibrated lifetime.
"""

import matplotlib.pyplot as plt

from datacenter_simulator.analysis.battery_envelope import export_battery_envelope_study

comparison = export_battery_envelope_study("outputs/battery-envelope")
print(comparison.to_string())

# %%
# The first deficit occurs immediately in the hot case because its supplied
# power limit is below demand. The aged case can meet the power request, but
# for fewer intervals. Backup time is reported at the input interval resolution.
fig, axes = plt.subplots(1, 2, figsize=(10, 4), layout="constrained")
comparison["unserved_kwh"].plot.bar(ax=axes[0], rot=0, color="#b95b39")
axes[0].set(ylabel="Unserved facility + auxiliary energy (kWh)", xlabel="")
comparison["first_shortfall_after_hours"].plot.bar(ax=axes[1], rot=0, color="#267d8e")
axes[1].set(ylabel="Hours before first deficit interval", xlabel="")
plt.show()
