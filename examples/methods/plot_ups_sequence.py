"""One battery through outage, pickup and recovery
===============================================

**Level:** Advanced | **Subject:** UPS transitions and one finite battery

Synthetic accepted-generator trajectory, not a generator starting simulation.
A second outage uses the energy left after a short, input-limited recharge.
"""

import matplotlib.pyplot as plt

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.ups_sequence import (
    UPSConfig,
    UPSInput,
    UPSLoad,
    simulate_ups_sequence,
)

# %%
# Step 1: replay a declared outage, staged input and utility recovery
# -------------------------------------------------------------------
# Input points are already accepted AC capacities. The controller adds
# qualification and transfer delays while preserving one battery inventory.
result = simulate_ups_sequence(
    UPSConfig(
        100,
        100,
        recharge_limit_kw=20,
        utility_qualification_s=3,
        source_transfer_s=1,
        retransfer_delay_s=1,
    ),
    Battery(1, 20, 100, initial_soc=0.9),
    [UPSLoad("it", 60), UPSLoad("pump", 5, priority=-1, auxiliary=True)],
    [
        UPSInput(0, 100),
        UPSInput(5, 0),
        UPSInput(15, 0, 30),
        UPSInput(20, 0, 100),
        UPSInput(25, 100, 100),
        UPSInput(40, 0),
    ],
    duration_s=65,
    step_s=1,
)
print(result.events.to_json(orient="records", indent=2))
print(result.summary)
fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
result.timeline.plot(x="time_s", y=["utility_kw", "generator_kw", "battery_discharge_kw"], ax=ax)
ax.set(xlabel="Time (s)", ylabel="Power at named boundary (kW)")

# %%
# Step 2: inspect recovery headroom and the energy left for a second outage
# -------------------------------------------------------------------------
# Source headroom after protected loads limits charging. A return transition
# never resets stored energy; a second outage spends only the remaining stock.
fig, axes = plt.subplots(2, 1, sharex=True, figsize=(8, 6), layout="constrained")
result.timeline.plot(x="time_s", y="battery_energy_kwh", ax=axes[0])
result.timeline.plot(x="time_s", y=["battery_charge_kw", "protected_unserved_kw"], ax=axes[1])
axes[0].set_ylabel("Stored energy (kWh)")
axes[1].set(xlabel="Time (s)", ylabel="Charge / unserved output (kW)")
