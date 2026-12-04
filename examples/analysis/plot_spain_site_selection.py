"""
Spain site selection with missing evidence
==========================================

Level: Advanced

Step 1: Define the facility boundary and load an invented country-profile demo.
This example makes no claim about real parcels, utility capacity or asking prices.
Live acquisition is an explicit CLI command, never part of documentation builds.
"""

from dataclasses import replace

import matplotlib.pyplot as plt
import numpy as np

from datacenter_simulator.methods.site_selection import evaluate_siting
from datacenter_simulator.models.site_selection import SitingRequirements
from datacenter_simulator.use_cases.site_selection import synthetic_spain_dataset

requirements = SitingRequirements()
data = synthetic_spain_dataset()
result = evaluate_siting(data, requirements)
print(f"100 MW IT requires {requirements.required_import_mw:.0f} MW at the grid planning boundary.")
print(
    result.candidates[["parcel_id", "status", "score_lower", "score_upper"]].to_string(index=False)
)

# %%
# Step 2: Plot preference intervals without turning missing inputs into favorable values.
# Required failures remain rejected even if a partial preference score looks attractive.
rows = result.candidates.sort_values("parcel_id")
colors = {"passes_screen": "#26764e", "needs_evidence": "#ad7f2d", "rejected": "#b65861"}
y = np.arange(len(rows))
fig, ax = plt.subplots(figsize=(9, 4.5))
ax.barh(y, rows.score_upper, color="#dfe7da", label="Possible score with missing evidence")
ax.barh(
    y,
    rows.score_lower,
    color=[colors[state] for state in rows.status],
    label="Score supported by known inputs",
)
ax.set_yticks(y, [f"{r.parcel_id} · {r.status.replace('_', ' ')}" for r in rows.itertuples()])
ax.set(
    xlim=(0, 100),
    xlabel="Preference score · bounded interval",
    title="Synthetic parcels: evidence before ranking",
)
ax.legend(loc="lower right", fontsize=8)
fig.tight_layout()
plt.show()

# %%
# Step 3: Change IT load while keeping the same geometry, sources and screening rules.
# The diagram shows an engineering boundary; it is not a reservation of grid capacity.
loads = [25, 50, 100, 150]
imports = [replace(requirements, it_load_mw=load).required_import_mw for load in loads]
counts = []
for load in loads:
    scenario = evaluate_siting(data, replace(requirements, it_load_mw=load))
    counts.append((scenario.candidates.status == "passes_screen").sum())
fig, axes = plt.subplots(1, 2, figsize=(10, 4))
axes[0].plot(loads, imports, marker="o", color="#26764e", label="IT × 1.3 × 1.1")
axes[0].axhline(180, color="#ad7f2d", linestyle="--", label="Synthetic node publication")
axes[0].set(
    xlabel="IT capacity · MW", ylabel="Required import · MW", title="Facility planning boundary"
)
axes[0].legend(fontsize=8)
axes[1].bar([str(load) for load in loads], counts, color="#26764e")
axes[1].set(
    xlabel="IT capacity · MW",
    ylabel="Parcels passing every required check",
    title="Same source evidence, changed brief",
    ylim=(0, 3),
)
axes[1].set_yticks([0, 1, 2, 3])
fig.tight_layout()
plt.show()

# %%
# Step 4: Inspect unresolved evidence before progressing to diligence.
unknown = result.gates[result.gates.status == "unknown"]
print(unknown[["parcel_id", "criterion", "reason"]].to_string(index=False))
print("Run datacenter-site-selection demo to generate the interactive offline workbench.")
