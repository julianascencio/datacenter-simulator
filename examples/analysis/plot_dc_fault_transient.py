"""
DC fault coupling, control delay and isolation energy
=====================================================

**Level:** Advanced | **Subject:** Bounded lumped circuit transients

Original synthetic 800 V circuits compare immediate and delayed current limiting.
The upstream breaker does not remove a downstream capacitor's stored energy.
An explicitly assumed absorbing clamp accounts for interrupted inductive energy.
See :doc:`../../user_guide/dc_fault_transient` for equations and limits.
"""

from pathlib import Path

import matplotlib.pyplot as plt

from datacenter_simulator.analysis.dc_fault import fault_study

results = fault_study(Path("outputs/dc-fault"))
for name, result in results.items():
    print(name, result.summary)

# %%
# Step 1: Compare actual bus voltage and instantaneous source current
# -------------------------------------------------------------------
# Source energy uses the solved bus voltage, not independent nominal-voltage
# multiplication. Duplicate event timestamps preserve both sides of changes.
fig, axes = plt.subplots(2, 1, figsize=(9, 6), sharex=True, layout="constrained")
for name, result in results.items():
    f = result.timeseries
    axes[0].plot(f.time_s * 1000, f.bus_voltage_v, label=name)
    axes[1].plot(f.time_s * 1000, f.pcs_current_a, label=name)
axes[0].set(ylabel="Fault-bus voltage [V]", title="Synthetic coupled fault bus")
axes[1].set(xlabel="Time after fault [ms]", ylabel="Source current [A]")
axes[0].legend()

# %%
# Step 2: Follow energy through isolation
# ---------------------------------------
# Capacitance behind the open upstream breaker remains charged. The local rack
# capacitor remains connected. Magnetic energy enters the declared clamp sink.
f = results["delayed_limit"].timeseries
fig, axes = plt.subplots(2, 1, figsize=(9, 6), sharex=True, layout="constrained")
axes[0].plot(f.time_s * 1000, f.upstream_voltage_v, label="Upstream capacitor")
axes[0].plot(f.time_s * 1000, f.rack_voltage_v, label="Local rack capacitor")
axes[0].axvline(1.5, color="gray", linestyle="--", label="Upstream isolation")
axes[0].set(ylabel="Capacitor voltage [V]")
for column in ("stored_energy_j", "fault_energy_j", "branch_resistor_energy_j", "clamp_absorbed_j"):
    axes[1].plot(f.time_s * 1000, f[column], label=column.replace("_", " "))
axes[1].set(xlabel="Time after fault [ms]", ylabel="Energy [J]")
axes[0].legend()
axes[1].legend(fontsize=8)
