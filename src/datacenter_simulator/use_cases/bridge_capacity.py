"""Synthetic existing-site inference portfolio inspired by reported 20-30 MW interest."""

import json
from importlib.resources import files
from typing import Any

from datacenter_simulator.models.bridge_capacity import (
    BridgeEconomics,
    BridgeSite,
    BridgeStrategy,
    BridgeStudyInputs,
    CampusTranche,
)


def bridge_capacity_sources() -> dict[str, Any]:
    """Return the packaged evidence ledger; numerical inputs are not sourced quotes."""
    resource = files("datacenter_simulator").joinpath("data/bridge_capacity_sources.json")
    return dict(json.loads(resource.read_text(encoding="utf-8")))


def bridge_capacity_inputs() -> BridgeStudyInputs:
    """Compare a 25 MW facility and a three-site portfolio with the same campus slice.

    Every value is synthetic. The fictional sites are not OpenAI/Anthropic assets.
    A 60 MW IT leased tranche is evaluated, not the construction cost or entire
    output of a gigawatt campus. Contribution is net of service-linked compute
    costs; identical fixed hardware capital cancels in the incremental comparison.
    """
    sites = tuple(
        BridgeSite(
            name=name,
            facility_power_mw=facility_mw,
            pue=1.25,
            cooling_it_mw=facility_mw / 1.25,
            rack_it_mw=facility_mw / 1.25,
            power_ready_month=0,
            retrofit_ready_month=ready_month,
            network_ready_month=max(0, ready_month - 1),
            gpu_ready_month=ready_month,
            permits_ready_month=1,
            lease_start_month=0,
            minimum_lease_months=36,
            monthly_lease_usd=facility_mw * 100_000,
            monthly_network_usd=facility_mw * 5_000,
            retrofit_usd=facility_mw * 500_000,
            energy_usd_per_kwh=0.09,
            latency_ms=latency,
        )
        for name, facility_mw, ready_month, latency in (
            ("site_a_20mw", 20.0, 3, 18.0),
            ("site_b_25mw", 25.0, 6, 22.0),
            ("site_c_30mw", 30.0, 9, 28.0),
        )
    )
    return BridgeStudyInputs(
        economics=BridgeEconomics(
            horizon_months=60,
            demand_it_mw=60,
            hardware_it_mw=60,
            contribution_usd_per_it_kwh=0.45,
            annual_discount_rate=0.10,
            max_latency_ms=35,
            replica_it_mw=1,
            hours_per_month=730,
            migration_downtime_months=1,
            migration_usd_per_it_kw=150,
        ),
        campus=CampusTranche(
            it_capacity_mw=60,
            pue=1.15,
            ready_month=30,
            monthly_lease_usd=6_000_000,
            energy_usd_per_kwh=0.07,
        ),
        sites=sites,
        strategies=(
            BridgeStrategy("wait_for_campus", ()),
            BridgeStrategy("single_25mw_bridge", ("site_b_25mw",)),
            BridgeStrategy("three_site_bridge", tuple(site.name for site in sites)),
        ),
    )
