"""Demand semantics, withdrawal and complete-source ingestion invariants."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pandas as pd
import pytest

from datacenter_simulator.connectors.site_selection_grid import (
    DISTRIBUTION_URL,
    TRANSMISSION_URL,
    _fetch_layer,
    join_grid_coordinates,
    load_cnmc_demand_cache,
    parse_cnmc_demand,
)


def _payload(kind: str = "transmission") -> dict[str, Any]:
    """Synthetic, verified-schema data, not a copy of an operator's raw dataset."""
    attrs: dict[str, Any] = {
        "OBJECTID": 7,
        "GESTOR_RED": "R1-TEST",
        "DESCRIPCION": "Synthetic operator",
        "SUBESTACION": "TEST SUBSTATION",
        "NIVEL_TENSION": 220,
        "CAP_ADMITIDA_NO_EVALUADA": 0,
        "CAP_COMPROMETIDA": 1,
        "CAP_OCUPADA": 35,
    }
    if kind == "transmission":
        attrs.update(
            CAP_DEMANDA_CEP_CAD1=173.16,
            CAP_DEMANDA_CEP_CAD2=0,
            CAP_DEMANDA_NOCEP=210.0,
            CAP_ALM_CEP=900.0,
            CAP_ALM_NOCEP=950.0,
            POSICIONES_LIBRES=2,
        )
    else:
        attrs.update(CAP_DISPONIBLE=12.5, NUDO_0=1)
    return {
        "spatialReference": {"wkid": 4326},
        "features": [{"attributes": attrs, "geometry": {"x": -4.7, "y": 41.5}}],
    }


def _parse(payload: dict[str, Any], **kwargs: Any) -> pd.DataFrame:
    options = dict(kind="transmission", reporting_period="102026", evaluated_on="2026-12-04")
    options.update(kwargs)
    return parse_cnmc_demand(payload, **options)


@pytest.mark.parametrize(
    ("category", "expected"), [("cep_cad1", 173.16), ("cep_cad2", 0), ("non_cep", 210)]
)
def test_only_requested_demand_category_is_selected(category: str, expected: float) -> None:
    row = _parse(_payload(), transmission_category=category).iloc[0]
    assert row.demand_capacity_mw == expected
    assert row.demand_capacity_cep_cad1_mw == 173.16
    assert row.demand_capacity_cep_cad2_mw == 0
    assert row.demand_capacity_non_cep_mw == 210
    assert row.capacity_basis == "demand"
    assert row.reserved_for_allocation == 1
    assert bool(row.non_additive)
    assert not bool(row.connection_right_confirmed)
    assert row.queued_demand_mw == 0
    assert row.CAP_ALM_CEP == 900  # Retained context never selected as import capacity.


def test_distribution_uses_demand_available_field_not_reserved_flag() -> None:
    row = _parse(_payload("distribution"), kind="distribution").iloc[0]
    assert row.demand_capacity_mw == 12.5
    assert row.reserved_for_allocation == 1
    assert row.capacity_field == "CAP_DISPONIBLE"
    assert row.current_status == "published_informative"


@pytest.mark.parametrize("evaluation", ["2026-11-26", "2026-12-04", "2027-02-01"])
def test_withdrawn_values_never_revive_when_suspension_ends(evaluation: str) -> None:
    row = _parse(_payload(), evaluated_on=evaluation, transmission_category="cep_cad1").iloc[0]
    assert row.demand_capacity_mw == 173.16  # Historical context is retained.
    assert row.current_status == "withdrawn_historical"
    assert row.validity_status == "withdrawn_historical"
    assert row.withdrawal_date == "2026-11-26"
    assert row.validity_source == "ree-h2030-capacity-withdrawal"


@pytest.mark.parametrize(
    ("period", "evaluation"),
    [("122026", "2026-12-10"), ("012027", "2027-01-27"), ("022027", "2027-02-28")],
)
def test_new_reporting_month_does_not_prove_replacement_capacity(
    period: str, evaluation: str
) -> None:
    row = _parse(_payload(), reporting_period=period, evaluated_on=evaluation).iloc[0]
    assert row.current_status == "unverified_planning_basis"
    assert row.planning_basis is None
    assert row.withdrawal_date is None
    assert row.validity_source == "ree-h2030-capacity-withdrawal"


def test_month_precision_is_not_a_precise_measurement_day() -> None:
    row = _parse(_payload(), evaluated_on="2026-11-25").iloc[0]
    assert row.reporting_period == "2026-10"
    assert row.as_of == "2026-10-01"
    assert row.date_precision == "month"
    assert row.current_status == "published_informative"
    assert row.coordinate_source == row.source_id
    assert row.node_id == "cnmc:transmission:102026:R1-TEST:7"


def test_null_capacity_queue_and_geometry_remain_unknown() -> None:
    payload = _payload()
    payload["features"][0]["attributes"]["CAP_DEMANDA_CEP_CAD2"] = None
    del payload["features"][0]["attributes"]["CAP_ADMITIDA_NO_EVALUADA"]
    payload["features"][0]["geometry"] = None
    row = _parse(payload).iloc[0]
    assert pd.isna(row.demand_capacity_mw)
    assert pd.isna(row.queued_demand_mw)
    assert pd.isna(row.latitude) and pd.isna(row.longitude)
    assert row.coordinate_source is None


@pytest.mark.parametrize("geometry", [{"x": 0, "y": 0}, {"x": -4.7, "y": 99}])
def test_invalid_coordinates_are_not_guessed(geometry: dict[str, float]) -> None:
    payload = _payload()
    payload["features"][0]["geometry"] = geometry
    assert _parse(payload).latitude.isna().all()


@pytest.mark.parametrize("value", [-1, True, "173.16", float("inf")])
def test_invalid_or_unrecognized_capacity_encoding_is_rejected(value: Any) -> None:
    payload = _payload()
    payload["features"][0]["attributes"]["CAP_DEMANDA_CEP_CAD2"] = value
    with pytest.raises(ValueError, match="numeric JSON|finite and nonnegative"):
        _parse(payload)


def test_generation_schema_is_never_reinterpreted_as_demand() -> None:
    payload = _payload()
    del payload["features"][0]["attributes"]["CAP_DEMANDA_CEP_CAD2"]
    payload["features"][0]["attributes"]["CAP_GENERACION"] = 1000
    with pytest.raises(ValueError, match="unsupported CNMC"):
        _parse(payload)


@pytest.mark.parametrize("error", ["projection", "partial", "duplicate", "empty", "flag"])
def test_ambiguous_or_incomplete_snapshots_fail_closed(error: str) -> None:
    payload = _payload()
    if error == "projection":
        payload["spatialReference"] = {"wkid": 25830}
    elif error == "partial":
        payload["exceededTransferLimit"] = True
    elif error == "duplicate":
        payload["features"].append(copy.deepcopy(payload["features"][0]))
    elif error == "empty":
        payload["features"] = []
    else:
        payload["features"][0]["attributes"]["CAP_COMPROMETIDA"] = 100
    with pytest.raises(ValueError):
        _parse(payload)


def _session(*responses: dict[str, Any]) -> Mock:
    session = Mock()
    session.get.side_effect = [Mock(json=Mock(return_value=item)) for item in responses]
    return session


def test_paginated_download_checks_reported_count() -> None:
    first = _payload()
    first["exceededTransferLimit"] = True
    second = _payload()
    second["features"][0]["attributes"]["OBJECTID"] = 8
    session = _session({"count": 2}, first, second)
    payload = _fetch_layer(session, TRANSMISSION_URL, 5)
    records = _parse(payload)
    assert len(records) == 2
    assert session.get.call_args_list[2].kwargs["params"]["resultOffset"] == 1
    assert session.get.call_args_list[1].kwargs["params"]["outSR"] == 4326


def test_partial_download_is_not_presented_as_complete() -> None:
    session = _session({"count": 2}, _payload())
    with pytest.raises(ValueError, match="fewer rows"):
        _fetch_layer(session, TRANSMISSION_URL, 5)


def test_download_never_assumes_an_omitted_response_crs() -> None:
    payload = _payload()
    del payload["spatialReference"]
    with pytest.raises(ValueError, match="explicitly declare EPSG:4326"):
        _fetch_layer(_session({"count": 1}, payload), TRANSMISSION_URL, 5)


def test_cache_replay_retains_provenance_and_withdrawal(tmp_path: Path) -> None:
    (tmp_path / "cnmc_period.json").write_text(
        json.dumps({"features": [{"attributes": {"PERIODO": "102026"}}]})
    )
    for kind in ("transmission", "distribution"):
        (tmp_path / f"cnmc_{kind}.json").write_text(json.dumps(_payload(kind)))
    (tmp_path / "ree_notice.html").write_text("Synthetic notice cache")
    receipts = {
        path.name: {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            **({"feature_count": 1} if path.suffix == ".json" else {}),
        }
        for path in tmp_path.iterdir()
    }
    manifest = {
        "schema_version": 1,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "files": receipts,
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    result = load_cnmc_demand_cache(tmp_path, evaluated_on="2026-12-04")
    assert len(result.records) == 2
    assert len(result.sources) == 3
    assert result.sources[0]["url"] == TRANSMISSION_URL
    assert result.sources[1]["url"] == DISTRIBUTION_URL
    assert all(len(item["sha256"]) == 64 for item in result.sources)
    assert result.sources[0]["license"] is None
    assert any("withdrawn" in warning for warning in result.warnings)
    assert any("non-additive" in warning for warning in result.warnings)
    assert len(load_cnmc_demand_cache(tmp_path, include_distribution=False).records) == 1
    path = tmp_path / "cnmc_transmission.json"
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        load_cnmc_demand_cache(tmp_path)
    receipts[path.name]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    receipts[path.name]["feature_count"] = 2
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="count differs"):
        load_cnmc_demand_cache(tmp_path)


def test_coordinate_join_preserves_ambiguity_existing_points_and_operator() -> None:
    nodes = pd.DataFrame(
        {
            "name": ["  unique  ", "AMBIGUOUS", "UNIQUE", "EXISTING", "TYPO UNIQU"],
            "operator": ["A", "A", "B", "A", "A"],
            "voltage_kv": [220] * 5,
            "latitude": [None, None, None, 40.0, None],
            "longitude": [None, None, None, -3.0, None],
            "coordinate_source": [None, None, None, "original", None],
        }
    )
    coordinates = pd.DataFrame(
        {
            "name": ["UNIQUE", "AMBIGUOUS", "AMBIGUOUS", "EXISTING"],
            "operator": ["A"] * 4,
            "voltage_kv": [220] * 4,
            "latitude": [41.5] * 4,
            "longitude": [-4.7] * 4,
            "coordinate_source": ["fixture"] * 4,
        }
    )
    result = join_grid_coordinates(nodes, coordinates)
    assert result.iloc[0].latitude == 41.5
    assert result.iloc[0].coordinate_source == "fixture"
    assert pd.isna(result.iloc[1].latitude)
    assert pd.isna(result.iloc[2].latitude)
    assert pd.isna(result.iloc[4].latitude)
    assert result.iloc[3].latitude == 40
    assert result.iloc[3].coordinate_source == "original"
    assert pd.isna(nodes.iloc[0].latitude)  # Input remains unchanged.
