"""
Training power stabilization
============================

**Level:** Intermediate

Step 1. Build a periodic GPU load and compare the resulting grid traces.

Compare a static GPU floor and cyclic storage on a synthetic 1 Hz training job.
See docs/training_power.md for equations and limits.
"""

import matplotlib.pyplot as plt
import numpy as np

from datacenter_simulator.training_power import gpu_floor, metrics, size_buffer

dt = 0.01
t = np.arange(1000) * dt
gpu = np.where(np.arange(t.size) % 100 < 80, 80.0, 40.0)
raw = 20 + gpu
ideal = size_buffer(raw, dt)
late = size_buffer(raw, dt, delay_steps=5)
cases = {
    "Raw": raw,
    "75% floor": 20 + gpu_floor(gpu, 80, 0.75),
    "Buffer": ideal.grid_mw,
    "50 ms delay": late.grid_mw,
}
fig, axes = plt.subplots(2, 1, sharex=True, figsize=(9, 5), layout="constrained")
for label, p in cases.items():
    print(label, metrics(p, dt))
    axes[0].step(t, p, where="post", label=label)
print(
    "Converter MW",
    ideal.converter_mw,
    "usable kWh",
    ideal.usable_kwh,
    "loss kWh per 10 s",
    ideal.losses_kwh,
)
axes[0].legend(ncol=2)
axes[0].set_ylabel("Grid import (MW)")
axes[1].plot(np.arange(t.size + 1) * dt, ideal.stored_kwh)
axes[1].set(xlabel="Time (s)", ylabel="Stored energy (kWh)", xlim=(0, 3))
plt.show()

# %%
# Step 2. Compare the peak import against the original site demand.
fig, ax = plt.subplots(figsize=(8, 3), layout="constrained")
ax.bar(list(cases), [p.max() for p in cases.values()])
ax.axhline(raw.max(), color="black", linestyle="--")
ax.set_ylabel("Peak import (MW)")
plt.show()
