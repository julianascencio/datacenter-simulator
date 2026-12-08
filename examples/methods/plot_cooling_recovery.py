"""Protected cooling and recovery after an outage
==============================================

**Level:** Advanced | **Subject:** UPS inventory, local cooling and thermal service

All parameters below are synthetic. A 30 kW terminal load heats a 100 kJ/K
adiabatic zone by exactly 3 K in 10 seconds. The outage comparison then adds a
6 kW pump, a finite battery, a four-second cooling restart delay and a declared
cooling ramp. These are screening scenarios, not equipment performance claims.
"""

import matplotlib.pyplot as plt

from datacenter_simulator.methods.cooling import ThermalZone
from datacenter_simulator.methods.cooling_recovery import (
    CoolingAuxiliary,
    ZoneCoolingCircuit,
    simulate_cooling_recovery,
)
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.ups_sequence import UPSConfig, UPSInput
from datacenter_simulator.methods.workloads import ComputeDevice, Job, JobPhase
from datacenter_simulator.models.devices import Electrical

# %%
# Step 1: verify thermal arithmetic before adding recovery controls
# -----------------------------------------------------------------
# With no heat loss or cooling, energy conservation gives 30*10/100 = 3 K.
# The explicit ideal delivery/UPS efficiencies isolate that benchmark.
config = UPSConfig(100, 100, inverter_efficiency=1, rectifier_efficiency=1, recharge_limit_kw=10)
battery = Battery(0.1, 10, 100, 1, 1, 0, 1, 1)
benchmark = simulate_cooling_recovery(
    [ComputeDevice("rack", Electrical(48, 30, 30), 0, ThermalZone(100, 0), throttle_c=100)],
    [],
    [],
    [],
    config,
    battery,
    [UPSInput(0, 100)],
    duration_s=10,
    step_s=10,
)
assert abs(benchmark.zones.iloc[-1].temperature_c - 27) < 1e-10
print("Adiabatic temperature after 10 s:", benchmark.zones.iloc[-1].temperature_c, "C")

# %%
# Step 2: compare the same IT job with protected and utility-only cooling
# -----------------------------------------------------------------------
# The protected pump draws from the same battery as IT. On recovery, a circuit
# needs four continuously powered seconds before its 20 kW/s thermal ramp starts.
# Its 60 kW cooling capacity serves only the named rack; it is not campus capacity.
runs = {}
for protected in (True, False):
    name = "Protected pump" if protected else "Utility-only pump"
    runs[name] = simulate_cooling_recovery(
        [ComputeDevice("rack", Electrical(48, 10, 30), 0, ThermalZone(100, 0), throttle_c=26)],
        [Job("training", "rack", (JobPhase("compute", 24),), deadline_s=28)],
        [CoolingAuxiliary("pump", 6, protected)],
        [ZoneCoolingCircuit("cdu", ("rack",), ("pump",), 60, restart_delay_s=4, ramp_kw_per_s=20)],
        config,
        battery,
        [UPSInput(0, 0), UPSInput(12, 100)],
        duration_s=30,
        step_s=0.25,
        temperature_limit_c=26,
    )
    print(name, runs[name].summary)
    print(runs[name].jobs.to_json(orient="records", indent=2))

fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
for name, result in runs.items():
    ax.plot(result.zones.time_s + result.zones.duration_s, result.zones.temperature_c, label=name)
ax.axhline(26, color="black", linestyle="--", label="Declared screening limit")
ax.axvline(12, color="grey", linestyle=":", label="Utility return")
ax.set(
    xlabel="Time (s)",
    ylabel="Lumped zone temperature (C)",
    title="Thermal recovery can lag electrical recovery",
)
ax.legend()

# %%
# Step 3: inspect the finite electrical inventory and interruptions separately
# ----------------------------------------------------------------------------
# The figures separate thermal exposure from actual electrical service loss.
# Recharge is limited to 10 kW and uses accepted source headroom. It never resets
# inventory. The temperature-dependent workload feedback is held per 0.25 s step;
# refine that setting for a sensitivity study of a particular declared scenario.
fig, axes = plt.subplots(2, 1, figsize=(8, 6), sharex=True, layout="constrained")
for name, result in runs.items():
    frame = result.electrical
    axes[0].plot(frame.time_s + frame.duration_s, frame.battery_energy_kwh, label=name)
    it = result.loads.loc[~result.loads.auxiliary]
    axes[1].step(it.time_s, it.service_interruption_kw, where="post", label=name)
axes[0].set(ylabel="Stored battery energy (kWh)")
axes[1].set(xlabel="Time (s)", ylabel="IT interruption (kW)")
for ax in axes:
    ax.axvline(12, color="grey", linestyle=":")
    ax.legend()
