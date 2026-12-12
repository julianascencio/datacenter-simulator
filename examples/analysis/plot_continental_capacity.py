"""
How much data centre capacity could Europe need in 2030?
========================================================

**Level:** Intermediate

Start with the 35 GW European demand case discussed by EU Perspectives.
Separate IT nameplate, full-load facility power and annual electricity.
Then test where new training, inference and conventional capacity could
fit under assumed connection budgets on six continents.

The :doc:`case guide <../../user_guide/continental_capacity>` explains the
evidence and the screening limits. The
`interactive atlas <../../_static/lab/continental-capacity/atlas.html>`_
includes every cluster and market. Everything runs offline.
"""

import json

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.collections import PolyCollection

from datacenter_simulator.analysis.continental_capacity import simulate_capacity
from datacenter_simulator.use_cases.continental_capacity import data_text

# %%
# Step 1. Compare 2030 demand with the 2025 stock proxy
# --------------------------------------------------------------------------
# The high stress keeps Europe's share fixed as global demand rises from
# 219 to 298 GW. It does not impose a physical ceiling on Europe.
study = simulate_capacity()
europe = study.summary[study.summary.continent == "Europe"].set_index("scenario")
columns = ["target_it_gw", "target_facility_gw", "target_twh", "placed_it_gw", "gap_it_gw"]
print(europe[columns].round(3).to_string())

high = study.summary[study.summary.scenario == "High"].sort_values("target_it_gw")
fig, ax = plt.subplots(figsize=(10, 4), layout="constrained")
left = np.zeros(len(high))
for column, label, colour in (
    ("stock_it_gw", "2025 stock proxy", "#496576"),
    ("placed_it_gw", "New allocation", "#007968"),
    ("gap_it_gw", "Unmet", "#C05A30"),
):
    ax.barh(high.continent, high[column], left=left, color=colour, label=label)
    left += high[column].to_numpy()
for i, total in enumerate(left):
    ax.text(total + 1, i, f"{total:.2f}", va="center")
ax.set(xlabel="GW of IT capacity", title="High demand in 2030, by continent", xlim=(0, 175))
ax.legend(loc="lower right", frameon=False)
ax.spines[["top", "right"]].set_visible(False)

# %%
# Step 2. Locate new IT capacity under shared power limits
# --------------------------------------------------------------------------
# The circles represent metro clusters. Each site has an illustrative
# facility budget. Training can use only eligible hubs, while inference
# must meet the round-trip latency budget for each demand origin.
sites = study.hubs.query("scenario == 'High' and continent == 'Europe'")
fig, ax = plt.subplots(figsize=(9, 6), layout="constrained")
ax.set_facecolor("#DFEDF2")
ax.add_collection(
    PolyCollection(
        json.loads(data_text("capacity_outlines.json")),
        facecolors="#FFFEFA",
        edgecolors="#B6C7CF",
        linewidths=0.6,
    )
)
# Colour represents the largest allocation. The atlas shows the exact split.
dominant = sites[["training_mw", "inference_mw", "conventional_mw"]].idxmax(axis=1)
for field, label, colour in (
    ("training_mw", "Training", "#3D60BD"),
    ("inference_mw", "Inference", "#007968"),
    ("conventional_mw", "Conventional", "#8B62A6"),
):
    active = sites[(dominant == field) & (sites.added_it_mw > 0)]
    if not active.empty:
        ax.scatter(
            active.lon,
            active.lat,
            s=active.added_it_mw / 4,
            color=colour,
            edgecolors="white",
            linewidths=0.8,
            label=label,
        )
idle = sites[sites.added_it_mw == 0]
ax.scatter(idle.lon, idle.lat, marker="x", color="#6F7F8F", label="No allocation")
for name in ("Zaragoza", "Hamina", "Warsaw", "Narvik", "Milan", "Paris", "London", "Athens"):
    site = sites[sites.name == name].iloc[0]
    ax.annotate(name, (site.lon, site.lat), xytext=(10, 5), textcoords="offset points")
ax.set(
    xlim=(-16, 40),
    ylim=(34, 72),
    title="European clusters · high case · area scales with new IT MW",
)
ax.set_aspect(1.55)
ax.legend(loc="upper left", frameon=False, title="Main allocation")
ax.set_xticks([])
ax.set_yticks([])
ax.set_xlabel("Illustrative allocations at metro centres  /  Made with Natural Earth")

# %%
# Step 3. Test local connections and grid delay
# --------------------------------------------------------------------------
# A distant hub can have spare power and still miss an inference deadline.
# Compare the reference with extra local power in six markets and with 20%
# less new grid capacity. The baseline stock stays in service in both cases.
gap = study.summary.pivot(index="continent", columns="scenario", values="gap_it_gw")
print(gap[["Reference", "Local", "Delayed"]].round(3).to_string())
print(study.markets.query("scenario == 'Reference' and continent == 'Europe' and gap_mw > 0.01"))
fig, ax = plt.subplots(figsize=(9, 3.5), layout="constrained")
bars = ax.barh(europe.index, europe.gap_it_gw, color="#B2461A")
ax.bar_label(bars, fmt="%.3f", padding=4)
ax.set(xlabel="Unallocated new IT capacity (GW)", title="European shortfall under each case")
ax.margins(x=0.15)
ax.invert_yaxis()
plt.show()
