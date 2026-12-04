"""Independent physical and evidence-boundary tests for Spain site screening.

All geometry and supporting documents in this module are synthetic. Rectangles
are built in metres and transformed to CRS84 so area/distance expectations do
not reuse the implementation's screening calculations.
"""

from copy import deepcopy
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from pyproj import Transformer
from shapely.geometry import Polygon, box, mapping
from shapely.ops import transform

from datacenter_simulator.methods.site_selection import (
    evaluate_siting,
    screen_grid_nodes,
    summarize_weather,
)
from datacenter_simulator.models.site_selection import SitingDataset, SitingRequirements

TO_WGS84 = Transformer.from_crs("EPSG:32630", "OGC:CRS84", always_xy=True)
X, Y = 355_000, 4_600_000
DATE = "2026-12-01"
FLOOD_KEYS = ("flood_10", "flood_100", "flood_500", "flood_zfp")


def geo(geometry):
    return mapping(transform(TO_WGS84.transform, geometry))


def feature(geometry, *, properties=None, feature_id="synthetic-feature"):
    return {
        "type": "Feature",
        "id": feature_id,
        "geometry": geo(geometry),
        "properties": properties or {},
    }


def layer(features=(), *, coverage="complete_for_query", bounds=None):
    return {
        "type": "FeatureCollection",
        "features": list(features),
        "coverage_status": coverage,
        "source_id": "synthetic-source",
        "query_bbox": bounds
        or list(transform(TO_WGS84.transform, box(X - 1000, Y - 1000, X + 2000, Y + 2000)).bounds),
    }


def node(node_id="node", *, capacity=200, x=X + 500, y=Y + 150, **kwargs):
    longitude, latitude = TO_WGS84.transform(x, y)
    return {
        "node_id": node_id,
        "name": f"Synthetic {node_id}",
        "demand_capacity_mw": capacity,
        "capacity_basis": "demand",
        "validity_status": "synthetic",
        "as_of": DATE,
        "latitude": latitude,
        "longitude": longitude,
        "voltage_kv": 220,
        "queued_demand_mw": None,
        "source_id": "synthetic-grid-source",
        "coordinate_source": "Synthetic surveyed point",
        **kwargs,
    }


def reviewed_properties():
    values = {
        "zoning_status": "compatible",
        "availability_status": "available",
        "grid_connection_status": "confirmed",
        "other_protected_land_status": "clear",
        "maximum_height_m": 15,
        "independent_fiber_routes": 2,
        "water_available_m3_day": 200,
        "slope_deg": 1,
        "fiber_distance_km": 0.5,
        "price_eur_m2": 50,
    }
    properties = {"parcel_id": "parcel", "name": "Synthetic 400 × 300 m parcel", **values}
    for key in values:
        properties[f"{key}_source"] = "https://example.test/synthetic-review"
        properties[f"{key}_as_of"] = DATE
    return properties


@pytest.fixture
def data():
    layers = {
        "parcels": layer(
            [
                feature(
                    box(X, Y, X + 400, Y + 300),
                    properties=reviewed_properties(),
                )
            ]
        ),
        "flood_coverage": layer([feature(box(X - 100, Y - 100, X + 500, Y + 400))]),
        "protected_natura": layer(),
        **{key: layer() for key in FLOOD_KEYS},
    }
    return SitingDataset(grid=pd.DataFrame([node()]), layers=layers, metadata={"synthetic": True})


def gate(study, criterion):
    return study.gates[study.gates.criterion == criterion].iloc[0]


def properties(data):
    return data.layers["parcels"]["features"][0]["properties"]


def test_facility_requirement_includes_peak_pue_and_separate_margin():
    requirements = SitingRequirements(it_load_mw=100, design_pue=1.3, power_margin_fraction=0.1)
    assert requirements.required_import_mw == pytest.approx(143)
    screened = screen_grid_nodes(
        pd.DataFrame(
            [
                node("below", capacity=142.99),
                node("boundary", capacity=143),
                node("above", capacity=143.01),
            ]
        ),
        requirements,
    ).set_index("node_id")
    assert screened.loc["below", "capacity_status"] == "fail"
    assert screened.loc["boundary", "capacity_status"] == "pass"
    assert screened.loc["above", "capacity_status"] == "pass"
    assert screened.loc["boundary", "capacity_margin_mw"] == pytest.approx(0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"design_pue": 0.99},
        {"it_load_mw": float("nan")},
        {"maximum_slope_deg": 90},
        {"power_margin_fraction": -0.1},
        {"minimum_independent_fiber_routes": True},
        {"grid_distance_weight": 0.5},
    ],
)
def test_invalid_engineering_policy_is_rejected(kwargs):
    with pytest.raises(ValueError):
        SitingRequirements(**kwargs)


@pytest.mark.parametrize(
    "updates",
    [
        {"capacity_basis": "generation"},
        {"demand_capacity_mw": None},
        {"as_of": "2025-01-01"},
        {"as_of": "2027-01-01"},
        {"validity_status": "withdrawn_historical"},
        {"validity_status": "unknown"},
    ],
)
def test_unusable_capacity_never_becomes_a_pass(updates):
    screened = screen_grid_nodes(pd.DataFrame([{**node(), **updates}]), SitingRequirements())
    assert screened.capacity_status.iloc[0] == "unknown"


def test_zero_capacity_is_not_missing_and_duplicate_node_ids_are_rejected():
    screened = screen_grid_nodes(pd.DataFrame([node(capacity=0)]), SitingRequirements())
    assert screened.capacity_status.iloc[0] == "fail"
    with pytest.raises(ValueError, match="unique"):
        screen_grid_nodes(pd.DataFrame([node(), node()]), SitingRequirements())


def test_missing_requested_grid_category_cannot_reuse_a_different_category():
    grid = pd.DataFrame(
        [
            node(
                capacity=1000,
                grid_level="transmission",
                capacity_category="cep_cad1",
                demand_capacity_cep_cad1_mw=1000,
            )
        ]
    )
    requirements = SitingRequirements(grid_demand_category="cep_cad2")
    screened = screen_grid_nodes(grid, requirements)
    assert screened.capacity_status.iloc[0] == "unknown"


def test_rectangular_area_setback_and_grid_distance_use_metres(data):
    study = evaluate_siting(data)
    row = study.candidates.iloc[0]
    # 400 × 300 m; a 10 m setback leaves 380 × 280 m.
    assert row.plot_area_m2 == pytest.approx(120_000, abs=0.01)
    assert row.mapped_buildable_area_m2 == pytest.approx(106_400, abs=0.01)
    # The node is 100 m from the boundary, 300 m from the centre.
    assert row.grid_distance_km == pytest.approx(0.1, abs=1e-8)
    assert row.assumed_connection_route_allowance_eur == pytest.approx(100_000, abs=0.1)
    assert row.indicative_land_cost_eur == pytest.approx(6_000_000, abs=1)
    assert row.status == "passes_screen"


def test_overlapping_hazards_are_subtracted_once_and_fail_closed(data):
    data.layers["flood_500"] = layer([feature(box(X, Y, X + 200, Y + 300))])
    data.layers["protected_natura"] = layer([feature(box(X, Y + 200, X + 400, Y + 300))])
    study = evaluate_siting(data)
    row = study.candidates.iloc[0]
    # CRS84 straight segments differ slightly from the original UTM segments.
    assert row.flood_overlap_fraction == pytest.approx(0.5, abs=1e-5)
    assert row.natura_overlap_fraction == pytest.approx(1 / 3, abs=1e-5)
    # After the setback, only the lower-right 190 × 190 m remains.
    assert row.mapped_buildable_area_m2 == pytest.approx(36_100, abs=1)
    assert gate(study, "flood").status == "fail"
    assert gate(study, "natura_2000").status == "fail"
    assert row.status == "rejected"


def test_empty_flood_layers_without_survey_coverage_are_unknown(data):
    del data.layers["flood_coverage"]
    study = evaluate_siting(data)
    assert gate(study, "flood").status == "unknown"
    assert study.candidates.iloc[0].status == "needs_evidence"
    assert pd.isna(study.candidates.iloc[0].score_buildable_area)
    # Unknown buildable-area and climate components retain their 30% + 20% interval.
    assert study.candidates.iloc[0].score_upper - study.candidates.iloc[0].score_lower == (
        pytest.approx(50)
    )


def test_all_four_flood_layers_and_full_survey_footprint_are_needed(data):
    del data.layers["flood_10"]
    assert gate(evaluate_siting(data), "flood").status == "unknown"
    data.layers["flood_10"] = layer()
    data.layers["flood_coverage"] = layer([feature(box(X, Y, X + 100, Y + 300))])
    assert gate(evaluate_siting(data), "flood").status == "unknown"


def test_partial_or_small_query_cannot_clear_entire_parcel(data):
    data.layers["flood_100"]["coverage_status"] = "partial"
    assert gate(evaluate_siting(data), "flood").status == "unknown"
    data.layers["flood_100"]["coverage_status"] = "complete_for_query"
    data.layers["protected_natura"]["query_bbox"] = list(
        transform(TO_WGS84.transform, box(X, Y, X + 100, Y + 100)).bounds
    )
    assert gate(evaluate_siting(data), "natura_2000").status == "unknown"


def test_invalid_or_repaired_geometry_cannot_be_a_clearance(data):
    properties(data)["geometry_review_required"] = True
    study = evaluate_siting(data)
    assert gate(study, "parcel_geometry").status == "unknown"
    assert study.candidates.iloc[0].status == "needs_evidence"
    assert pd.isna(study.candidates.iloc[0].score_buildable_area)
    data.layers["parcels"]["features"][0]["geometry"] = geo(
        Polygon(
            [
                (X, Y),
                (X + 400, Y + 300),
                (X + 400, Y),
                (X, Y + 300),
                (X, Y),
            ]
        )
    )
    assert evaluate_siting(data).candidates.iloc[0].status == "rejected"


def test_repaired_hazard_geometry_keeps_negative_screen_unknown(data):
    data.layers["flood_100"] = layer(
        [
            feature(
                box(X - 300, Y, X - 200, Y + 100),
                properties={"geometry_review_required": True},
            )
        ]
    )
    assert gate(evaluate_siting(data), "flood").status == "unknown"


def test_review_values_require_current_sources_not_assertions(data):
    del properties(data)["zoning_status_source"]
    properties(data)["water_available_m3_day_as_of"] = "2024-01-01"
    study = evaluate_siting(data)
    assert gate(study, "zoning_status").status == "unknown"
    assert gate(study, "water_available_m3_day").status == "unknown"
    assert study.candidates.iloc[0].status == "needs_evidence"


def test_stale_price_remains_unknown_and_does_not_improve_score(data):
    current = evaluate_siting(data).candidates.iloc[0]
    properties(data)["price_eur_m2"] = 0
    properties(data)["price_eur_m2_as_of"] = "2024-01-01"
    study = evaluate_siting(data)
    stale = study.candidates.iloc[0]
    assert gate(study, "land_price").status == "unknown"
    assert pd.isna(stale.price_eur_m2)
    assert pd.isna(stale.indicative_land_cost_eur)
    assert stale.score_lower < current.score_lower
    assert stale.score_upper > current.score_upper


@pytest.mark.parametrize("name", ["slope_deg", "fiber_distance_km"])
def test_nonphysical_negative_review_measurement_cannot_pass(data, name):
    properties(data)[name] = -1
    assert gate(evaluate_siting(data), name).status != "pass"


def test_nearer_insufficient_grid_does_not_hide_usable_nearby_node(data):
    data.grid = pd.DataFrame(
        [
            node("too-small", capacity=50, x=X + 410),
            node("usable", capacity=200, x=X + 900),
        ]
    )
    study = evaluate_siting(data)
    assert study.candidates.iloc[0].grid_node_id == "usable"
    assert study.candidates.iloc[0].grid_distance_km == pytest.approx(0.5, abs=1e-8)
    assert gate(study, "published_grid_capacity").status == "pass"


def test_unlocated_potential_grid_node_prevents_false_global_rejection(data):
    data.grid = pd.DataFrame(
        [
            node("too-small", capacity=50),
            node("unlocated", capacity=200, latitude=None, longitude=None),
        ]
    )
    study = evaluate_siting(data)
    assert len(study.grid_screen) == 2
    assert gate(study, "published_grid_capacity").status == "unknown"
    assert any("coordinates" in warning for warning in study.warnings)


def test_withdrawn_grid_publication_cannot_pass_even_with_recent_date(data):
    data.grid.loc[0, "validity_status"] = "withdrawn_historical"
    study = evaluate_siting(data)
    assert gate(study, "published_grid_capacity").status == "unknown"
    assert pd.isna(study.candidates.iloc[0].score_grid_distance)
    assert study.candidates.iloc[0].status == "needs_evidence"


def test_nearby_generation_is_context_not_supply_or_reserved_grid_capacity(data):
    location = node()
    data.projects = pd.DataFrame(
        [
            {
                "project_id": "planned-pv",
                "category": "solar",
                "capacity_mw": 10_000,
                "status": "planned",
                "longitude": location["longitude"],
                "latitude": location["latitude"],
            },
            {
                "project_id": "existing-dc",
                "category": "data_centers",
                "capacity_mw": 100,
                "status": "operational",
                "longitude": location["longitude"],
                "latitude": location["latitude"],
            },
        ]
    )
    data.grid.loc[0, "demand_capacity_mw"] = 0
    study = evaluate_siting(data)
    assert len(study.nearby_projects) == 2
    assert study.nearby_projects.capacity_not_assumed_deliverable.all()
    assert gate(study, "published_grid_capacity").status == "fail"
    assert study.candidates.iloc[0].published_demand_capacity_mw == 0


def test_required_unknowns_control_status_and_sort_before_rejections(data):
    unknown = deepcopy(data.layers["parcels"]["features"][0])
    unknown["properties"]["parcel_id"] = "unknown"
    unknown["properties"]["availability_status"] = "unknown"
    rejected = deepcopy(data.layers["parcels"]["features"][0])
    rejected["properties"]["parcel_id"] = "rejected"
    rejected["properties"]["zoning_status"] = "prohibited"
    rejected["properties"]["price_eur_m2"] = 0
    data.layers["parcels"]["features"].extend([rejected, unknown])
    study = evaluate_siting(data)
    assert study.candidates.status.tolist() == ["passes_screen", "needs_evidence", "rejected"]
    assert study.candidates.review_order.tolist() == [1, 2, 3]


def test_duplicate_parcel_ids_are_rejected(data):
    data.layers["parcels"]["features"] *= 2
    with pytest.raises(ValueError, match="unique"):
        evaluate_siting(data)


def weather_frame(hours=24, temperature=20):
    return pd.DataFrame(
        {
            "temp_air_c": np.full(hours, temperature),
        },
        index=pd.date_range("2025-01-01", periods=hours, freq="h", tz="UTC"),
    )


def test_weather_gaps_and_invalid_temperatures_are_neither_filled_nor_annualized():
    frame = weather_frame(4)
    frame.iloc[1, 0] = 100
    frame = frame.drop(frame.index[2])
    climate, cooling = summarize_weather({"site": frame}, [], SitingRequirements())
    row = climate.iloc[0]
    assert row.expected_hours == 4
    assert row.valid_temperature_hours == 2
    assert row.coverage_fraction == pytest.approx(0.5)
    assert not row.complete_period
    assert not row.climate_score_eligible
    assert (cooling.evaluated_hours == 2).all()
    assert (cooling.it_energy_mwh == 200).all()
    assert (cooling.it_plus_cooling_ratio > 1).all()


@pytest.mark.parametrize(
    "index",
    [
        pd.date_range("2025-01-01", periods=3, freq="h"),
        pd.DatetimeIndex(["2025-01-01T00:00Z", "2025-01-01T00:00Z"]),
        pd.date_range("2025-01-01T00:30Z", periods=3, freq="h"),
    ],
)
def test_naive_duplicate_and_nonhourly_weather_times_are_rejected(index):
    frame = pd.DataFrame({"temp_air_c": np.full(len(index), 20)}, index=index)
    with pytest.raises(ValueError):
        summarize_weather({"site": frame}, [], SitingRequirements())


def test_short_weather_sample_does_not_create_climate_score(data):
    data.weather = {"site": weather_frame(24, temperature=20)}
    location = node()
    data.weather_locations = [
        {
            "site_id": "site",
            "latitude": location["latitude"],
            "longitude": location["longitude"],
        }
    ]
    study = evaluate_siting(data)
    assert study.climate.iloc[0].complete_period
    assert not study.climate.iloc[0].climate_score_eligible
    assert pd.isna(study.candidates.iloc[0].score_climate)


def test_complete_year_weather_scores_only_inside_configured_radius(data):
    frame = weather_frame(8760)
    frame.iloc[:876, 0] = 40
    data.weather = {"site": frame}
    location = node()
    data.weather_locations = [
        {
            "site_id": "site",
            "latitude": location["latitude"],
            "longitude": location["longitude"],
        }
    ]
    study = evaluate_siting(data)
    assert study.climate.iloc[0].hot_hour_fraction == pytest.approx(0.1)
    assert study.candidates.iloc[0].score_climate == pytest.approx(0.9)
    assert study.candidates.iloc[0].evidence_fraction == pytest.approx(1)
    candidate = study.candidates.iloc[0]
    assert candidate.score_lower == pytest.approx(candidate.score_upper)
    requirements = replace(SitingRequirements(), weather_radius_km=0.001)
    far = evaluate_siting(data, requirements).candidates.iloc[0]
    assert pd.isna(far.score_climate)


def test_imagery_footprint_must_intersect_parcel(data):
    data.imagery = layer(
        [
            feature(box(X - 50, Y - 50, X + 450, Y + 350), feature_id="overlap"),
            feature(box(X + 1000, Y + 1000, X + 1100, Y + 1100), feature_id="distant"),
        ]
    )
    study = evaluate_siting(data)
    assert study.imagery_links.scene_id.tolist() == ["overlap"]
