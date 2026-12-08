"""Daily grid-constrained battery dispatch and common-horizon site comparison."""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.devices import finite
from datacenter_simulator.models.power_siting import PowerSite, SitingEconomics


@dataclass
class GridDay:
    """A repeated 24-hour design day; this does not establish a reliability SLA."""

    hourly: pd.DataFrame
    summary: dict[str, float]


@dataclass
class SiteEvaluation:
    site: PowerSite
    daily_by_phase: dict[str, GridDay]
    monthly: pd.DataFrame
    summary: dict[str, str | float | int | bool | None]


def simulate_grid_day(
    it_kw: Sequence[float],
    *,
    pue: float,
    grid_import_limit_kw: float,
    battery: Battery | None = None,
) -> GridDay:
    """Serve the full requested site load, charging only from unused grid capacity.

    One-hour steps include PUE once, at the facility bus. Battery efficiencies
    and ratings use that same bus; there is no generation, export or arbitrage.
    A bracketed fixed point of the daily inventory map sets a cyclic boundary,
    starting with the minimum-SOC boundary. ``battery.initial_soc`` is ignored:
    an initial inventory cannot subsidize sustained operation. Battery capacity
    should be the warranted usable design-year rating; ageing is not simulated.
    """
    demand = np.asarray(it_kw, dtype=float)
    if demand.shape != (24,) or not np.isfinite(demand).all() or (demand < 0).any():
        raise ValueError("it_kw must contain 24 finite nonnegative hourly loads")
    if not demand.sum() > 0:
        raise ValueError("the IT profile must contain positive demand")
    finite("pue", pue, 1)
    finite("grid_import_limit_kw", grid_import_limit_kw)
    facility = demand * pue
    if not np.isfinite(facility).all():
        raise ValueError("facility load must remain finite")
    low = battery.minimum_soc * battery.capacity_kwh if battery else 0.0
    high = battery.maximum_soc * battery.capacity_kwh if battery else 0.0

    def run(start: float) -> tuple[float, list[tuple[float, ...]]]:
        energy = start
        rows: list[tuple[float, ...]] = []
        for load in facility:
            previous = energy
            charge = discharge = losses = 0.0
            deficit = max(0.0, float(load) - grid_import_limit_kw)
            if battery is not None:
                if deficit:
                    discharge = min(
                        deficit,
                        battery.max_discharge_kw,
                        max(0.0, energy - low) * battery.discharge_efficiency,
                    )
                    energy -= discharge / battery.discharge_efficiency
                    losses = discharge * (1 / battery.discharge_efficiency - 1)
                else:
                    charge = min(
                        grid_import_limit_kw - float(load),
                        battery.max_charge_kw,
                        max(0.0, high - energy) / battery.charge_efficiency,
                    )
                    energy += charge * battery.charge_efficiency
                    losses = charge * (1 - battery.charge_efficiency)
                energy = min(high, max(low, energy))
            imported = min(float(load), grid_import_limit_kw) + charge
            unserved = max(0.0, deficit - discharge)
            balance = imported + discharge + unserved - float(load) - charge
            system_balance = imported + unserved - float(load) - losses - (energy - previous)
            rows.append(
                (imported, charge, discharge, unserved, energy, losses, balance, system_balance)
            )
        return energy, rows

    start = low
    tolerance = max(1e-9, high * 1e-12)
    end, rows = run(start)
    if end - start > tolerance:
        left, right = low, high
        for _ in range(80):
            start = (left + right) / 2
            end, rows = run(start)
            difference = end - start
            if abs(difference) <= tolerance:
                break
            if difference > 0:
                left = start
            else:
                right = start
        else:
            raise ValueError("could not find a periodic battery inventory")
    frame = pd.DataFrame(
        rows,
        columns=[
            "grid_import_kw",
            "charge_kw",
            "discharge_kw",
            "unserved_kw",
            "battery_energy_kwh",
            "battery_loss_kw",
            "balance_error_kw",
            "system_balance_error_kwh",
        ],
    )
    frame.index.name = "hour"
    frame.insert(0, "facility_kw", facility)
    frame.insert(0, "it_kw", demand)
    return GridDay(
        frame,
        {
            "it_mwh": float(demand.sum() / 1000),
            "facility_mwh": float(facility.sum() / 1000),
            "grid_import_mwh": float(frame.grid_import_kw.sum() / 1000),
            "unserved_mwh": float(frame.unserved_kw.sum() / 1000),
            "battery_loss_mwh": float(frame.battery_loss_kw.sum() / 1000),
            "start_energy_kwh": start,
            "end_energy_kwh": end,
            "periodic_inventory_error_kwh": end - start,
        },
    )


def evaluate_power_site(
    site: PowerSite, it_kw: Sequence[float], economics: SitingEconomics
) -> SiteEvaluation:
    """Screen proposed operation before comparing incremental site economics.

    Any active phase with unmet demand makes the whole proposal infeasible;
    no revenue is assigned to that proposal and its NPV is absent. A separate
    delayed-opening proposal can be evaluated explicitly. Calendar months use
    365/12 identical design days, avoiding unequal treatment of opening dates.
    Fixed O&M starts with operation. Taxes, financing, replacements, salvage,
    demand charges, one-time battery precharge and phase-transition inventory,
    and common facility/compute capital are outside this model.
    """
    limits = {"initial": site.grid_import_limit_kw}
    if site.upgraded_import_limit_kw is not None:
        limits["upgraded"] = site.upgraded_import_limit_kw
    days = {
        phase: simulate_grid_day(
            it_kw, pue=site.pue, grid_import_limit_kw=limit, battery=site.battery
        )
        for phase, limit in limits.items()
    }

    def phase_at(month: int) -> str:
        if site.upgrade_month is not None and month > site.upgrade_month:
            return "upgraded"
        return "initial"

    active_phases = {
        phase_at(month) for month in range(site.ready_month + 1, economics.horizon_months + 1)
    }
    failures = [
        phase for phase in sorted(active_phases) if days[phase].summary["unserved_mwh"] > 1e-9
    ]
    feasible = bool(active_phases) and not failures
    reason = "feasible under the repeated design day"
    if failures:
        reason = "unserved facility demand during " + ", ".join(failures)
    elif not active_phases:
        reason = "no full operating month within the common horizon"
    rows = []
    for month in range(economics.horizon_months + 1):
        phase = phase_at(month)
        day = days[phase].summary
        operating = feasible and month > site.ready_month
        it_mwh = day["it_mwh"] * 365 / 12 if operating else 0.0
        grid_mwh = day["grid_import_mwh"] * 365 / 12 if operating else 0.0
        gross = it_mwh * economics.contribution_per_it_mwh
        electricity = grid_mwh * 1000 * site.electricity_per_kwh
        opex = site.annual_site_opex / 12 if operating else 0.0
        capex = site.site_capex + site.battery_capex if month == 0 else 0.0
        cashflow = gross - electricity - opex - capex
        discount = (1 + economics.discount_rate) ** (-month / 12)
        rows.append(
            {
                "month": month,
                "operating": operating,
                "phase": phase,
                "grid_import_limit_kw": limits[phase],
                "it_mwh": it_mwh,
                "grid_import_mwh": grid_mwh,
                "electricity_cost": electricity,
                "gross_contribution": gross,
                "site_opex": opex,
                "capex": capex,
                "net_cashflow": cashflow,
                "discount_factor": discount,
                "discounted_cashflow": cashflow * discount,
            }
        )
    monthly = pd.DataFrame(rows).set_index("month")
    annual_it = days["initial"].summary["it_mwh"] * 365
    summary: dict[str, str | float | int | bool | None] = {
        "site": site.name,
        "feasible": feasible,
        "reason": reason,
        "ready_month": site.ready_month,
        "first_operating_month": site.ready_month + 1 if feasible else None,
        "operating_months": int(monthly.operating.sum()),
        "annual_it_mwh": annual_it,
        "annual_facility_mwh": days["initial"].summary["facility_mwh"] * 365,
        "npv": float(monthly.discounted_cashflow.sum()) if feasible else None,
    }
    for phase, dispatch_day in days.items():
        grid_mwh = dispatch_day.summary["grid_import_mwh"] * 365
        cost = grid_mwh * 1000 * site.electricity_per_kwh
        summary[f"{phase}_unserved_mwh_per_day"] = dispatch_day.summary["unserved_mwh"]
        summary[f"annual_grid_mwh_{phase}"] = grid_mwh
        summary[f"annual_electricity_cost_{phase}"] = cost
        summary[f"annual_operating_contribution_{phase}"] = (
            annual_it * economics.contribution_per_it_mwh - cost - site.annual_site_opex
            if dispatch_day.summary["unserved_mwh"] <= 1e-9
            else None
        )
    return SiteEvaluation(site, days, monthly, summary)


def compare_power_sites(
    sites: Sequence[PowerSite], it_kw: Sequence[float], economics: SitingEconomics
) -> pd.DataFrame:
    """Rank feasible proposals by NPV; leave infeasible proposals unranked below."""
    if not sites or len({site.name for site in sites}) != len(sites):
        raise ValueError("provide at least one site with unique names")
    frame = pd.DataFrame([evaluate_power_site(site, it_kw, economics).summary for site in sites])
    return frame.set_index("site").sort_values(
        ["feasible", "npv"], ascending=[False, False], na_position="last", kind="stable"
    )
