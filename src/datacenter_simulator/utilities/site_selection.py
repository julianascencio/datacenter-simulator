"""Offline map/report composition; geometry simplification is display-only."""

import json
from importlib.resources import files
from typing import Any

from plotly.offline import get_plotlyjs
from shapely.geometry import box, mapping, shape

from datacenter_simulator.connectors.site_selection_bundle import clean_json
from datacenter_simulator.models.site_selection import SitingDataset, SitingStudy


def display_layers(data: SitingDataset) -> dict[str, Any]:
    """Clip environmental display geometry to the study window, retaining originals.

    Calculations always use unsimplified input geometry. A small display-only
    tolerance controls report size; it is not cadastral precision or a setback.
    """
    bounds = data.metadata.get("query_bbox")
    window = box(*bounds) if bounds else None
    result: dict[str, Any] = {}
    for name in (
        "parcels",
        "flood_10",
        "flood_100",
        "flood_500",
        "flood_zfp",
        "protected_natura",
        "industrial_areas",
    ):
        features = []
        for feature in data.layers.get(name, {}).get("features", []):
            try:
                geometry = shape(feature.get("geometry") or {})
            except (ValueError, KeyError, TypeError):
                continue
            if geometry.is_empty or not geometry.is_valid:
                continue
            if window is not None:
                geometry = geometry.intersection(window)
            if name != "parcels":
                geometry = geometry.simplify(0.00001, preserve_topology=True)
            if not geometry.is_empty:
                features.append(
                    {
                        "type": "Feature",
                        "geometry": mapping(geometry),
                        "properties": feature.get("properties", {}),
                    }
                )
        result[name] = {"type": "FeatureCollection", "features": features}
    return result


def render_siting_report(data: SitingDataset, study: SitingStudy, *, live: bool = False) -> str:
    """Render a self-contained, locally usable report with no remote script dependencies."""
    from datacenter_simulator.analysis.site_selection import study_payload

    payload = {
        "study": study_payload(study),
        "metadata": {
            **data.metadata,
            "layer_coverage": {
                name: layer.get("coverage_status", "unknown") for name, layer in data.layers.items()
            },
        },
        "layers": display_layers(data),
        "projects": clean_json(data.projects),
        "inventory_coverage": clean_json(data.coverage),
        "imagery": data.imagery,
        "weather": {
            name: clean_json(frame.iloc[:: max(1, len(frame) // 1100)])
            for name, frame in data.weather.items()
        },
        "live": live,
    }
    # Escaping '<' also prevents an upstream name closing the application/json script element.
    encoded = json.dumps(clean_json(payload), ensure_ascii=False, allow_nan=False).replace(
        "<", "\\u003c"
    )
    template = (
        files("datacenter_simulator")
        .joinpath("utilities/site_selection.html")
        .read_text(encoding="utf-8")
    )
    return template.replace("__PLOTLY_JS__", get_plotlyjs()).replace("__SITING_PAYLOAD__", encoded)
