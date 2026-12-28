"""Simulate 2030 capacity needs and export a self-contained continental atlas."""

import argparse
import json
from dataclasses import asdict, dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any

import pandas as pd

from datacenter_simulator.methods.continental_capacity import (
    allocate_capacity,
    annual_facility_twh,
)
from datacenter_simulator.models.continental_capacity import Hub, Market
from datacenter_simulator.use_cases.continental_capacity import (
    SCENARIOS,
    WEIGHTS,
    WORKLOADS,
    data_text,
    demand_case,
    load_geography,
)

REFERENCE_PUE = 1.30


@dataclass
class CapacityStudy:
    """IT demand, candidate clusters, inference coverage and positive flows."""

    summary: pd.DataFrame
    hubs: pd.DataFrame
    markets: pd.DataFrame
    assignments: pd.DataFrame


def _region(
    continent: str,
    scenario: str,
    hubs: list[Hub],
    markets: list[Market],
    max_rtt_ms: float,
    domestic_inference: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    demand = demand_case(continent, scenario)
    extra = demand.additions
    factor = 0.8 if scenario == "Delayed" else 1.0
    sites = [
        replace(h, grid_mw=h.grid_mw * factor + (h.local_mw if scenario == "Local" else 0))
        for h in hubs
    ]
    flows = allocate_capacity(
        sites,
        markets,
        training_mw=extra["training"],
        inference_mw=extra["inference"],
        conventional_mw=extra["conventional"],
        max_rtt_ms=max_rtt_ms,
        domestic_inference=domestic_inference,
    )
    keys = {"scenario": scenario, "continent": continent}
    allocations = {h.name: dict.fromkeys(WORKLOADS, 0.0) for h in sites}
    served = dict.fromkeys((m.name for m in markets), 0.0)
    for flow in flows:
        allocations[flow.hub][flow.workload] += flow.it_mw
        if flow.origin is not None:
            served[flow.origin] += flow.it_mw
    hub_rows = []
    for hub in sites:
        mw = allocations[hub.name]
        added = sum(mw.values())
        annual = annual_facility_twh(
            mw["training"], mw["inference"], mw["conventional"], hub.pue, hub.grid_mw
        )
        hub_rows.append(
            {
                **keys,
                **asdict(hub),
                **{f"{k}_mw": v for k, v in mw.items()},
                "added_it_mw": added,
                "facility_mw": added * hub.pue,
                "annual_twh": annual,
            }
        )
    population = sum(m.population for m in markets)
    market_rows = []
    for market in markets:
        required = extra["inference"] * market.population / population
        market_rows.append(
            {
                **keys,
                **asdict(market),
                "inference_mw": required,
                "served_mw": served[market.name],
                "gap_mw": max(0, required - served[market.name]),
            }
        )
    target = sum(demand.target.values())
    placed = sum(f.it_mw for f in flows)
    design = target * REFERENCE_PUE
    full_twh = annual_facility_twh(
        demand.target["training"],
        demand.target["inference"],
        demand.target["conventional"],
        REFERENCE_PUE,
        design,
    )
    summary = {
        **keys,
        "max_rtt_ms": max_rtt_ms,
        "domestic_inference": domestic_inference,
        "stock_it_gw": sum(demand.stock.values()) / 1000,
        "target_it_gw": target / 1000,
        "target_facility_gw": design / 1000,
        "target_twh": full_twh,
        "need_it_gw": sum(extra.values()) / 1000,
        "budget_facility_gw": sum(h.grid_mw for h in sites) / 1000,
        "placed_it_gw": placed / 1000,
        "gap_it_gw": max(0, sum(extra.values()) - placed) / 1000,
        "placed_facility_gw": sum(h["facility_mw"] for h in hub_rows) / 1000,
        "placed_twh": sum(h["annual_twh"] for h in hub_rows),
    }
    for k in WORKLOADS:
        built = sum(a[k] for a in allocations.values())
        summary[f"{k}_target_gw"] = demand.target[k] / 1000
        summary[f"{k}_need_gw"] = extra[k] / 1000
        summary[f"{k}_gap_gw"] = max(0, extra[k] - built) / 1000
    return summary, hub_rows, market_rows, [{**keys, **asdict(f)} for f in flows]


def simulate_capacity(
    hubs_csv: Path | None = None, *, max_rtt_ms: float = 20, domestic_inference: bool = False
) -> CapacityStudy:
    """Run independent screens for each inhabited continent."""
    hubs, markets = load_geography(hubs_csv)
    summaries, sites, cities, routes = [], [], [], []
    for scenario in SCENARIOS:
        for continent in WEIGHTS:
            totals, hub_rows, market_rows, assignment_rows = _region(
                continent,
                scenario,
                [h for h in hubs if h.continent == continent],
                [m for m in markets if m.continent == continent],
                max_rtt_ms,
                domestic_inference,
            )
            summaries.append(totals)
            sites.extend(hub_rows)
            cities.extend(market_rows)
            routes.extend(assignment_rows)
    return CapacityStudy(
        pd.DataFrame(summaries),
        pd.DataFrame(sites),
        pd.DataFrame(cities),
        pd.DataFrame(
            routes,
            columns=["scenario", "continent", "hub", "workload", "it_mw", "origin", "rtt_ms"],
        ),
    )


def export_capacity_study(
    output: Path,
    hubs_csv: Path | None = None,
    *,
    max_rtt_ms: float = 20,
    domestic_inference: bool = False,
) -> CapacityStudy:
    """Write all cases, a GIS layer and an offline map. No map tiles or API keys."""
    study = simulate_capacity(
        hubs_csv, max_rtt_ms=max_rtt_ms, domestic_inference=domestic_inference
    )
    output.mkdir(parents=True, exist_ok=True)
    records = {}
    for name in ("summary", "hubs", "markets", "assignments"):
        table = getattr(study, name)
        table.to_csv(output / f"{name}.csv", index=False, float_format="%.9f")
        records[name] = json.loads(table.to_json(orient="records", double_precision=8))
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [h["lon"], h["lat"]]},
            "properties": h,
        }
        for h in records["hubs"]
    ]
    (output / "hubs.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8"
    )
    for name in ("continental_hubs.csv", "hub_sources.json", "capacity_cities.csv"):
        content = (
            hubs_csv.read_text(encoding="utf-8")
            if hubs_csv and name == "continental_hubs.csv"
            else data_text(name)
        )
        (output / name).write_text(content, encoding="utf-8")
    template = files("datacenter_simulator").joinpath("utilities", "continental_capacity.html")
    payload = json.dumps(records, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    html = template.read_text(encoding="utf-8").replace(
        "__OUTLINES__", data_text("capacity_outlines.json")
    )
    (output / "atlas.html").write_text(html.replace("__DATA__", payload), encoding="utf-8")
    return study


def main() -> None:
    """Run the offline atlas as a module."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/continental-capacity"))
    parser.add_argument("--hubs", type=Path, help="Override the continental_hubs.csv assumptions")
    parser.add_argument("--max-rtt-ms", type=float, default=20, help="Inference network budget")
    parser.add_argument("--domestic-inference", action="store_true", help="Match country codes")
    args = parser.parse_args()
    study = export_capacity_study(
        args.output,
        args.hubs,
        max_rtt_ms=args.max_rtt_ms,
        domestic_inference=args.domestic_inference,
    )
    print(
        study.summary[
            ["scenario", "continent", "target_it_gw", "need_it_gw", "placed_it_gw", "gap_it_gw"]
        ]
        .round(3)
        .to_string(index=False)
    )
    print("Antarctica is outside this commercial demand model. All connection limits are assumed.")
    print((args.output / "atlas.html").resolve())


if __name__ == "__main__":
    main()
