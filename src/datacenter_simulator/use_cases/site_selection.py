"""Spain country profile and an unmistakably synthetic, reproducible siting lab."""

from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from pyproj import Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform

from datacenter_simulator.models.site_selection import SitingDataset, SitingRequirements

SPAIN_PILOTS: dict[str, tuple[float, float, float, float]] = {
    "boecillo": (-4.732, 41.513, -4.704, 41.533),
    "zaragoza": (-0.996, 41.601, -0.970, 41.621),
    "madrid": (-3.765, 40.270, -3.739, 40.290),
    "tenerife": (-16.397, 28.352, -16.371, 28.372),
}

# Search windows, not recommendations, approved industrial plots or current offers.
SPAIN_CONTEXT = {
    "country_code": "ES",
    "crs": "OGC:CRS84",
    "pilot": "Boecillo / Valladolid",
    "pilot_basis": "User-supplied lead; neither a verified 13 ha plot nor a recommendation",
    "grid_scope": "Published demand-access nodes; transmission and distribution kept distinct",
    "land_scope": "Bounded cadastral queries; national parcel enumeration is not implied",
    "cadastre_exclusions": ["Basque Country", "Navarra"],
    "planning_reference": "https://www.boecillo.es/parque-tecnologico/como-instalarse/",
    "planning_note": (
        "The municipality describes a standard 9 m height with 14 m only if justified; "
        "a parcel-specific planning instrument is still required."
    ),
    "source_notice": "https://www.ree.es/es/clientes/consumidor/acceso-conexion/conoce-la-capacidad-de-acceso",
    "as_of": "2026-12-04",
}


def current_requirements(**changes: Any) -> SitingRequirements:
    """Use an explicit date where reproducibility matters; otherwise today's date."""
    return SitingRequirements(**{"as_of": date.today().isoformat(), **changes})


def synthetic_spain_dataset() -> SitingDataset:
    """Six invented parcels exercise unknown evidence, rejection and a passing screen.

    No geometry represents a real cadastral parcel, owner, utility offer or
    satellite scene. The annual temperature curve and every financial value are
    synthetic. A synthetic pass validates software behavior, not a Spanish site.
    """
    forward = Transformer.from_crs(4326, 32630, always_xy=True)
    inverse = Transformer.from_crs(32630, 4326, always_xy=True)
    x, y = forward.transform(-4.72, 41.52)
    bounds = (-4.75, 41.50, -4.68, 41.55)

    def collection(features: list[dict[str, Any]], source: str = "synthetic") -> dict[str, Any]:
        return {
            "type": "FeatureCollection",
            "features": features,
            "coverage_status": "complete_for_query",
            "query_bbox": list(bounds),
            "source_id": source,
        }

    def feature(geometry: Any, properties: dict[str, Any]) -> dict[str, Any]:
        return {"type": "Feature", "geometry": mapping(geometry), "properties": properties}

    def rectangle(dx: float, dy: float, width: float, height: float) -> Any:
        return transform(inverse.transform, box(x + dx, y + dy, x + dx + width, y + dy + height))

    reviewed = {
        "zoning_status": "compatible",
        "availability_status": "available",
        "grid_connection_status": "confirmed",
        "other_protected_land_status": "clear",
        "maximum_height_m": 16,
        "independent_fiber_routes": 2,
        "fiber_distance_km": 0.2,
        "water_available_m3_day": 150,
        "slope_deg": 1.5,
        "price_eur_m2": 45,
    }
    evidence = dict(reviewed)
    for key in reviewed:
        evidence[f"{key}_source"] = "synthetic-reviewed-evidence"
        evidence[f"{key}_as_of"] = "2026-11-15"
    parcel_specs = [
        ("DEMO-A", "A · reviewed synthetic parcel", 0, 0, 400, 350, evidence),
        ("DEMO-B", "B · missing planning and tenure", 600, 0, 400, 400, {}),
        ("DEMO-C", "C · mapped flood overlap", 1200, 0, 400, 350, evidence),
        ("DEMO-D", "D · insufficient plot area", 0, 700, 180, 180, evidence),
        ("DEMO-E", "E · protected land overlap", 600, 700, 400, 350, evidence),
        (
            "DEMO-F",
            "F · stale asking price",
            1200,
            700,
            450,
            350,
            {**evidence, "price_eur_m2_as_of": "2023-01-01"},
        ),
    ]
    parcels = [
        feature(rectangle(dx, dy, width, height), {"parcel_id": identifier, "name": name, **values})
        for identifier, name, dx, dy, width, height, values in parcel_specs
    ]
    layers = {
        "parcels": collection(parcels),
        "flood_10": collection([]),
        "flood_100": collection([]),
        "flood_500": collection([feature(rectangle(1400, -100, 400, 550), {})]),
        "flood_zfp": collection([]),
        "flood_coverage": collection([feature(box(*bounds), {})]),
        "protected_natura": collection([feature(rectangle(750, 650, 400, 550), {})]),
    }
    grid = pd.DataFrame(
        [
            {
                "node_id": "DEMO-220",
                "name": "Synthetic 220 kV demand node",
                "operator": "Synthetic",
                "voltage_kv": 220,
                "demand_capacity_mw": 180,
                "queued_demand_mw": np.nan,
                "capacity_basis": "demand",
                "as_of": "2026-11-15",
                "latitude": 41.520,
                "longitude": -4.727,
                "coordinate_source": "synthetic",
                "source_id": "synthetic",
                "validity_status": "synthetic",
            },
            {
                "node_id": "DEMO-OLD",
                "name": "Withdrawn historical node",
                "operator": "Synthetic",
                "voltage_kv": 400,
                "demand_capacity_mw": 500,
                "queued_demand_mw": 0,
                "capacity_basis": "demand",
                "as_of": "2026-11-03",
                "latitude": 41.526,
                "longitude": -4.71,
                "coordinate_source": "synthetic",
                "source_id": "synthetic",
                "validity_status": "withdrawn_historical",
            },
            {
                "node_id": "DEMO-UNLOCATED",
                "name": "Node without mapped coordinates",
                "operator": "Synthetic",
                "voltage_kv": 220,
                "demand_capacity_mw": 30,
                "capacity_basis": "demand",
                "as_of": "2026-11-15",
                "source_id": "synthetic",
                "validity_status": "synthetic",
            },
        ]
    )
    projects = pd.DataFrame(
        [
            {
                "project_id": "DEMO-PV",
                "name": "Synthetic operating solar",
                "category": "pv",
                "latitude": 41.54,
                "longitude": -4.73,
                "status": "operating",
                "capacity_mw": 50,
                "capacity_basis": "dc",
                "record_scope": "project",
                "aggregation_role": "standalone",
                "location_accuracy": "synthetic",
                "source_ids": ["synthetic"],
            },
            {
                "project_id": "DEMO-DC",
                "name": "Synthetic planned campus",
                "category": "data_centers",
                "latitude": 41.51,
                "longitude": -4.68,
                "status": "planned",
                "capacity_mw": 100,
                "capacity_basis": "it",
                "record_scope": "campus",
                "aggregation_role": "parent",
                "location_accuracy": "synthetic",
                "source_ids": ["synthetic"],
            },
            {
                "project_id": "DEMO-DC-PHASE",
                "name": "Synthetic campus phase 1",
                "category": "data_centers",
                "latitude": 41.51,
                "longitude": -4.68,
                "status": "planned",
                "capacity_mw": 25,
                "capacity_basis": "it",
                "record_scope": "phase",
                "aggregation_role": "child",
                "location_accuracy": "synthetic",
                "source_ids": ["synthetic"],
            },
        ]
    )
    times = pd.date_range("2025-01-01", "2025-12-31T23:00:00", freq="h", tz="UTC")
    hour = np.arange(len(times))
    temperature = 14 + 13 * np.sin(2 * np.pi * (hour / 24 - 110) / 365)
    temperature += 6 * np.sin(2 * np.pi * (hour % 24 - 8) / 24)
    weather = {"demo-boecillo": pd.DataFrame({"timestamp": times, "temp_air_c": temperature})}
    locations = [
        {
            "site_id": "demo-boecillo",
            "latitude": 41.52,
            "longitude": -4.72,
            "source_id": "synthetic",
            "period_start": times[0].isoformat(),
            "period_end": times[-1].isoformat(),
            "model": "Synthetic annual sine curve",
        }
    ]
    return SitingDataset(
        grid=grid,
        layers=layers,
        projects=projects,
        weather=weather,
        weather_locations=locations,
        sources=[
            {
                "source_id": "synthetic",
                "title": "Invented software demonstration data",
                "provider": "Data Center Simulator",
                "status": "synthetic",
                "as_of": "2026-11-15",
                "license": "Repository license",
                "coverage": "Six invented parcels; not real land or utility offers",
            }
        ],
        warnings=[
            "SYNTHETIC DEMONSTRATION. Every parcel, capacity, price and weather value is invented."
        ],
        metadata={**SPAIN_CONTEXT, "synthetic": True, "query_bbox": list(bounds)},
    )


def operating_spain_datacenter_context() -> dict[str, Any]:
    """Five dated, operator-sourced public records; not a current national census.

    This independent factual supplement is separate from the user's private EDI
    inventory. Source dates, positional uncertainty and possible cross-source
    identity overlap remain explicit. No advertised MW is assumed available.
    """
    import json
    from importlib.resources import files

    return json.loads(
        files("datacenter_simulator")
        .joinpath("data/spain_operating_datacenters.json")
        .read_text(encoding="utf-8")
    )
