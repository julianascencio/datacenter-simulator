"""Footprint, date, missing cloud and cache tests using synthetic STAC scenes."""

import copy
import json
import traceback

import pytest
from shapely.geometry import Polygon, box, mapping

from datacenter_simulator.connectors.site_selection_imagery import (
    DEFAULT_COLLECTION,
    normalise_stac_scenes,
    search_site_imagery,
)


def scene(identity="example"):
    return {
        "type": "Feature",
        "id": identity,
        "collection": DEFAULT_COLLECTION,
        "geometry": mapping(box(-5, 40, -3, 42)),
        "properties": {"datetime": "2025-06-05T12:00:00Z", "eo:cloud_cover": 4},
        "assets": {
            "thumbnail": {
                "href": "https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/example.jpg"
            },
            "visual": {"href": "https://localhost/unsafe.tif"},
        },
    }


def normalise(items):
    return normalise_stac_scenes(
        {"type": "FeatureCollection", "features": items},
        bbox=[-4.8, 41.55, -4.7, 41.65],
        start="2025-06-01",
        end="2025-06-30",
        collection_metadata={"license": "example-test-license"},
    )


def test_scene_metadata_keeps_unknown_resolution_and_drops_unsafe_urls():
    result = normalise([scene()])
    props = result["features"][0]["properties"]
    assert props["gsd_m"] is None
    assert props["visual_asset_url"] is None
    assert props["thumbnail_url"].startswith("https://e84-")
    assert props["license"] == "example-test-license"
    assert not result["metadata"]["complete"]


def test_polygon_hole_is_not_intersection_and_unknown_cloud_does_not_pass():
    hole = scene("hole")
    hole["geometry"] = mapping(
        Polygon(
            [(-5, 40), (-3, 40), (-3, 42), (-5, 42), (-5, 40)],
            [[(-4.9, 41.5), (-4.6, 41.5), (-4.6, 41.7), (-4.9, 41.7), (-4.9, 41.5)]],
        )
    )
    unknown = scene("unknown")
    del unknown["properties"]["eo:cloud_cover"]
    future = scene("future")
    future["properties"]["datetime"] = "2026-06-05T12:00:00Z"
    result = normalise([hole, unknown, future, scene("valid")])
    assert [f["properties"]["scene_id"] for f in result["features"]] == ["valid"]
    assert result["metadata"]["excluded"] == {
        "no_footprint_intersection": 1,
        "unknown_or_excessive_cloud_cover": 1,
        "outside_period": 1,
    }


class StacClient:
    def collection(self, collection_id):
        return {"license": "example-test-license"}

    def search(self, **kwargs):
        return {
            "type": "FeatureCollection",
            "features": [copy.deepcopy(scene())],
            "context": {"limit_reached": True},
        }


def test_scene_cache_is_bound_to_query_and_checksum(tmp_path):
    path = tmp_path / "scenes.json"
    args = ([-4.8, 41.55, -4.7, 41.65], "2025-06-01", "2025-06-30")
    result = search_site_imagery(*args, client=StacClient(), cache_path=path)
    assert not result["metadata"]["complete"]
    replay = search_site_imagery(*args, offline=True, cache_path=path)
    assert replay == result
    with pytest.raises(ValueError, match="query"):
        search_site_imagery(*args, offline=True, cache_path=path, max_items=1)
    payload = json.loads(path.read_text())
    payload["document"]["features"] = []
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="checksum"):
        search_site_imagery(*args, offline=True, cache_path=path)


def test_query_validation_precedes_network():
    with pytest.raises(ValueError, match="west"):
        search_site_imagery([1, 2, 0, 3], "2025-01-01", "2025-12-31")
    with pytest.raises(ValueError, match="Cloud"):
        search_site_imagery(
            [-4.8, 41.55, -4.7, 41.65], "2025-01-01", "2025-12-31", max_cloud_cover_pct=float("nan")
        )


@pytest.mark.parametrize("stage", ["collection", "search"])
@pytest.mark.parametrize(
    "error_type", ["ConnectTimeout", "ReadTimeout", "ConnectError", "HTTPStatusError"]
)
def test_native_stac_transport_errors_are_safe_layer_failures(stage, error_type):
    httpx = pytest.importorskip("httpx")
    request = httpx.Request("GET", "https://example.test/?token=example-secret-token")
    extra = (
        {"response": httpx.Response(503, request=request)}
        if error_type == "HTTPStatusError"
        else {}
    )
    error = getattr(httpx, error_type)("example-secret-token", request=request, **extra)

    class NativeStacClient:
        def collection(self, collection_id):
            if stage == "collection":
                raise error
            return {"license": "example-test-license"}

        def search(self, **kwargs):
            raise error

    with pytest.raises(RuntimeError, match="^Satellite imagery service request failed$") as raised:
        search_site_imagery(
            [-4.8, 41.55, -4.7, 41.65], "2025-06-01", "2025-06-30", client=NativeStacClient()
        )
    rendered = "".join(traceback.format_exception(raised.value))
    assert "example-secret-token" not in rendered
    assert raised.value.__suppress_context__
