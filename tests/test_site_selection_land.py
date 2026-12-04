"""Synthetic geometry tests: no redistribution of raw cadastral downloads."""

import json

import pytest
import requests
from pyproj import Transformer
from shapely.geometry import Polygon, box, mapping, shape

from datacenter_simulator.connectors.site_selection_land import (
    LandSourceError,
    fetch_cadastral_parcels,
    fetch_spain_land,
    fetch_wfs_geojson,
    normalize_geojson,
    parse_cadastral_gml,
)

BBOX = (-4.721, 41.519, -4.718, 41.522)
RING = [(-4.720, 41.520), (-4.719, 41.520), (-4.719, 41.521), (-4.720, 41.521), (-4.720, 41.520)]


def gml(
    *,
    reference="SYNTHETIC00001",
    crs="EPSG:4326",
    ring=RING,
    hole=None,
    matched=1,
    returned=1,
    area=10000,
):
    transformer = Transformer.from_crs("OGC:CRS84", crs, always_xy=True)

    def positions(points):
        xy = [transformer.transform(x, y) for x, y in points]
        if crs == "EPSG:4326":
            xy = [(y, x) for x, y in xy]
        return " ".join(str(value) for pair in xy for value in pair)

    interior = (
        f"<gml:interior><gml:LinearRing><gml:posList>{positions(hole)}</gml:posList>"
        "</gml:LinearRing></gml:interior>"
        if hole
        else ""
    )
    return f'''<FeatureCollection xmlns="http://www.opengis.net/wfs/2.0"
      xmlns:cp="http://inspire.ec.europa.eu/schemas/cp/4.0"
      xmlns:gml="http://www.opengis.net/gml/3.2"
      numberMatched="{matched}" numberReturned="{returned}">
      <member><cp:CadastralParcel>
       <cp:nationalCadastralReference>{reference}</cp:nationalCadastralReference>
       <cp:areaValue uom="m2">{area}</cp:areaValue><cp:label>01</cp:label>
       <cp:geometry><gml:MultiSurface srsName="{crs}"><gml:surfaceMember>
        <gml:Surface><gml:patches><gml:PolygonPatch><gml:exterior>
         <gml:LinearRing><gml:posList>{positions(ring)}</gml:posList></gml:LinearRing>
        </gml:exterior>{interior}</gml:PolygonPatch></gml:patches></gml:Surface>
       </gml:surfaceMember></gml:MultiSurface></cp:geometry>
      </cp:CadastralParcel></member></FeatureCollection>'''.encode()


def feature(feature_id="synthetic", geometry=None):
    return {
        "type": "Feature",
        "id": feature_id,
        "geometry": mapping(geometry if geometry is not None else Polygon(RING)),
        "properties": {"name": feature_id},
    }


def collection(features, matched=None, crs=None):
    result = {"type": "FeatureCollection", "features": features}
    if matched is not None:
        result["numberMatched"] = matched
    if crs:
        result["crs"] = {"type": "name", "properties": {"name": crs}}
    return json.dumps(result).encode()


class Response:
    def __init__(self, content, status=200, content_type=None):
        self.content = content
        self.status = status
        self.headers = {
            "Content-Type": content_type
            or ("application/xml" if content.startswith(b"<") else "application/json")
        }
        self.url = "https://official.example/response"

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"HTTP {self.status}")


class Session:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected network call")
        response = self.responses.pop(0)
        return response if isinstance(response, Response) else Response(response)


def fetch_wfs(session, **kwargs):
    return fetch_wfs_geojson(
        BBOX,
        endpoint="https://official.example/wfs",
        typename="test:hazard",
        layer_key="flood_500",
        source_id="synthetic_source",
        title="Synthetic flood extent",
        provider="Synthetic official provider",
        license_name="Synthetic fixture",
        attribution="Synthetic test data",
        session=session,
        **kwargs,
    )


@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:25830"])
def test_gml_crs_axis_holes_and_no_zoning_inference(crs):
    hole = [
        (-4.7198, 41.5202),
        (-4.7192, 41.5202),
        (-4.7192, 41.5208),
        (-4.7198, 41.5208),
        (-4.7198, 41.5202),
    ]
    parsed = parse_cadastral_gml(gml(crs=crs, hole=hole))
    parcel = parsed["features"][0]
    geometry = shape(parcel["geometry"])
    assert geometry.bounds == pytest.approx((-4.720, 41.520, -4.719, 41.521), abs=1e-8)
    assert len(geometry.geoms[0].interiors) == 1
    assert parcel["properties"]["declared_area_m2"] == 10000
    assert parcel["properties"]["zoning_status"] == "unknown"
    assert parcel["properties"]["availability_status"] == "unknown"
    assert parcel["properties"]["price_eur_m2"] is None
    assert parcel["properties"]["geometry_review_required"] is False
    assert len(parcel["properties"]["source_response_sha256"]) == 64


def test_canary_projected_crs_is_not_interpreted_as_peninsular_utm():
    ring = [(-16.5, 28.1), (-16.49, 28.1), (-16.49, 28.11), (-16.5, 28.11), (-16.5, 28.1)]
    parsed = parse_cadastral_gml(gml(crs="EPSG:32628", ring=ring))
    assert shape(parsed["features"][0]["geometry"]).bounds == pytest.approx(
        (-16.5, 28.1, -16.49, 28.11),
        abs=1e-8,
    )


def test_invalid_geometry_is_repaired_and_requires_review():
    bowtie = [RING[0], RING[2], RING[1], RING[3], RING[0]]
    parsed = parse_cadastral_gml(gml(ring=bowtie))
    assert parsed["features"][0]["properties"]["geometry_review_required"] is True
    assert shape(parsed["features"][0]["geometry"]).is_valid
    assert "SHA256" in parsed["warnings"][0]


def test_xml_service_errors_and_external_entities_are_not_empty_success():
    with pytest.raises(LandSourceError):
        parse_cadastral_gml(
            b"<ExceptionReport><Exception>too many rows</Exception></ExceptionReport>"
        )
    with pytest.raises(LandSourceError):
        parse_cadastral_gml(b'<!DOCTYPE x [<!ENTITY x SYSTEM "file:///etc/hostname">]><x>&x;</x>')


def test_parcel_bbox_is_tiled_below_official_limit_and_deduplicated():
    session = Session(*([gml()] * 10))
    result = fetch_cadastral_parcels((-4.725, 41.515, -4.710, 41.53), session=session)
    assert len(session.calls) > 1
    assert len(result.layers["parcels"]["features"]) == 1
    for _, request in session.calls:
        xmin, ymin, xmax, ymax = map(float, request["params"]["bbox"].split(","))
        assert (xmax - xmin) * (ymax - ymin) <= 810002
        assert request["params"]["SRSname"] == "EPSG::25830"
        assert "startIndex" not in request["params"]
    assert result.layers["parcels"]["coverage_status"] == "complete_for_query"


def test_parcel_reported_counts_must_match_actual_members():
    result = fetch_cadastral_parcels(BBOX, session=Session(gml(matched=2, returned=2)))
    assert result.layers["parcels"]["coverage_status"] == "partial"
    assert result.warnings


def test_national_unbounded_query_is_rejected_before_fetch():
    session = Session()
    with pytest.raises(ValueError, match="tiles"):
        fetch_cadastral_parcels((-9, 36, 3, 43), session=session)
    assert not session.calls


def test_cache_retains_original_retrieval_time_and_integrity(tmp_path):
    first = fetch_cadastral_parcels(BBOX, session=Session(gml()), cache_dir=tmp_path)
    offline = Session()
    second = fetch_cadastral_parcels(BBOX, session=offline, cache_dir=tmp_path)
    assert not offline.calls
    assert first.sources[0]["retrieved_at"] == second.sources[0]["retrieved_at"]
    assert first.sources[0]["sha256"] == second.sources[0]["sha256"]
    assert second.sources[0]["as_of"] is None


def test_wfs_pagination_reads_all_rows():
    session = Session(collection([feature("a"), feature("b")], 3), collection([feature("c")], 3))
    result = fetch_wfs(session, page_size=2)
    assert [call[1]["params"].get("startIndex", 0) for call in session.calls] == [0, 2]
    assert len(result.layers["flood_500"]["features"]) == 3
    assert result.layers["flood_500"]["coverage_status"] == "complete_for_query"


def test_wfs_bbox_envelope_match_need_not_intersect_polygon():
    # OGC BBOX can select the envelope of a river or a polygon with a large hole.
    outer = list(box(-4.73, 41.51, -4.70, 41.54).exterior.coords)
    hole = list(box(-4.725, 41.515, -4.715, 41.525).exterior.coords)
    polygon = Polygon(outer, [hole])
    assert not polygon.intersects(box(*BBOX))
    result = fetch_wfs(Session(collection([feature(geometry=polygon)], 1)))
    assert result.layers["flood_500"]["coverage_status"] == "complete_for_query"
    assert len(result.layers["flood_500"]["features"]) == 1


def test_repeated_last_wfs_page_cannot_be_complete():
    session = Session(collection([feature("a")], 2), collection([feature("a")], 2))
    result = fetch_wfs(session, page_size=1)
    assert result.layers["flood_500"]["coverage_status"] == "partial"
    assert any("duplicate" in warning for warning in result.warnings)


def test_wfs_unknown_total_requires_empty_followup():
    session = Session(collection([feature("a")]), collection([]))
    result = fetch_wfs(session, page_size=10)
    assert len(session.calls) == 2
    assert result.layers["flood_500"]["coverage_status"] == "complete_for_query"


def test_wfs_limit_is_partial_and_not_false_empty():
    session = Session(collection([feature("a")], 2))
    result = fetch_wfs(session, max_features=1)
    assert result.layers["flood_500"]["coverage_status"] == "partial"
    assert len(result.layers["flood_500"]["features"]) == 1


def test_html_redirect_and_network_error_become_unknown():
    for response in [
        Response(b"<html>homepage</html>", content_type="text/html"),
        Response(b"blocked", status=403),
    ]:
        result = fetch_wfs(Session(response))
        assert result.layers["flood_500"]["coverage_status"] == "unknown"
        assert not result.layers["flood_500"]["features"]
        assert result.sources[0]["status"] == "unavailable"


def test_projected_geojson_uses_xy_and_axis_swapped_data_is_not_silently_accepted():
    transform = Transformer.from_crs("OGC:CRS84", "EPSG:25830", always_xy=True)
    polygon = Polygon([transform.transform(x, y) for x, y in RING])
    data = json.loads(collection([feature(geometry=polygon)], crs="EPSG:25830"))
    features, warnings = normalize_geojson(data)
    assert not warnings
    assert shape(features[0]["geometry"]).bounds == pytest.approx(Polygon(RING).bounds, abs=1e-8)
    wrong_place = box(41.520, -4.720, 41.521, -4.719)
    result = fetch_wfs(Session(collection([feature(geometry=wrong_place)], 1)))
    assert result.layers["flood_500"]["coverage_status"] == "partial"
    assert not result.layers["flood_500"]["features"]


def test_no_flood_intersection_still_has_unknown_survey_coverage():
    session = Session(gml(), *([collection([], 0)] * 5))
    result = fetch_spain_land(BBOX, session=session)
    assert result.layers["flood_500"]["coverage_status"] == "complete_for_query"
    assert result.layers["flood_coverage"]["coverage_status"] == "unknown"
    assert any("not a pass" in warning for warning in result.warnings)
