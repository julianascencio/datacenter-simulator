"""
Flexible connections without losing useful work or backup inventory
===================================================================

**Level:** Advanced

Compare a declared firm baseline, workload flexibility, battery support and
their combination at the same facility meter. All numerical inputs are synthetic.
The jobs preserve useful output and declared quality, and every feasible storage
plan returns to its initial kWh. An infeasible case receives no assumed savings.
"""

import matplotlib.pyplot as plt
import pandas as pd

from datacenter_simulator.analysis.flexible_connection import export_flexible_connection_study

# %%
# Step 1: Replay the evidence-qualified offline inputs
# ----------------------------------------------------
# The exported inputs include connection terms, source provenance, comparable
# job modes, battery capability and protected backup. Replace declared assumptions
# with supported operational evidence before interpreting a site-specific result.
comparison = export_flexible_connection_study("outputs/flexible-connection")
print(
    comparison[
        [
            "feasible",
            "completed_useful_units",
            "electricity_saving",
            "activation_payment",
            "rebound_kwh",
        ]
    ].to_string()
)

# %%
# Step 2: Inspect the event and post-event meter response
# -------------------------------------------------------
# The storage-only case consumes more total electricity because its final
# inventory is restored and losses/auxiliaries are charged to the meter. Work
# shifting creates a later peak; the synthetic slower mode also changes work
# energy, so its saving cannot be attributed to deferral alone.
fig, ax = plt.subplots(figsize=(9, 4), layout="constrained")
for name in ("firm", "workload", "bess", "combined"):
    trace = pd.read_csv(f"outputs/flexible-connection/{name}_dispatch.csv")
    ax.step(range(len(trace)), trace.grid_import_kw, where="post", label=name)
ax.step(
    range(len(trace)),
    trace.grid_limit_kw,
    where="post",
    linestyle="--",
    color="black",
    label="flexible import envelope",
)
ax.set(xlabel="Interval start (hours)", ylabel="Facility grid import (kW)")
ax.legend(ncols=2)
plt.show()

# %%
# Step 3: Verify shared inventory and complete useful work
# --------------------------------------------------------
# Reservations are physical inventory and power bounds, not earned delivery.
# Economic dispatch must preserve the backup floor at both interval boundaries.
# The unsuccessful workload-only case reports outstanding work and no benefit.
trace = pd.read_csv("outputs/flexible-connection/bess_dispatch.csv")
bounds = pd.read_csv("outputs/flexible-connection/bess_storage_bounds.csv")
fig, axes = plt.subplots(1, 2, figsize=(10, 4), layout="constrained")
axes[0].step(
    range(1, len(trace) + 1), trace.battery_energy_kwh, where="post", label="stored energy"
)
axes[0].step(
    range(1, len(trace) + 1),
    bounds.minimum_energy_kwh,
    where="post",
    linestyle="--",
    label="protected backup + minimum SOC",
)
axes[0].set(xlabel="End of interval (hours)", ylabel="Stored energy (kWh)")
axes[0].legend()
comparison[["completed_useful_units", "outstanding_useful_units"]].plot.bar(
    stacked=True, ax=axes[1], rot=35, color=["#267d8e", "#b95b39"]
)
axes[1].set(xlabel="", ylabel="Required useful work units")
plt.show()

# %%
# Step 4: Test duration and service availability assumptions
# ----------------------------------------------------------
# These sensitivities use a 15 kW event cap and no separately paid reduction.
# Longer restrictions leave less time for completion and recharge. They do not
# silently relax the job deadline, protected backup or final battery inventory.
sensitivity = pd.read_csv("outputs/flexible-connection/sensitivities.csv")
fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
for (flexible, available), group in sensitivity.groupby(["workload_flexible", "bess_available"]):
    label = f"Flexible jobs={flexible}, BESS={available}"
    ax.plot(group.event_duration_hours, group.feasible.astype(int), marker="o", label=label)
ax.set(
    xlabel="Constrained event duration (hours)",
    ylabel="All service constraints feasible",
    yticks=[0, 1],
    yticklabels=["No", "Yes"],
)
ax.legend()
plt.show()
