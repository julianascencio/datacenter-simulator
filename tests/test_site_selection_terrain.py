"""Synthetic tilted DEMs and missing terrain evidence must stay distinguishable."""

from math import atan, degrees, hypot

import numpy as np
import pytest
from pyproj import Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform

from datacenter_simulator.connectors.site_selection_terrain import (
    analyze_terrain_raster,
    fetch_spain_terrain,
)

rasterio = pytest.importorskip("rasterio")
X, Y = 355_000, 4_600_000
SOURCE = {
    "source_id": "synthetic-dem",
    "url": "https://example.test/synthetic-dem",
    "as_of": "2026-12-01",
    "retrieved_at": "2026-12-04T00:00:00+00:00",
}
TO_WGS84 = Transformer.from_crs("EPSG:25830", "OGC:CRS84", always_xy=True)


def parcels(geometry=None):
    geometry = geometry if geometry is not None else box(X + 20, Y + 20, X + 80, Y + 80)
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": mapping(transform(TO_WGS84.transform, geometry)),
                "properties": {"parcel_id": "parcel"},
            }
        ],
    }


def raster(tmp_path, *, values=None, nodata=None, crs="EPSG:25830", resolution=5):
    rows, cols = np.indices((24, 24))
    if values is None:
        values = 700 + 0.1 * (cols + 0.5) * 5 + 0.05 * (120 - (rows + 0.5) * 5)
        values = values.astype("float64")
    path = tmp_path / "synthetic-dem.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=24,
        width=24,
        count=1,
        dtype=values.dtype,
        crs=crs,
        transform=rasterio.transform.from_origin(X, Y + 120, resolution, resolution),
        nodata=nodata,
    ) as ds:
        ds.write(values, 1)
    return path


def test_tilted_plane_has_independent_max_and_p95_slope(tmp_path):
    result = analyze_terrain_raster(raster(tmp_path), parcels(), source=SOURCE)
    row = result.parcel_metrics.iloc[0]
    expected = degrees(atan(hypot(0.1, 0.05)))
    assert row.slope_max_deg == pytest.approx(expected, abs=1e-6)
    assert row.slope_p95_deg == pytest.approx(expected, abs=1e-6)
    assert row.coverage_fraction == pytest.approx(1)
    assert row.pixel_resolution_x_m == 5
    assert row.override_eligible
    assert result.overrides["parcel"]["slope_deg"] == pytest.approx(expected)
    assert len(result.sources[0]["sha256"]) == 64


def test_unknown_survey_vintage_does_not_use_download_date(tmp_path):
    result = analyze_terrain_raster(
        raster(tmp_path),
        parcels(),
        source={**SOURCE, "as_of": None},
    )
    assert result.parcel_metrics.iloc[0].slope_max_deg > 0
    assert not result.parcel_metrics.iloc[0].override_eligible
    assert result.overrides == {}
    assert result.parcel_metrics.iloc[0].source_as_of is None
    assert any("download date" in warning for warning in result.warnings)


def test_nodata_hole_removes_its_gradient_halo(tmp_path):
    values = np.indices((24, 24))[1].astype(float) + 700
    values[10:13, 10:13] = -9999
    result = analyze_terrain_raster(
        raster(tmp_path, values=values, nodata=-9999),
        parcels(),
        source=SOURCE,
    )
    assert 0 < result.parcel_metrics.iloc[0].coverage_fraction < 0.99
    assert result.overrides == {}
    assert result.parcel_metrics.iloc[0].terrain_status == "incomplete"


@pytest.mark.parametrize("constant,nodata", [(0, None), (0, 0), (700, None)])
def test_zero_nodata_and_constant_surfaces_do_not_clear_slope(tmp_path, constant, nodata):
    result = analyze_terrain_raster(
        raster(tmp_path, values=np.full((24, 24), constant, dtype="float32"), nodata=nodata),
        parcels(),
        source=SOURCE,
    )
    assert result.overrides == {}
    assert not result.parcel_metrics.iloc[0].override_eligible


def test_integer_elevation_quantization_is_not_hidden(tmp_path):
    values = (np.indices((24, 24))[1] // 2 + 700).astype("int16")
    result = analyze_terrain_raster(raster(tmp_path, values=values), parcels(), source=SOURCE)
    row = result.parcel_metrics.iloc[0]
    assert row.elevation_quantization_m == 1
    assert row.slope_max_quantization_bound_deg > row.slope_max_deg
    assert result.overrides["parcel"]["slope_deg"] == row.slope_max_quantization_bound_deg


def test_raster_edge_does_not_pretend_to_cover_whole_parcel(tmp_path):
    result = analyze_terrain_raster(
        raster(tmp_path),
        parcels(box(X - 60, Y + 20, X + 60, Y + 80)),
        source=SOURCE,
    )
    row = result.parcel_metrics.iloc[0]
    assert row.raster_footprint_coverage_fraction == pytest.approx(0.5, abs=1e-5)
    assert row.coverage_fraction <= 0.5
    assert not row.override_eligible


@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:3857"])
def test_degrees_and_web_mercator_are_not_physical_grid_metres(tmp_path, crs):
    with pytest.raises(ValueError, match="UTM"):
        analyze_terrain_raster(raster(tmp_path, crs=crs), parcels(), source=SOURCE)


def test_coarse_terrain_is_rejected_for_parcel_slope(tmp_path):
    with pytest.raises(ValueError, match="coarse"):
        analyze_terrain_raster(raster(tmp_path, resolution=100), parcels(), source=SOURCE)


def test_large_terrain_request_is_rejected_before_network(tmp_path):
    class NoNetwork:
        def get(self, *args, **kwargs):
            raise AssertionError("Network must not be used for a country-wide raster")

    with pytest.raises(ValueError, match="bounded"):
        fetch_spain_terrain(parcels(), (-9, 36, 3, 43), cache_dir=tmp_path, session=NoNetwork())


def test_failed_wcs_response_is_unknown_and_canary_crs_is_explicit(tmp_path):
    class FakeResponse:
        content = b"<html>not an elevation raster</html>"

        def raise_for_status(self):
            pass

    class Session:
        def get(self, url, **kwargs):
            self.params = kwargs["params"]
            return FakeResponse()

    session = Session()
    result = fetch_spain_terrain(
        {"type": "FeatureCollection", "features": []},
        (-16.51, 28.1, -16.50, 28.11),
        cache_dir=tmp_path,
        session=session,
    )
    assert ("coverageId", "Elevacion4083_5") in session.params
    assert len([item for item in session.params if item[0] == "subset"]) == 2
    assert result.sources[0]["status"] == "unavailable"
    assert result.overrides == {}
    assert result.parcel_metrics.empty


def test_repaired_parcel_requires_geometry_review_before_slope_override(tmp_path):
    collection = parcels()
    collection["features"][0]["properties"]["geometry_review_required"] = True
    result = analyze_terrain_raster(raster(tmp_path), collection, source=SOURCE)
    assert result.parcel_metrics.iloc[0].coverage_fraction == pytest.approx(1)
    assert not result.parcel_metrics.iloc[0].override_eligible
    assert result.overrides == {}
