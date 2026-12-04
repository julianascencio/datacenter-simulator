"""
How do correlated loads pass through several physical buffers?
==============================================================

**Level:** Intermediate

Step 1: Hold useful work and load energy fixed while changing cohort phases.

Eight synthetic cases compare common/diverse timing with no, local, site and
three-layer coordinated buffering. Controller delays, actuator response, finite
inventory, losses and explicit recharge remain visible. Coordinated here means
a causal chain of controllers, not a globally optimized policy. See
:doc:`../../user_guide/buffering` for boundaries and replay instructions.
"""

import json
from dataclasses import asdict, replace
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

from datacenter_simulator.methods.buffering import aggregate_cohorts, pulse_trace, replay_buffers
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.buffering import BufferLayer, Cohort, SamplingSpec

dt = 0.25
pulse = pulse_trace(period_steps=20, on_steps=10, cycles=6, peak_kw=150, idle_kw=50)
common = Cohort("workers", pulse, count=2, phase_offset_steps=10, work_units_per_trace=600)
diverse = replace(common, timing="independent", independent_offsets_steps=(0, 10))
local = BufferLayer(
    "local",
    "rack-storage",
    "workload_bus",
    "ups_bus",
    Battery(0.25, 150, 200, 0.95, 0.95),
    40,
    measurement_delay_s=0.25,
    actuator_tau_s=0.1,
    auxiliary_kw=0.2,
    recharge_policy="target_soc",
    recharge_tau_s=10,
)
ups = BufferLayer(
    "ups",
    "ups-storage",
    "ups_bus",
    "site_bus",
    Battery(0.8, 200, 200, 0.96, 0.96),
    30,
    measurement_delay_s=0.25,
    actuator_tau_s=0.2,
    auxiliary_kw=0.4,
    recharge_policy="target_soc",
    recharge_tau_s=15,
)
site = BufferLayer(
    "site",
    "site-storage",
    "site_bus",
    "facility_meter",
    Battery(2, 300, 300, 0.94, 0.94),
    25,
    measurement_delay_s=0.5,
    command_delay_s=0.25,
    actuator_tau_s=0.5,
    auxiliary_kw=0.6,
    recharge_policy="target_soc",
    recharge_tau_s=20,
)
architectures = {
    "none": (),
    "local": (replace(local, upstream_boundary="facility_meter"),),
    "site": (replace(site, measurement_boundary="workload_bus"),),
    "coordinated": (local, ups, site),
}
sampling = SamplingSpec(shortest_event_s=2.5, acquisition_interval_s=dt)
output = Path("outputs/layered-buffering")
output.mkdir(parents=True, exist_ok=True)
fig, axes = plt.subplots(2, 1, figsize=(10, 7), sharex=True, layout="constrained")
results = {}
summaries = []
configurations = {}
for ax, (timing, cohort) in zip(axes, (("common", common), ("diverse", diverse)), strict=True):
    aggregate = aggregate_cohorts([cohort], dt_seconds=dt)
    aggregate.profile.to_csv(output / f"{timing}_profile.csv", index=False)
    aggregate.cohorts.to_csv(output / f"{timing}_cohorts.csv", index=False)
    for architecture, layers in architectures.items():
        name = f"{timing}-{architecture}"
        result = replay_buffers(
            aggregate.profile, layers, input_boundary="workload_bus", sampling=sampling
        )
        results[name] = result
        result.timeseries.to_csv(output / f"{name}.csv", index=False)
        result.layers.to_csv(output / f"{name}_layers.csv", index=False)
        summaries.append(
            {
                "case": name,
                "useful_work_units": aggregate.summary["useful_work_units"],
                **result.summary,
            }
        )
        configurations[name] = {
            "cohorts": [asdict(cohort)],
            "dt_seconds": dt,
            "layers": [asdict(layer) for layer in layers],
            "sampling": asdict(sampling),
            "input_boundary": "workload_bus",
        }
        ax.step(
            result.timeseries.time_s,
            result.timeseries.upstream_kw,
            where="post",
            label=architecture,
        )
    ax.set(
        ylabel="Upstream interval mean (kW)",
        title=f"{timing.capitalize()} timing: identical load energy and useful work",
    )
    ax.legend(ncols=4)
axes[-1].set(xlabel="Interval start (s)")
fig2, (inventory_ax, heat_ax) = plt.subplots(2, 1, figsize=(10, 7), layout="constrained")
for layer_name, frame in results["common-coordinated"].layers.groupby("layer"):
    inventory_ax.plot(frame.time_s + dt, frame.energy_end_kwh, label=layer_name)
inventory_ax.set(
    xlabel="Interval end (s)",
    ylabel="Inventory (kWh)",
    title="Finite physical inventories are separate, with no free terminal reset",
)
inventory_ax.legend()
summary = pd.DataFrame(summaries)
heat_ax.bar(summary.case, summary.storage_loss_kwh, label="Storage losses")
heat_ax.bar(
    summary.case,
    summary.auxiliary_energy_kwh,
    bottom=summary.storage_loss_kwh,
    label="Auxiliary energy",
)
heat_ax.set(
    ylabel="Accounted heat (kWh)",
    title="Each layer contributes its own losses and auxiliary load once",
)
heat_ax.tick_params(axis="x", labelrotation=25)
heat_ax.legend()
summary.to_csv(output / "summary.csv", index=False)
fig.savefig(output / "upstream_comparison.png", dpi=140)
fig2.savefig(output / "inventory_and_heat.png", dpi=140)
(output / "inputs.json").write_text(json.dumps(configurations, indent=2) + "\n")
(output / "provenance.json").write_text(
    json.dumps(
        {
            "parameters": "synthetic pulses, batteries and controls; no manufacturer calibration",
            "boundary": "named kW interfaces with ideal wires; kWh inventory",
            "semantics": "held intervals; controllers observe instantaneous interval starts",
            "comparison": "equal work and load energy; depletion and losses reported separately",
            "policy": "no workload shedding, dummy load, feed-forward or global optimization",
            "negative_residual": "export is reported; upstream grid acceptance is not established",
            "issue": "https://github.com/julianascencio/datacenter-simulator/issues/50",
        },
        indent=2,
    )
    + "\n"
)
print(
    summary[
        [
            "case",
            "upstream_peak_start_kw",
            "upstream_peak_interval_mean_kw",
            "unmet_support_kwh",
            "net_inventory_depletion_kwh",
        ]
    ].to_string(index=False)
)
plt.show()
