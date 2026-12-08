"""
Japan: what is earlier access to power worth?
================================================================================

**Level:** Intermediate

Japan's December 2026 policy package proposes directing data centres toward
available power infrastructure. Compare synthetic site choices for a 100 MW
IT campus: a delayed metropolitan connection, an earlier firm connection,
or a constrained connection supported by batteries. The decision is the
additional site premium justified by earlier operating contribution.

The :doc:`case guide <../../user_guide/japan_power_siting>` separates the
policy sources from every illustrative numerical assumption. This example
runs offline and does not identify an available Japanese site or tariff.
"""

import matplotlib.pyplot as plt

from datacenter_simulator.analysis.japan_power_siting import (
    evaluate_siting_case,
    siting_sensitivities,
)
from datacenter_simulator.use_cases.japan_power_siting import load_japan_power_siting_case

# %%
# Step 1. Compare complete site proposals over one investment horizon
# --------------------------------------------------------------------------------
# Readiness means the end of a month. For example, a site ready at month 18
# earns its first full month of contribution at month 19. Fibre and building
# readiness can delay an otherwise available grid connection.
case = load_japan_power_siting_case()
comparison, evaluations = evaluate_siting_case(case)
print("All numerical site inputs are synthetic; monetary values are constant JPY.")
print(
    comparison[
        ["feasible", "first_operating_month", "npv", "npv_advantage_vs_baseline"]
    ].to_string()
)

feasible = comparison[comparison.feasible]
fig, ax = plt.subplots(figsize=(10, 4), layout="constrained")
bars = ax.barh(feasible.index, feasible.npv / 1e9, color="#287F8E")
ax.bar_label(bars, fmt="%.2f", padding=4)
ax.invert_yaxis()
ax.set(
    xlabel="Incremental site NPV (JPY billion)",
    title="Same 120-month horizon; common facility and compute capex excluded",
)
ax.margins(x=0.15)

# %%
# Step 2. Verify that storage covers peaks and can recharge
# ---------------------------------------------------------
# At PUE 1.20 the 100 MW IT peak needs 120 MW of facility power. A 100 MW
# connection leaves a 20 MW deficit for four hours. The 30 MW / 160 MWh
# battery must supply those 80 MWh and buy replacement energy plus losses
# during the lower-load hours. The cyclic inventory prevents free energy.
battery_result = next(
    result for result in evaluations if result.site.name == "Constrained connection + BESS"
)
day = battery_result.daily_by_phase["initial"]
print(f"Daily battery losses: {day.summary['battery_loss_mwh']:.5f} MWh")
print(f"Daily unmet facility demand: {day.summary['unserved_mwh']:.8f} MWh")
print(f"Cyclic inventory residual: {day.summary['periodic_inventory_error_kwh']:.8f} kWh")

fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True, layout="constrained")
for column, label in (("facility_kw", "Facility demand"), ("grid_import_kw", "Grid import")):
    axes[0].step(day.hourly.index, day.hourly[column] / 1000, where="post", label=label)
axes[0].axhline(100, color="#A24B2A", linestyle="--", label="100 MW import cap")
axes[0].set(ylabel="MW", title="Steady repeated design day, before reinforcement")
axes[0].legend(loc="upper left")
axes[1].step(
    day.hourly.index,
    day.hourly.battery_energy_kwh / 1000,
    where="post",
    color="#72549A",
)
axes[1].axhline(16, color="gray", linestyle=":", label="Reserved minimum inventory")
axes[1].set(xlabel="Local scenario hour", ylabel="Battery inventory at hour end (MWh)")
axes[1].legend()

# %%
# Step 3. Retain the rejected alternatives
# ----------------------------------------
# Batteries cannot cover a persistent shortage without a source of charging
# energy. Rejected proposals get no operating revenue and no ranked NPV.
# Waiting for reinforcement is a separate, explicitly feasible proposal.
print(
    comparison.loc[
        ~comparison.feasible,
        ["reason", "initial_unserved_mwh_per_day"],
    ].to_string()
)

# %%
# Step 4. Stress the commercial value, rather than assume a universal winner
# --------------------------------------------------------------------------
# Every stress reruns the physical feasibility check. A 25% reduction in the
# contribution proxy changes the preferred feasible site in the default case.
# At 50%, even the highest incremental NPV is negative. The CSV export also
# includes energy-price and connection-delay stresses.
stress = siting_sensitivities(case)
value_stress = stress[(stress.variable == "contribution_multiplier") & stress.feasible]
fig, ax = plt.subplots(figsize=(10, 4), layout="constrained")
for site, rows in value_stress.groupby("site", sort=False):
    ax.plot(rows.value, rows.npv / 1e9, "o-", label=site)
ax.axhline(0, color="gray", linewidth=0.8)
ax.set(
    xlabel="Commercial contribution multiplier (1.0 = 60,000 JPY / IT MWh)",
    ylabel="Incremental site NPV (JPY billion)",
    title="Site selection depends on the commercial case",
)
ax.legend(loc="upper left", bbox_to_anchor=(1, 1))
plt.show()
