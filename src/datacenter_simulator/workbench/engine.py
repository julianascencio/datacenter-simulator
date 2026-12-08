"""Couple the simulator's rack, cooling, facility-meter and battery models for one day."""

import math
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from ..methods.cooling import cooling_alternatives
from ..methods.energy import Battery, dispatch
from ..methods.facility_balance import infrastructure_balance
from ..models.devices import Electrical

MODEL_VERSION = "facility-day/1"
COOLING = {key: plant.name for key, plant in cooling_alternatives().items()}
PROFILES = {
    "inference": "Daytime inference",
    "steady": "Continuous load",
    "batch": "Overnight batch",
}


@dataclass(frozen=True)
class Scenario:
    name: str = "AI inference hall"
    racks: int = 100
    rack_kw: float = 80
    utilization_pct: float = 90
    profile: str = "inference"
    cooling: str = "direct_to_chip"
    cooling_mw_th: float = 9
    ambient_peak_c: float = 32
    grid_mw: float = 9
    pv_mw: float = 4
    battery_mwh: float = 4
    battery_mw: float = 2
    tariff_eur_mwh: float = 120


PRESETS = {
    "inference": Scenario(),
    "edge": Scenario(
        "Edge facility",
        18,
        12,
        72,
        "steady",
        "chilled_water",
        0.30,
        26,
        0.30,
        0.12,
        0.20,
        0.08,
        155,
    ),
    "constrained": Scenario(
        "Grid-constrained campus",
        512,
        80,
        95,
        "batch",
        "direct_to_chip",
        42,
        37,
        28,
        12,
        20,
        8,
        110,
    ),
}
LIMITS = {
    "racks": (1, 20000),
    "rack_kw": (0.1, 500),
    "utilization_pct": (0, 100),
    "cooling_mw_th": (0.001, 15000),
    "ambient_peak_c": (-35, 60),
    "grid_mw": (0, 15000),
    "pv_mw": (0, 15000),
    "battery_mwh": (0, 100000),
    "battery_mw": (0, 15000),
    "tariff_eur_mwh": (0, 2000),
}


def parse_scenario(raw: Any) -> Scenario:
    if not isinstance(raw, dict) or set(raw) != {f.name for f in fields(Scenario)}:
        raise ValueError("Supply the complete scenario using the current input fields.")
    if not isinstance(raw["name"], str) or not 1 <= len(raw["name"].strip()) <= 80:
        raise ValueError("Use a study name of 1–80 characters.")
    if not raw["name"].strip().isprintable():
        raise ValueError("Use a single-line study name.")
    if not isinstance(raw["cooling"], str) or raw["cooling"] not in COOLING:
        raise ValueError("Choose a supported cooling technology.")
    if not isinstance(raw["profile"], str) or raw["profile"] not in PROFILES:
        raise ValueError("Choose a supported workload profile.")
    if type(raw["racks"]) is not int:
        raise ValueError("Rack count must be a whole number.")
    for key, (low, high) in LIMITS.items():
        n = raw[key]
        if type(n) not in (int, float) or not low <= n <= high:
            raise ValueError(f"{key} must be between {low:g} and {high:g}.")
    if (raw["battery_mwh"] == 0) != (raw["battery_mw"] == 0):
        raise ValueError(
            "Set both battery ratings to zero to disable storage, or enter two positive ratings."
        )
    return replace(Scenario(**raw), name=raw["name"].strip())


def workload(profile: str, hour: int) -> float:
    if profile == "steady":
        return 1.0
    if profile == "batch":
        return 1.0 if hour < 7 or hour >= 21 else 0.55
    return 0.50 + 0.50 * (1 + math.cos(math.tau * (hour - 15) / 24)) / 2


def simulate_day(s: Scenario) -> dict[str, Any]:
    rack = Electrical(400, 0.30 * s.rack_kw, s.rack_kw)
    plant = cooling_alternatives(s.cooling_mw_th * 1000)[s.cooling]
    storage = (
        Battery(s.battery_mwh * 1000, s.battery_mw * 1000, s.battery_mw * 1000)
        if s.battery_mwh
        else None
    )
    energy = storage.capacity_kwh * storage.initial_soc if storage else 0.0
    auxiliary = 0.02 * s.racks * s.rack_kw
    rows = []
    for h in range(24):
        it = s.racks * rack.power_kw(s.utilization_pct / 100 * workload(s.profile, h))
        ambient = s.ambient_peak_c - 5 + 5 * math.cos(math.tau * (h - 15) / 24)
        balance = infrastructure_balance(it, plant, ambient_c=ambient, auxiliary_kw=auxiliary)
        pv = s.pv_mw * 1000 * (math.sin(math.pi * (h - 6) / 12) if 6 < h < 18 else 0)
        supply = dispatch(
            balance["facility_kw"],
            pv,
            1,
            battery=storage,
            energy_kwh=energy,
            grid_import_limit_kw=s.grid_mw * 1000,
        )
        energy = supply.battery_energy_kwh
        rows.append(
            {
                "hour": h,
                "ambient_c": ambient,
                "it_kw": it,
                "cooling_kw": balance["cooling_kw"],
                "other_kw": balance["facility_kw"] - it - balance["cooling_kw"],
                "facility_kw": balance["facility_kw"],
                "unmet_heat_kw": balance["unmet_heat_kw"],
                **asdict(supply),
            }
        )

    # Each row represents one complete hour. Integration of kW × 1 h yields kWh.
    def mwh(key: str) -> float:
        return sum(float(row[key]) for row in rows) / 1000

    electric_gap, thermal_gap = mwh("unserved_kw"), mwh("unmet_heat_kw")
    grid = mwh("grid_import_kw")
    summary = {
        "peak_mw": max(row["facility_kw"] for row in rows) / 1000,
        "facility_mwh": mwh("facility_kw"),
        "it_mwh": mwh("it_kw"),
        "cooling_mwh": mwh("cooling_kw"),
        "other_mwh": mwh("other_kw"),
        "pue": mwh("facility_kw") / mwh("it_kw"),
        "grid_mwh": grid,
        "grid_cost_eur": grid * s.tariff_eur_mwh,
        "unserved_mwh": electric_gap,
        "unmet_heat_mwh_th": thermal_gap,
        "pv_mwh": mwh("generation_kw"),
        "curtailed_mwh": mwh("curtailed_kw"),
        "final_storage_mwh": energy / 1000,
        "electrically_feasible": electric_gap < 1e-8,
        "thermally_feasible": thermal_gap < 1e-8,
    }
    return {"model": MODEL_VERSION, "inputs": asdict(s), "summary": summary, "hours": rows}
