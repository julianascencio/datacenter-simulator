"""
Does the storage smoother integrate a held-load step correctly?
===============================================================

**Level:** Intermediate

Step 1: Compare the integrated interval energy against an independent integral.

An independent exponential integral distinguishes interval-average support
from the filter endpoint. All device and load parameters here are synthetic.
See :doc:`../../user_guide/power_quality` for units and model limits.
"""

import json
from math import exp
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from datacenter_simulator.methods.power_quality import simulate_power_quality
from datacenter_simulator.models.power_quality import EStatcom, WeakGrid

device = EStatcom(
    nominal_energy_mj=1e6,
    charge_efficiency=1,
    discharge_efficiency=1,
    recovery_tau_s=1e12,
    voltage_gain_mvar_per_pu=0,
)
expected = 50 * (1 - exp(-1))
rows = []
for dt in (1.0, 0.1, 0.01):
    time = np.arange(0, 2, dt)
    profile = pd.DataFrame({"time_s": time, "load_mw": np.where(time < 1, 50, 100), "load_mvar": 0})
    result = simulate_power_quality(profile, WeakGrid(scr=100), device)
    rows.append(
        {
            "dt_s": dt,
            "integrated_mj": result.summary["net_storage_depletion_mj"],
            "analytic_mj": expected,
        }
    )
comparison = pd.DataFrame(rows)
print(comparison.to_string(index=False))
print("The 1-second interval needs 31.606 MJ, while its ending support is only 18.394 MW.")
fig, ax = plt.subplots(figsize=(7, 4), layout="constrained")
ax.plot(comparison.dt_s, comparison.integrated_mj, "o-", label="Integrated finite inventory")
ax.axhline(expected, color="#A24B2A", linestyle="--", label="Independent exponential integral")
ax.set(
    xscale="log",
    xlabel="Reporting interval (s)",
    ylabel="Step support energy (MJ)",
    title="Endpoint state and interval energy are different quantities",
)
ax.legend()
within_interval = np.linspace(0, 1, 200)
instantaneous = 50 * np.exp(-within_interval)
fig2, ax2 = plt.subplots(figsize=(7, 4), layout="constrained")
ax2.plot(within_interval, instantaneous, label="Instantaneous exponential support")
ax2.axhline(expected, color="#A24B2A", linestyle="--", label="Interval-average support")
ax2.plot(1, 50 / np.e, "o", label="Endpoint support")
ax2.fill_between(within_interval, instantaneous, alpha=0.15)
ax2.set(
    xlabel="Elapsed time after the step (s)",
    ylabel="Support power (MW)",
    title="The shaded area is energy; the endpoint is a boundary state",
)
ax2.legend()
output = Path("outputs/smoother-interval-energy")
output.mkdir(parents=True, exist_ok=True)
comparison.to_csv(output / "analytic_comparison.csv", index=False)
(output / "provenance.json").write_text(
    json.dumps(
        {
            "parameters": "synthetic",
            "reference": "Integral of 50 exp(-t), t in [0,1]",
            "issue": "https://github.com/julianascencio/datacenter-simulator/issues/49",
            "boundary": "receiving AC PCC; MW interval averages, MJ storage inventory",
        },
        indent=2,
    )
    + "\n"
)
plt.show()
