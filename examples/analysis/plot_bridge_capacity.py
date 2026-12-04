"""
Inference bridge capacity: 20-30 MW now or a campus later
=========================================================

**Level:** Intermediate | **Subject:** AI capacity procurement and facility economics

Compare identical inference demand and hardware using existing small facilities
before the same later campus tranche. Every numerical input is synthetic.
The source news reports discussions, not signed contracts or operational sites.
See :doc:`../../user_guide/bridge_capacity` for equations and evidence boundaries.
"""

import matplotlib.pyplot as plt

from datacenter_simulator.analysis.bridge_capacity import LABELS, bridge_capacity_study

# %%
# Step 1: serve the same inference demand through different readiness paths
# -------------------------------------------------------------------------
# A fictional 25 MW facility at PUE 1.25 supports at most 20 MW IT before
# cooling, rack, hardware and replica-fit limits. The three-site strategy adds
# 16, 20 and 24 MW IT at months 3, 6 and 9. Both migrate to a 60 MW IT tranche
# at month 30. A one-month migration cannot count the same hardware twice.
study = bridge_capacity_study()
print(
    study.comparison[
        [
            "strategy",
            "incremental_it_mwh",
            "incremental_npv_usd",
            "break_even_contribution_usd_per_it_kwh",
        ]
    ].to_string(index=False)
)
fig, ax = plt.subplots(figsize=(10, 4), layout="constrained")
for name, rows in study.monthly.groupby("strategy", sort=False):
    ax.step(rows.month, rows.served_it_mw, where="post", label=LABELS[str(name)])
ax.axhline(study.inputs.economics.demand_it_mw, color="black", linestyle=":", label="Demand")
ax.set(xlabel="Month from decision", ylabel="Served IT power [MW]", title="Capacity and migration")
ax.legend(loc="lower right", fontsize=8)

# %%
# Step 2: include committed rent, retrofit, energy and migration
# --------------------------------------------------------------
# All bridge leases start at decision time and have a 36-month minimum term.
# Lease tails remain payable after migration. Common hardware capital cancels;
# the contribution input is a proxy after service-linked non-facility costs.
# More served demand need not create more incremental value.
fig, ax = plt.subplots(figsize=(9, 4), layout="constrained")
rows = study.comparison[study.comparison.strategy != "wait_for_campus"]
ax.bar(
    rows.strategy.map(LABELS),
    rows.incremental_npv_usd / 1e6,
    color=["#168783" if value >= 0 else "#b44b40" for value in rows.incremental_npv_usd],
)
ax.axhline(0, color="black", linewidth=0.8)
ax.set(ylabel="Incremental NPV [USD million]", title="Illustrative value versus waiting")

# %%
# Step 3: identify when early capacity is worth its commitments
# -------------------------------------------------------------
# Re-evaluate the exact physical/cash-flow model for each campus date and
# contribution. Do not extrapolate the positive baseline to weak-demand or
# early-campus scenarios. No discounted service advantage means no reported
# break-even contribution.
fig, ax = plt.subplots(figsize=(9, 4), layout="constrained")
rows = study.sensitivity[
    (study.sensitivity.strategy == "single_25mw_bridge")
    & (study.sensitivity.axis == "campus_delay_and_value")
]
for contribution, group in rows.groupby("contribution_usd_per_it_kwh"):
    ax.plot(
        group.campus_ready_month,
        group.incremental_npv_usd / 1e6,
        "o-",
        label=f"{contribution:.2f} USD / IT kWh",
    )
ax.axhline(0, color="black", linewidth=0.8)
ax.set(
    xlabel="Campus ready month",
    ylabel="Incremental NPV [USD million]",
    title="Single 25 MW facility: delay and contribution sensitivity",
)
ax.legend(fontsize=8, loc="upper left")
print("First nonnegative tested campus month at default contribution:")
print(study.delay_thresholds.to_string(index=False))

# %%
# Replay with your own offers and workload assumptions
# ----------------------------------------------------
#
# .. code-block:: bash
#
#    python -m datacenter_simulator.analysis.bridge_capacity --output outputs/bridge-capacity
#
# Open the :download:`offline report </_static/lab/bridge-capacity/bridge-capacity.html>`.
# Edit inputs.json and rerun with --inputs. Comparison, monthly, site, sensitivity
# and delay-threshold CSVs preserve the complete calculation and rejected sites.
