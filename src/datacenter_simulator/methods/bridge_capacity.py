"""Monthly capacity conservation and incremental economics for inference bridges."""

from dataclasses import dataclass
from math import expm1, log1p

import pandas as pd

from datacenter_simulator.models.bridge_capacity import (
    BridgeSite,
    BridgeStrategy,
    BridgeStudyInputs,
    whole_replica_capacity,
)


@dataclass
class BridgeComparison:
    """Unranked outcomes, monthly accounting and transparent site exclusions."""

    comparison: pd.DataFrame
    monthly: pd.DataFrame
    sites: pd.DataFrame


def _tail_value(
    monthly_cost: float, start: int, end: int, horizon: int, annual_rate: float
) -> float:
    """Value at the horizon of mandatory monthly payments strictly after it.

    Lease occupancy month m is paid at m+1. A lease ending at ``end`` has no
    payment for occupancy month ``end``. The stable geometric sum also covers
    leases beginning after the planning horizon without allocating extra rows.
    """
    first = max(start, horizon)
    count = max(0, end - first)
    if not count or monthly_cost == 0:
        return 0.0
    if annual_rate == 0:
        return monthly_cost * count
    monthly_log = log1p(annual_rate) / 12
    discount_first = (1 + annual_rate) ** (-(first + 1 - horizon) / 12)
    factor = -expm1(-monthly_log * count) / -expm1(-monthly_log)
    return monthly_cost * discount_first * factor


def _site_details(site: BridgeSite, inputs: BridgeStudyInputs) -> dict[str, object]:
    p = inputs.economics
    usable = whole_replica_capacity(site.physical_it_mw, p.replica_it_mw)
    reasons = []
    if not site.region_eligible:
        reasons.append("region/data-residency gate")
    if site.latency_ms > p.max_latency_ms:
        reasons.append("latency gate")
    if usable == 0:
        reasons.append("no complete inference replica fits")
    stop = min(inputs.campus.ready_month, p.horizon_months)
    if site.ready_month >= stop:
        reasons.append("not ready before campus/horizon")
    lease_end = max(site.lease_start_month + site.minimum_lease_months, stop)
    # A future lease with no minimum term has no occupancy before the release.
    lease_end = max(site.lease_start_month, lease_end)
    tail_months = max(0, lease_end - max(site.lease_start_month, p.horizon_months))
    return {
        "site": site.name,
        "facility_power_mw": site.facility_power_mw,
        "physical_it_mw": site.physical_it_mw,
        "usable_it_mw": usable,
        "ready_month": site.ready_month,
        "eligible": not reasons,
        "exclusion_reason": "; ".join(reasons),
        "lease_start_month": site.lease_start_month,
        "lease_end_month": lease_end,
        "tail_lease_usd": tail_months * site.monthly_lease_usd,
        "tail_network_usd": tail_months * site.monthly_network_usd,
        "retrofit_usd": site.retrofit_usd,
        "served_it_mwh": 0.0,
        "facility_energy_mwh": 0.0,
        "peak_served_it_mw": 0.0,
    }


def _strategy_result(
    inputs: BridgeStudyInputs, strategy: BridgeStrategy
) -> tuple[dict[str, object], list[dict[str, object]], list[dict[str, object]]]:
    p, campus = inputs.economics, inputs.campus
    selected = {site.name: site for site in inputs.sites}
    sites = [selected[name] for name in strategy.site_names]
    details = [_site_details(site, inputs) for site in sites]
    for detail in details:
        detail["strategy"] = strategy.name
    usable = [float(detail["usable_it_mw"]) for detail in details]  # type: ignore[arg-type]
    eligible = [bool(detail["eligible"]) for detail in details]
    lease_ends = [int(detail["lease_end_month"]) for detail in details]  # type: ignore[call-overload]
    hardware = whole_replica_capacity(p.hardware_it_mw, p.replica_it_mw)
    demand = whole_replica_capacity(p.demand_it_mw, p.replica_it_mw)
    campus_capacity = whole_replica_capacity(campus.it_capacity_mw, p.replica_it_mw)
    upfront = campus.upfront_usd + sum(site.retrofit_usd for site in sites)
    terminal = sum(
        _tail_value(
            site.monthly_lease_usd + site.monthly_network_usd,
            site.lease_start_month,
            end,
            p.horizon_months,
            p.annual_discount_rate,
        )
        for site, end in zip(sites, lease_ends, strict=True)
    )
    rows: list[dict[str, object]] = []
    migrating = 0.0
    previous_bridge = 0.0
    site_served = [0.0] * len(sites)
    site_energy = [0.0] * len(sites)
    site_peaks = [0.0] * len(sites)
    allocations = [0.0] * len(sites)
    first_service: int | None = None
    for month in range(p.horizon_months):
        bridge_it = bridge_energy = campus_it = campus_energy = energy_cost = 0.0
        unavailable = migration_cost = 0.0
        if month < campus.ready_month:
            remaining = max(0.0, min(demand, hardware) - sum(allocations))
            for idx, site in enumerate(sites):
                if eligible[idx] and month >= site.ready_month:
                    added = min(remaining, max(0.0, usable[idx] - allocations[idx]))
                    allocations[idx] += added
                    remaining -= added
                    dispatched = allocations[idx]
                    energy = dispatched * p.hours_per_month * site.pue
                    bridge_it += dispatched
                    bridge_energy += energy
                    energy_cost += energy * 1000 * site.energy_usd_per_kwh
                    site_served[idx] += dispatched * p.hours_per_month
                    site_energy[idx] += energy
                    site_peaks[idx] = max(site_peaks[idx], dispatched)
            previous_bridge = bridge_it
        else:
            if month == campus.ready_month:
                migrating = previous_bridge
                migration_cost = migrating * 1000 * p.migration_usd_per_it_kw
            if month < campus.ready_month + p.migration_downtime_months:
                unavailable = migrating
            campus_it = min(demand, campus_capacity, hardware - unavailable)
            campus_energy = campus_it * p.hours_per_month * campus.pue
            energy_cost += campus_energy * 1000 * campus.energy_usd_per_kwh
        lease = sum(
            site.monthly_lease_usd
            for site, end in zip(sites, lease_ends, strict=True)
            if site.lease_start_month <= month < end
        )
        network = sum(
            site.monthly_network_usd
            for site, end in zip(sites, lease_ends, strict=True)
            if site.lease_start_month <= month < end
        )
        if month >= campus.ready_month:
            lease += campus.monthly_lease_usd
        served = bridge_it + campus_it
        if first_service is None and served > 0:
            first_service = month
        contribution = served * p.hours_per_month * 1000 * p.contribution_usd_per_it_kwh
        terminal_payment = terminal if month == p.horizon_months - 1 else 0.0
        operating = contribution - energy_cost - lease - network - migration_cost
        discount = (1 + p.annual_discount_rate) ** (-(month + 1) / 12)
        rows.append(
            {
                "strategy": strategy.name,
                "month": month,
                "demand_it_mw": p.demand_it_mw,
                "bridge_it_mw": bridge_it,
                "campus_it_mw": campus_it,
                "served_it_mw": served,
                "unserved_it_mw": p.demand_it_mw - served,
                "hardware_unavailable_it_mw": unavailable,
                "served_it_mwh": served * p.hours_per_month,
                "facility_energy_mwh": bridge_energy + campus_energy,
                "bridge_energy_mwh": bridge_energy,
                "campus_energy_mwh": campus_energy,
                "energy_cost_usd": energy_cost,
                "lease_cost_usd": lease,
                "network_cost_usd": network,
                "migration_cost_usd": migration_cost,
                "contribution_usd": contribution,
                "terminal_obligation_usd": terminal_payment,
                "net_cashflow_usd": operating - terminal_payment,
                "discount_factor": discount,
                "discounted_cashflow_usd": (operating - terminal_payment) * discount,
                "upfront_usd": upfront if month == 0 else 0.0,
            }
        )
    for idx, detail in enumerate(details):
        detail["served_it_mwh"] = site_served[idx]
        detail["facility_energy_mwh"] = site_energy[idx]
        detail["peak_served_it_mw"] = site_peaks[idx]
    frame = pd.DataFrame(rows)
    discounted_energy = float((frame.served_it_mwh * 1000 * frame.discount_factor).sum())
    discounted_cost = upfront + float(
        (
            (
                frame.energy_cost_usd
                + frame.lease_cost_usd
                + frame.network_cost_usd
                + frame.migration_cost_usd
                + frame.terminal_obligation_usd
            )
            * frame.discount_factor
        ).sum()
    )
    summary: dict[str, object] = {
        "strategy": strategy.name,
        "npv_usd": discounted_energy * p.contribution_usd_per_it_kwh - discounted_cost,
        "served_it_mwh": float(frame.served_it_mwh.sum()),
        "pre_campus_served_it_mwh": float(
            frame.loc[frame.month < campus.ready_month, "served_it_mwh"].sum()
        ),
        "unserved_it_mwh": float(frame.unserved_it_mw.sum() * p.hours_per_month),
        "facility_energy_mwh": float(frame.facility_energy_mwh.sum()),
        "first_service_month": first_service,
        "discounted_it_kwh": discounted_energy,
        "discounted_cost_usd": discounted_cost,
        "retrofit_usd": sum(site.retrofit_usd for site in sites),
        "migration_cost_usd": float(frame.migration_cost_usd.sum()),
        "lease_cost_usd": float(frame.lease_cost_usd.sum()),
        "network_cost_usd": float(frame.network_cost_usd.sum()),
        "tail_obligation_pv_usd": terminal
        * (1 + p.annual_discount_rate) ** (-p.horizon_months / 12),
    }
    return summary, rows, details


def compare_bridge_strategies(inputs: BridgeStudyInputs) -> BridgeComparison:
    """Compare committed bridge portfolios against waiting for the same campus.

    All strategies share demand, hardware, contribution and campus terms. Sites
    run only before campus readiness. Undeployed hardware is allocated to ready
    sites in the declared order and remains there until campus migration. Their
    active hardware migrates once; idle hardware can serve the campus while it
    is in transit. No bridge/campus hardware is counted twice. Migration has no
    overlap provisioning and does not model network transfer or task continuity.

    Operations stop at the common horizon. Unavoidable minimum lease/network
    payments beyond it are charged at their present value, not discarded. No
    future operations, residual hardware/site value or probabilities are added.
    """
    results = [_strategy_result(inputs, strategy) for strategy in inputs.strategies]
    comparison = pd.DataFrame([result[0] for result in results])
    baseline = comparison.loc[comparison.strategy == "wait_for_campus"].iloc[0]
    comparison["incremental_npv_usd"] = comparison.npv_usd - float(baseline.npv_usd)
    comparison["incremental_it_mwh"] = comparison.served_it_mwh - float(baseline.served_it_mwh)
    extra_discounted_energy = comparison.discounted_it_kwh - float(baseline.discounted_it_kwh)
    extra_discounted_cost = comparison.discounted_cost_usd - float(baseline.discounted_cost_usd)
    comparison["break_even_contribution_usd_per_it_kwh"] = [
        float(cost / energy) if energy > 1e-9 else None
        for cost, energy in zip(extra_discounted_cost, extra_discounted_energy, strict=True)
    ]
    comparison["upfront_premium_headroom_usd"] = comparison.incremental_npv_usd
    comparison["maximum_additional_upfront_premium_usd"] = comparison.incremental_npv_usd.clip(
        lower=0
    )
    monthly = pd.DataFrame([row for result in results for row in result[1]])
    site_columns = [
        "strategy",
        "site",
        "facility_power_mw",
        "physical_it_mw",
        "usable_it_mw",
        "ready_month",
        "eligible",
        "exclusion_reason",
        "lease_start_month",
        "lease_end_month",
        "tail_lease_usd",
        "tail_network_usd",
        "retrofit_usd",
        "served_it_mwh",
        "facility_energy_mwh",
        "peak_served_it_mw",
    ]
    sites = pd.DataFrame([row for result in results for row in result[2]], columns=site_columns)
    return BridgeComparison(comparison, monthly, sites)
