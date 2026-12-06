"""
Windows inference benchmark: frozen calibration and held-out evidence
=====================================================================

Level: Intermediate

**Evidence: synthetic software-verification fixture only.** This example does
not initialize NVML/CUDA, run inference, download a model, or report RTX 4090
performance. Real acquisition commands are in
:doc:`/user_guide/windows_gpu_benchmark`.

Step 1 — Run the complete offline workflow with clearly labelled fixtures
-------------------------------------------------------------------------

The demonstration writes raw fixture traces, freezes calibration before the
held-out phase, and uses the same validation entry points as a real campaign.
Calibration windows and held-out windows have distinct identities and times.
The temporary files are discarded after the example has read the reports.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import matplotlib.pyplot as plt
import pandas as pd

from datacenter_simulator.workstation_benchmark.demo import offline_demo

with TemporaryDirectory(prefix="synthetic-windows-benchmark-") as temporary:
    result = offline_demo(Path(temporary) / "campaign")

windows = pd.DataFrame(result["windows"])
print("SYNTHETIC fixture; no workstation or independent meter was used.")
print(json.dumps(result["summary"], indent=2))

# %%
# Step 2 — Inspect all repetitions instead of selecting the best run
# ------------------------------------------------------------------
# Energy per completed task uses the actual completed-work denominator. Failed
# work must never inflate that denominator. These invented values exercise the
# report and are not estimates of RTX 4090 efficiency.

cases = sorted(windows.case_id.unique())
fig, axes = plt.subplots(
    len(cases), 1, figsize=(9, 3 * len(cases)), squeeze=False, layout="constrained"
)
for axis, case in zip(axes[:, 0], cases, strict=True):
    selected = windows[windows.case_id == case]
    for role, marker in (("calibration", "o"), ("validation", "s")):
        rows = selected[selected.role == role].sort_values("repeat")
        axis.plot(rows["repeat"], rows.j_per_task, marker=marker, label=role)
    axis.set(
        xlabel="Predeclared repetition",
        ylabel="Synthetic J / completed task",
        title=f"SYNTHETIC • {case}",
    )
    axis.set_xticks(sorted(selected["repeat"].unique()))
    axis.legend()

# %%
# Step 3 — Keep the useful-work denominator visible
# -------------------------------------------------
# Summed joules divided by summed completed tasks is the pooled energy per task.
# An unweighted average of window ratios answers a different question when task
# counts differ. Different workload cases remain separate throughout fitting.

totals = windows.groupby(["case_id", "role"], sort=True).agg(
    energy_j=("energy_j", "sum"), completed_tasks=("completed_tasks", "sum")
)
totals["pooled_j_per_task"] = totals.energy_j / totals.completed_tasks
print("SYNTHETIC totals by workload case and phase:")
print(totals.to_string())
fig, axis = plt.subplots(figsize=(9, 4), layout="constrained")
totals.completed_tasks.unstack("role").plot.bar(ax=axis, rot=0)
axis.set(
    xlabel="Fixed workload case",
    ylabel="Synthetic completed tasks",
    title="SYNTHETIC useful work • all repetitions retained",
)

# %%
# Interpret the scope correctly
# -----------------------------
# A held-out NVML result tests the frozen predictor against later NVML windows.
# It is not independent hardware validation: both stages use the GPU's telemetry.
# Independent board metering must cover the same physical GPU scope. A workstation
# wall meter reports a different boundary and is reported separately.
#
# The hardware kit records genuine readings only when explicitly run by the
# workstation owner. The gallery remains synthetic even if it runs on a GPU host.

plt.show()
