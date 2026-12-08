"""Synthetic boundary tests; private EDI data are never test fixtures."""

import hashlib
import json
import traceback
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.connectors.site_selection_edi import fetch_edi_weather, load_edi_projects


def project(root, category, rows):
    path = root / f"catalogues/{category}/records/projects/example.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def test_inventory_keeps_unlocated_status_unknown_and_capacity_boundaries(tmp_path):
    project(
        tmp_path,
        "data_centers",
        [
            {
                "record_id": "dc",
                "country_code": "ESP",
                "name": "Example campus",
                "status": "unknown",
                "grid_capacity_mw": 120,
                "record_scope": "campus",
                "aggregation_role": "aggregate",
                "sources": ["operator"],
            },
            {"record_id": "other", "country_code": "FRA"},
        ],
    )
    project(
        tmp_path,
        "pv",
        [
            {
                "record_id": "pv",
                "country_code": "ESP",
                "latitude": 40,
                "longitude": -3,
                "capacity_dc_mw": 20,
                "status": "announced",
            },
        ],
    )
    result = load_edi_projects(tmp_path)
    assert len(result.records) == 2
    dc = result.records[result.records.category == "data_centers"].iloc[0]
    assert pd.isna(dc.latitude) and pd.isna(dc.capacity_mw)
    assert dc.grid_capacity_mw == 120 and dc.status == "unknown"
    assert dc.source_ids == ["operator"]
    assert not dc.capacity_aggregation_eligible
    pv = result.records[result.records.category == "pv"].iloc[0]
    assert pv.capacity_mw == 20 and pv.capacity_basis == "capacity_dc_mw"
    assert result.coverage.set_index("category").loc["wind", "status"] == "missing"
    assert not result.provenance["national_census"]


def test_inventory_pin_checks_content_not_only_claimed_commit(tmp_path):
    path = project(tmp_path, "pv", [{"record_id": "a", "country_code": "ESP"}])
    data = path.read_bytes()
    digest = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    manifest = {
        "commit": "a" * 40,
        "files": [
            {"path": path.relative_to(tmp_path).as_posix(), "sha": digest},
            {"path": "catalogues/pv/records/projects/missing.jsonl", "sha": "b" * 40},
        ],
    }
    (tmp_path / "edi-source-manifest.json").write_text(json.dumps(manifest))
    result = load_edi_projects(tmp_path, expected_commit="a" * 40, categories=["pv"])
    assert result.coverage.iloc[0].status == "partial_snapshot"
    assert not result.provenance["snapshot_complete"]
    path.write_text(path.read_text().replace('"ESP"', '"FRA"'))
    with pytest.raises(ValueError, match="pinned"):
        load_edi_projects(tmp_path, expected_commit="a" * 40)


def test_generated_parquet_preserves_arrow_source_lists_and_null_status(tmp_path):
    pytest.importorskip("pyarrow")
    path = tmp_path / "artifacts/pv/projects.parquet"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "record_id": "pv",
                "country_code": "ESP",
                "name": None,
                "sources": ["original-source"],
                "status": None,
                "capacity_ac_mw": 12,
            }
        ]
    ).to_parquet(path, index=False)
    result = load_edi_projects(tmp_path, categories=["pv"])
    assert result.records.iloc[0].source_ids == ["original-source"]
    assert result.records.iloc[0].status == "unknown"
    assert result.records.iloc[0]["name"] == "pv"
    assert not result.provenance["snapshot_pinned"]


class WeatherClient:
    def __init__(self, *, duplicate=False, missing=False, missing_first=False):
        self.calls = 0
        self.duplicate = duplicate
        self.missing = missing
        self.missing_first = missing_first

    def iter_weather(self, sites, start, end, *, workers):
        self.calls += 1
        index = pd.date_range(
            start, pd.Timestamp(end) + pd.Timedelta(days=1), inclusive="left", freq="h", tz="UTC"
        )
        frame = pd.DataFrame(
            {
                "timestamp": index,
                "temperature_c": np.arange(len(index)),
                "relative_humidity_percent": 50.0,
                "wind_speed_ms": 2.0,
                "ghi_wm2": 100.0,
            }
        )
        if self.duplicate:
            frame.loc[1, "timestamp"] = frame.loc[0, "timestamp"]
        if self.missing:
            frame = frame.iloc[:-1]
        if self.missing_first:
            frame = frame.iloc[1:]
        yield SimpleNamespace(
            frame=frame,
            product="era5",
            cell_latitude=41.5,
            cell_longitude=-4.75,
            request={"sha256": "example"},
        )


def test_weather_real_cell_unknown_precipitation_and_verified_replay(tmp_path):
    client = WeatherClient()
    first = fetch_edi_weather(
        41.58, -4.75, "2025-01-01", "2025-01-02", client=client, cache_directory=tmp_path
    )
    assert len(first.frame) == 48 and first.frame.precipitation_mm.isna().all()
    assert first.frame["timestamp"].iloc[-1].isoformat() == "2025-01-02T23:00:00+00:00"
    assert first.provenance["model_cells"] == [{"latitude": 41.5, "longitude": -4.75}]
    assert first.provenance["latitude"] == 41.58
    assert first.provenance["period_start"] == "2025-01-01T00:00:00+00:00"
    assert first.provenance["period_end"] == "2025-01-02T23:00:00+00:00"
    replay = fetch_edi_weather(
        41.58, -4.75, "2025-01-01", "2025-01-02", offline=True, cache_directory=tmp_path
    )
    pd.testing.assert_frame_equal(first.frame, replay.frame)
    assert client.calls == 1
    csv = next(tmp_path.glob("*.csv"))
    csv.write_text(csv.read_text() + "tampered\n")
    with pytest.raises(ValueError, match="checksum"):
        fetch_edi_weather(
            41.58, -4.75, "2025-01-01", "2025-01-02", offline=True, cache_directory=tmp_path
        )


@pytest.mark.parametrize(
    "client",
    [WeatherClient(duplicate=True), WeatherClient(missing=True), WeatherClient(missing_first=True)],
)
def test_weather_missing_or_duplicate_hours_fail(client):
    with pytest.raises(ValueError, match="each requested UTC hour"):
        fetch_edi_weather(41, -4, "2025-01-01", "2025-01-01", client=client)


@pytest.mark.parametrize(
    "error_type", ["ConnectTimeout", "ReadTimeout", "ConnectError", "HTTPStatusError"]
)
def test_native_weather_transport_errors_are_safe_layer_failures(error_type):
    httpx = pytest.importorskip("httpx")
    request = httpx.Request("GET", "https://example.test/?api_key=example-secret-token")
    extra = (
        {"response": httpx.Response(503, request=request)}
        if error_type == "HTTPStatusError"
        else {}
    )
    error = getattr(httpx, error_type)("example-secret-token", request=request, **extra)

    class NativeWeatherClient:
        def iter_weather(self, *args, **kwargs):
            raise error

    with pytest.raises(RuntimeError, match="^EDI weather service request failed$") as raised:
        fetch_edi_weather(41, -4, "2025-01-01", "2025-01-01", client=NativeWeatherClient())
    rendered = "".join(traceback.format_exception(raised.value))
    assert "example-secret-token" not in rendered
    assert raised.value.__suppress_context__
