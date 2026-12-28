"""Physical, geographic and accounting checks for the 2030 capacity atlas."""

import json
import sys
from dataclasses import replace
from io import StringIO
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.analysis.continental_capacity import (
    CapacityStudy,
    main,
    simulate_capacity,
)
from datacenter_simulator.methods.continental_capacity import (
    allocate_capacity,
    annual_facility_twh,
    fibre_rtt_ms,
)
from datacenter_simulator.models.continental_capacity import Hub, Market
from datacenter_simulator.use_cases.continental_capacity import data_text, load_geography

HUB = Hub("Europe", "West", "ES", 0, 0, 125, 1.25, True, "Check grid", "https://example.org")
CITY = Market("Europe", "Central", "ES", 0, 0, 1)


def test_latency_constrained_rerouting_beats_nearest_first() -> None:
    # Each hub can host 100 MW IT. Only Central can reach East within 7 ms.
    east = replace(HUB, name="East", lon=2)
    remote = replace(CITY, name="Remote", lon=-2)
    assert fibre_rtt_ms(CITY, HUB) == 3
    assert fibre_rtt_ms(CITY, east) == pytest.approx(3 + 2 * 1.35 * 222.639 / 200, abs=1e-4)
    flows = allocate_capacity(
        [HUB, east],
        [CITY, remote],
        training_mw=0,
        inference_mw=200,
        conventional_mw=0,
        max_rtt_ms=7,
    )
    assert {(f.origin, f.hub): f.it_mw for f in flows} == {
        ("Remote", "West"): 100,
        ("Central", "East"): 100,
    }


def test_population_and_inference_policy_do_not_reassign_unreachable_demand() -> None:
    markets = [CITY, replace(CITY, name="Overseas", country="PT", population=3)]
    demand = dict(training_mw=5, inference_mw=80, conventional_mw=60)
    site = replace(HUB, training=False)
    flows = allocate_capacity([site], markets, domestic_inference=True, **demand)
    assert {f.workload: f.it_mw for f in flows} == {"inference": 20, "conventional": 60}
    flows = allocate_capacity([HUB], markets, max_rtt_ms=2, **demand)
    assert {f.workload: f.it_mw for f in flows} == {"training": 5, "conventional": 60}
    flows = allocate_capacity([HUB], markets, max_rtt_ms=3, **demand)
    assert sum(f.it_mw for f in flows if f.workload == "inference") == pytest.approx(80)
    assert sum(f.it_mw for f in flows) == pytest.approx(100)
    assert not allocate_capacity([replace(HUB, grid_mw=0)], markets, **demand)


@pytest.mark.parametrize(
    "changes",
    [
        {"pue": 0.9},
        {"grid_mw": -1},
        {"local_mw": float("inf")},
        {"lat": float("nan")},
        {"lon": -181},
        {"training": "0"},
        {"source": ""},
        {"screen": " "},
    ],
)
def test_invalid_hub(changes: dict) -> None:
    with pytest.raises(ValueError):
        replace(HUB, **changes)


def test_invalid_demands_and_mixed_geographies() -> None:
    with pytest.raises(ValueError):
        replace(CITY, population=0)
    for hubs, demand in [
        ([HUB], float("nan")),
        ([HUB, HUB], 1),
        ([replace(HUB, continent="Asia")], 1),
    ]:
        with pytest.raises(ValueError):
            allocate_capacity(hubs, [CITY], training_mw=0, inference_mw=demand, conventional_mw=0)


def test_nameplate_and_annual_energy_have_different_boundaries() -> None:
    # 100 MW IT, 125 MW at design, 52 MW average IT for the representative day.
    expected = (40 * 0.75 + 20 * 0.40 + 40 * 0.35) * 1.25 * 8760 / 1e6
    assert annual_facility_twh(40, 20, 40, 1.25, 125) == pytest.approx(expected)
    with pytest.raises(ValueError, match="connection"):
        annual_facility_twh(40, 20, 40, 1.25, 124)


@pytest.fixture(scope="module")
def study() -> CapacityStudy:
    return simulate_capacity()


def test_geography_and_evidence() -> None:
    rings = json.loads(data_text("capacity_outlines.json"))
    assert rings and all(len(r) >= 4 and r[0] == r[-1] for r in rings)
    hubs, markets = load_geography()
    regions = {"Africa", "Asia", "Europe", "North America", "Oceania", "South America"}
    assert {h.continent for h in hubs} == {m.continent for m in markets} == regions
    assert all(urlparse(h.source).hostname and h.screen.strip() for h in hubs)
    assert {h.name for h in hubs if not (h.grid_mw or h.local_mw)} >= {
        "Amsterdam",
        "Dublin",
        "Singapore",
    }
    assert {m.continent for m in markets if m.country == "MX"} == {"North America"}
    assert {m.continent for m in markets if m.country == "TR"} == {"Asia"}


def test_targets_and_sensitivities(study: CapacityStudy) -> None:
    total = study.summary.groupby("scenario").sum(numeric_only=True)
    np.testing.assert_allclose(total.stock_it_gw, 82)
    assert total.target_it_gw.to_dict() == pytest.approx(
        {"Lower": 171, "Reference": 219, "High": 298, "Delayed": 219, "Local": 219}
    )
    for workload, gw in [("training", 62), ("inference", 93), ("conventional", 64)]:
        assert total.loc["Reference", f"{workload}_target_gw"] == pytest.approx(gw)
    eu = study.summary[study.summary.continent == "Europe"].set_index("scenario")
    assert eu.loc["Reference", "target_it_gw"] == pytest.approx(35)
    assert eu.loc["High", "target_it_gw"] == pytest.approx(35 * 298 / 219)
    assert eu.loc["Delayed", "gap_it_gw"] > eu.loc["Reference", "gap_it_gw"] > 0
    assert eu.loc["Local", "gap_it_gw"] == pytest.approx(0, abs=1e-8)
    athens = study.markets[study.markets.name == "Athens"].set_index("scenario")
    assert athens.loc["Reference", "gap_mw"] > 0
    assert athens.loc["Local", "gap_mw"] == pytest.approx(0, abs=1e-7)


def test_every_allocation_balances(study: CapacityStudy) -> None:
    keys = ["scenario", "continent"]
    hubs, markets, flows = study.hubs, study.markets, study.assignments
    summary = study.summary.set_index(keys)
    assert summary.index.is_unique and len(summary) == 30
    assert (hubs.facility_mw <= hubs.grid_mw + 1e-6).all()
    assert (hubs.loc[~hubs.training, "training_mw"] == 0).all()
    np.testing.assert_allclose(hubs.added_it_mw * hubs.pue, hubs.facility_mw)
    np.testing.assert_allclose(markets.served_mw + markets.gap_mw, markets.inference_mw)
    assert flows.it_mw.gt(0).all()
    inference = flows[flows.workload == "inference"]
    assert inference.rtt_ms.between(3, 20).all()
    for rows, routes, key, column in [
        (hubs, flows, "hub", "added_it_mw"),
        (markets, inference, "origin", "served_mw"),
    ]:
        actual = routes.groupby([*keys, key]).it_mw.sum()
        expected = rows.set_index([*keys, "name"])[column]
        np.testing.assert_allclose(actual.reindex(expected.index, fill_value=0), expected)
    np.testing.assert_allclose(
        summary.stock_it_gw + summary.placed_it_gw + summary.gap_it_gw, summary.target_it_gw
    )
    np.testing.assert_allclose(
        hubs.groupby(keys).annual_twh.sum().reindex(summary.index), summary.placed_twh
    )
    for workload in ("inference", "training", "conventional"):
        placed = hubs.groupby(keys)[f"{workload}_mw"].sum().reindex(summary.index) / 1000
        np.testing.assert_allclose(
            placed + summary[f"{workload}_gap_gw"], summary[f"{workload}_need_gw"]
        )


def test_cli_replays_custom_inputs_and_exports_safe_map(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "custom.csv"
    marker = "</script><script>custom_note</script>"
    sites = pd.read_csv(StringIO(data_text("continental_hubs.csv")), keep_default_na=False)
    sites.loc[0, "screen"] = marker
    raw = sites.to_csv(index=False, lineterminator="\n")
    source.write_text(raw, encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "atlas",
            "--output",
            str(tmp_path),
            "--hubs",
            str(source),
            "--max-rtt-ms",
            "10",
            "--domestic-inference",
        ],
    )
    main()
    html = (tmp_path / "atlas.html").read_text(encoding="utf-8")
    assert "custom_note" in html and marker not in html
    assert "__DATA__" not in html and "__OUTLINES__" not in html
    assert (tmp_path / "continental_hubs.csv").read_text(encoding="utf-8") == raw
    summary = pd.read_csv(tmp_path / "summary.csv")
    assert summary.domestic_inference.all() and summary.max_rtt_ms.eq(10).all()
    flows = pd.read_csv(tmp_path / "assignments.csv")
    assert flows.rtt_ms.dropna().between(3, 10).all()
    assert len(pd.read_csv(tmp_path / "markets.csv")) == 5 * len(load_geography()[1])
    data = json.loads((tmp_path / "hubs.geojson").read_text(encoding="utf-8"))
    assert data["type"] == "FeatureCollection"
    assert len(data["features"]) == len(pd.read_csv(tmp_path / "hubs.csv"))
    for feature in data["features"]:
        props = feature["properties"]
        assert feature["geometry"] == {"type": "Point", "coordinates": [props["lon"], props["lat"]]}
