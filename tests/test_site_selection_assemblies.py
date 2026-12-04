"""Synthetic parcel assemblies preserve geometry and require their own evidence."""

from copy import deepcopy

import pandas as pd
import pytest
from pyproj import Transformer
from shapely.geometry import Polygon, box, mapping, shape
from shapely.ops import transform

from datacenter_simulator.connectors.site_selection_bundle import assemble_parcels
from datacenter_simulator.models.site_selection import SitingDataset

X, Y = 355_000, 4_600_000
TO_WGS84 = Transformer.from_crs("EPSG:25830", "OGC:CRS84", always_xy=True)
TO_METRES = Transformer.from_crs("OGC:CRS84", "EPSG:25830", always_xy=True)


def parcel(identifier, rectangle, **overrides):
    properties = {
        "parcel_id": identifier,
        "cadastral_ref": f"synthetic-{identifier}",
        "zoning_status": "compatible",
        "zoning_status_source": "synthetic certificate",
        "zoning_status_as_of": "2026-12-01",
        "availability_status": "available",
        "price_eur_m2": 50,
        "price_eur_m2_as_of": "2026-12-01",
        "grid_connection_status": "confirmed",
        "independent_fiber_routes": 2,
        "maximum_height_m": 20,
        "water_available_m3_day": 200,
        "slope_deg": 1,
        "geometry_review_required": False,
        **overrides,
    }
    return {
        "type": "Feature",
        "geometry": mapping(transform(TO_WGS84.transform, rectangle)),
        "properties": properties,
    }


def dataset(second=None):
    second = second if second is not None else box(X + 200, Y, X + 400, Y + 300)
    return SitingDataset(
        grid=pd.DataFrame(),
        layers={
            "parcels": {
                "type": "FeatureCollection",
                "source_id": "synthetic-cadastre",
                "coverage_status": "complete_for_query",
                "features": [
                    parcel("a", box(X, Y, X + 200, Y + 300)),
                    parcel("b", second),
                ],
            },
            "protected_natura": {"type": "FeatureCollection", "features": []},
        },
        metadata={"synthetic": True, "notes": {"keep": ["original"]}},
    )


def test_shared_edge_union_has_correct_metric_area_and_original_members():
    data = dataset()
    assembled = assemble_parcels(data, {"ab": ["a", "b"]})
    features = assembled.layers["parcels"]["features"]
    assert len(features) == 3
    result = features[-1]
    polygon = shape(result["geometry"])
    assert polygon.geom_type == "Polygon"
    assert polygon.is_valid
    metric = transform(TO_METRES.transform, polygon)
    assert metric.area == pytest.approx(400 * 300, abs=0.01)
    assert result["properties"]["member_parcel_ids"] == ["a", "b"]
    assert result["properties"]["assembly"] is True
    assert result["properties"]["source_id"] == "synthetic-cadastre"
    assert assembled.metadata["parcel_assemblies"] == {"ab": ["a", "b"]}


def test_assembly_does_not_inherit_member_clearances_or_economic_terms():
    result = assemble_parcels(dataset(), {"ab": ["a", "b"]})
    properties = result.layers["parcels"]["features"][-1]["properties"]
    assert properties["zoning_status"] == "unknown"
    assert properties["availability_status"] == "unknown"
    for field in (
        "price_eur_m2",
        "price_eur_m2_as_of",
        "grid_connection_status",
        "independent_fiber_routes",
        "maximum_height_m",
        "water_available_m3_day",
        "slope_deg",
        "zoning_status_source",
        "zoning_status_as_of",
    ):
        assert field not in properties


def test_inputs_are_unchanged_and_outputs_do_not_share_mutable_layer_metadata():
    data = dataset()
    original_layers, original_metadata = deepcopy(data.layers), deepcopy(data.metadata)
    groups = {"ab": ["a", "b"]}
    result = assemble_parcels(data, groups)
    assert data.layers == original_layers
    assert data.metadata == original_metadata
    assert result.layers["parcels"]["features"][:2] == original_layers["parcels"]["features"]
    result.layers["parcels"]["features"][0]["properties"]["zoning_status"] = "changed"
    result.metadata["notes"]["keep"].append("changed")
    groups["ab"].append("changed")
    assert data.layers == original_layers
    assert data.metadata == original_metadata
    assert result.metadata["parcel_assemblies"]["ab"] == ["a", "b"]


@pytest.mark.parametrize(
    "second",
    [
        box(X + 201, Y, X + 401, Y + 300),
        box(X + 200, Y + 300, X + 400, Y + 600),
    ],
)
def test_disconnected_or_corner_touching_members_cannot_form_a_site(second):
    with pytest.raises(ValueError, match="contiguous"):
        assemble_parcels(dataset(second), {"ab": ["a", "b"]})


def test_overlapping_members_are_rejected_instead_of_double_counted():
    with pytest.raises(ValueError, match="overlap"):
        assemble_parcels(dataset(box(X + 150, Y, X + 350, Y + 300)), {"ab": ["a", "b"]})


@pytest.mark.parametrize(
    "members,pattern",
    [
        (["a", "a"], "unique"),
        (["a"], "at least two"),
        (["a", "missing"], "unknown"),
        ("a,b", "at least two"),
    ],
)
def test_invalid_member_lists_are_rejected(members, pattern):
    with pytest.raises(ValueError, match=pattern):
        assemble_parcels(dataset(), {"ab": members})


@pytest.mark.parametrize("identifier", ["", "a"])
def test_assembly_identifier_must_be_new_and_nonempty(identifier):
    with pytest.raises(ValueError, match="new and nonempty"):
        assemble_parcels(dataset(), {identifier: ["a", "b"]})


def test_duplicate_source_identifiers_are_ambiguous_and_rejected():
    data = dataset()
    data.layers["parcels"]["features"].append(deepcopy(data.layers["parcels"]["features"][0]))
    with pytest.raises(ValueError, match="unique|duplicate"):
        assemble_parcels(data, {"ab": ["a", "b"]})


def test_repaired_member_geometry_requires_review_on_entire_assembly():
    data = dataset()
    data.layers["parcels"]["features"][1]["properties"]["geometry_review_required"] = True
    result = assemble_parcels(data, {"ab": ["a", "b"]})
    features = result.layers["parcels"]["features"]
    assert features[-1]["properties"]["geometry_review_required"] is True
    assert features[0]["properties"]["geometry_review_required"] is False


def test_invalid_member_polygon_is_rejected_without_geometry_repair():
    invalid = Polygon(
        [
            (X + 200, Y),
            (X + 400, Y + 300),
            (X + 400, Y),
            (X + 200, Y + 300),
            (X + 200, Y),
        ]
    )
    with pytest.raises(ValueError, match="valid polygon"):
        assemble_parcels(dataset(invalid), {"ab": ["a", "b"]})
