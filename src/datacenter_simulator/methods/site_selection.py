"""Spatial screening with explicit missing-evidence gates and bounded ranking.

This module evaluates stated screening policies, not legal permissions or
connection entitlements. In particular, blank flood maps and public capacity
figures cannot clear unassessed hazards or reserve an electricity connection.
"""

from datetime import date
from math import isfinite
from typing import Any, cast

import numpy as np
import pandas as pd
import shapely
from pyproj import CRS, Geod, Transformer
from shapely.errors import GEOSException
from shapely.geometry import Point, box, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform, unary_union

from datacenter_simulator.methods.cooling import cooling_alternatives
from datacenter_simulator.models.site_selection import (
    SitingDataset,
    SitingRequirements,
    SitingStudy,
)

GEOD = Geod(ellps="WGS84")


def optional_number(value: Any) -> float | None:
    """Keep a missing, infinite or nonnumeric measurement missing; preserve zero."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def evidence_age_days(value: Any, as_of: str) -> int | None:
    """Calendar age; missing/unparseable/future observation dates are unknown."""
    try:
        day = date.fromisoformat(str(value)[:10])
        age = (date.fromisoformat(as_of) - day).days
    except (ValueError, TypeError):
        return None
    return age if age >= 0 else None


def _crs_transformer(longitude: float, latitude: float) -> Transformer:
    zone = min(60, max(1, int((longitude + 180) // 6) + 1))
    crs = CRS.from_epsg((32600 if latitude >= 0 else 32700) + zone)
    return Transformer.from_crs("EPSG:4326", crs, always_xy=True)


def _valid_geometry(feature: dict[str, Any]) -> BaseGeometry | None:
    try:
        geometry = shape(feature.get("geometry") or {})
    except (ValueError, TypeError, KeyError, AttributeError, GEOSException):
        return None
    if geometry.is_empty or not geometry.is_valid:
        return None
    west, south, east, north = geometry.bounds
    if not all(isfinite(x) for x in geometry.bounds):
        return None
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        return None
    return geometry


def _layer_union(layer: dict[str, Any]) -> BaseGeometry:
    geometries = [_valid_geometry(feature) for feature in layer.get("features", [])]
    return unary_union([geometry for geometry in geometries if geometry is not None])


def _query_covers(layer: dict[str, Any], parcel: BaseGeometry) -> bool:
    if layer.get("coverage_status") != "complete_for_query":
        return False
    bounds = layer.get("query_bbox", layer.get("bbox"))
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return False
    if layer.get("_screen_geometry_complete") is False:
        return False
    if "_screen_geometry_complete" not in layer and any(
        _valid_geometry(feature) is None
        or feature.get("properties", {}).get("geometry_review_required")
        for feature in layer.get("features", [])
    ):
        return False
    return bool(box(*bounds).covers(parcel))


def _review_value(
    properties: dict[str, Any],
    name: str,
    requirements: SitingRequirements,
    *,
    max_age: int | None = None,
) -> tuple[Any, str, str]:
    value = properties.get(name)
    source = str(properties.get(f"{name}_source") or "")
    age = evidence_age_days(properties.get(f"{name}_as_of"), requirements.as_of)
    if value is None or value == "unknown":
        return None, source, "No verified value"
    if not source or age is None:
        return None, source, "Value lacks a source and valid observation date"
    maximum = requirements.max_evidence_age_days if max_age is None else max_age
    if age > maximum:
        return None, source, f"Evidence is {age} days old; limit is {maximum}"
    return value, source, f"Source age {age} days"


def screen_grid_nodes(grid: pd.DataFrame, requirements: SitingRequirements) -> pd.DataFrame:
    """Retain national nodes, missing coordinates and demand/generation boundaries."""
    required = {"node_id", "name", "demand_capacity_mw", "capacity_basis", "as_of"}
    if grid.empty:
        grid = pd.DataFrame(columns=sorted(required))
    if not required.issubset(grid):
        raise ValueError(f"grid is missing columns: {sorted(required - set(grid))}")
    if grid.node_id.isna().any() or grid.node_id.duplicated().any():
        raise ValueError("grid node_id must be present and unique")
    result = grid.copy()
    category_column = f"demand_capacity_{requirements.grid_demand_category}_mw"
    if category_column in result:
        applicable = result.get("grid_level", pd.Series("transmission", index=result.index))
        mask = applicable.eq("transmission")
        result.loc[mask, "demand_capacity_mw"] = result.loc[mask, category_column]
        result.loc[mask, "capacity_category"] = requirements.grid_demand_category
    if "capacity_category" in result:
        network = result.get("grid_level", pd.Series("transmission", index=result.index))
        mismatched = (
            network.eq("transmission")
            & result.capacity_category.notna()
            & (result.capacity_category != requirements.grid_demand_category)
        )
        result.loc[mismatched, "demand_capacity_mw"] = np.nan
    for column in ("latitude", "longitude", "voltage_kv", "queued_demand_mw"):
        if column not in result:
            result[column] = np.nan
        result[column] = pd.to_numeric(result[column], errors="coerce")
    result["demand_capacity_mw"] = pd.to_numeric(result.demand_capacity_mw, errors="coerce")
    result["required_import_mw"] = requirements.required_import_mw
    result["capacity_margin_mw"] = result.demand_capacity_mw - requirements.required_import_mw
    result["age_days"] = [evidence_age_days(value, requirements.as_of) for value in result.as_of]
    result["coordinate_available"] = result.latitude.between(27, 44.5) & result.longitude.between(
        -19, 5
    )
    statuses, explanations = [], []
    for row in result.to_dict("records"):
        capacity = optional_number(row["demand_capacity_mw"])
        age = optional_number(row["age_days"])
        validity = row.get("validity_status", "unknown")
        if validity not in {"current", "published_informative", "synthetic"}:
            statuses.append("unknown")
            explanations.append(
                "Capacity publication is withdrawn, historical or its validity is unverified"
            )
        elif row["capacity_basis"] != "demand":
            statuses.append("unknown")
            explanations.append(
                "Not verified demand-access capacity; generation is not interchangeable"
            )
        elif optional_number(row.get("reserved_for_allocation")) == 1:
            statuses.append("unknown")
            explanations.append(
                "Node is reserved for allocation; unrestricted access is unverified"
            )
        elif capacity is None:
            statuses.append("unknown")
            explanations.append("Demand-access capacity not published or not numeric")
        elif age is None or age > requirements.max_grid_age_days:
            statuses.append("unknown")
            explanations.append("Missing, future or stale capacity observation date")
        elif capacity < requirements.required_import_mw:
            statuses.append("fail")
            explanations.append(
                "Published demand capacity is below the stated facility requirement"
            )
        else:
            statuses.append("pass")
            explanations.append(
                "Published demand capacity meets screening threshold; no right reserved"
            )
    result["capacity_status"] = statuses
    result["capacity_explanation"] = explanations
    return result


def summarize_weather(
    weather: dict[str, pd.DataFrame],
    locations: list[dict[str, Any]],
    requirements: SitingRequirements,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Observed-period climate and existing cooling models, with no annualization.

    Each valid row is one UTC hour. Gaps remain missing; duplicate or naive times
    are rejected. Ratios cover IT plus modeled cooling only, not facility PUE.
    A temperature percentile does not establish a future design extreme.
    """
    rows: list[dict[str, Any]] = []
    cooling_rows: list[dict[str, Any]] = []
    location_lookup = {str(row["site_id"]): row for row in locations}
    for site_id, raw in weather.items():
        frame = raw.copy()
        if "timestamp" in frame:
            times = pd.DatetimeIndex(pd.to_datetime(frame.timestamp, errors="raise"))
        elif isinstance(frame.index, pd.DatetimeIndex):
            times = frame.index
        else:
            raise ValueError("weather requires timestamp or a timezone-aware DatetimeIndex")
        if (
            times.tz is None
            or times.hasnans
            or times.has_duplicates
            or not times.is_monotonic_increasing
        ):
            raise ValueError("weather times must be increasing, unique and timezone-aware")
        if len(times) == 0:
            continue
        times = times.tz_convert("UTC")
        if any(
            stamp.minute or stamp.second or stamp.microsecond or stamp.nanosecond for stamp in times
        ):
            raise ValueError("weather observations must be on UTC hour boundaries")
        if "temp_air_c" not in frame:
            raise ValueError("weather requires temp_air_c")
        temperature = pd.to_numeric(frame["temp_air_c"], errors="coerce")
        values = temperature.to_numpy(dtype=float)
        valid = np.isfinite(values) & (values >= -100) & (values <= 70)
        location = location_lookup.get(site_id, {})
        start = pd.Timestamp(location.get("period_start", times[0]))
        end = pd.Timestamp(location.get("period_end", times[-1]))
        start = start.tz_localize("UTC") if start.tzinfo is None else start.tz_convert("UTC")
        end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
        if any(
            stamp.minute or stamp.second or stamp.microsecond or stamp.nanosecond
            for stamp in (start, end)
        ):
            raise ValueError("weather period bounds must be on UTC hour boundaries")
        if start > end or times[0] < start or times[-1] > end:
            raise ValueError("weather observations fall outside their declared period")
        expected = int((end - start).total_seconds() / 3600) + 1
        count = int(valid.sum())
        complete = count == expected and len(times) == expected
        record: dict[str, Any] = {
            "site_id": site_id,
            **location,
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "expected_hours": expected,
            "valid_temperature_hours": count,
            "coverage_fraction": count / expected,
            "complete_period": complete,
            "climate_score_eligible": complete and count >= 8760,
            "temperature_mean_c": float(np.mean(values[valid])) if count else np.nan,
            "temperature_max_c": float(np.max(values[valid])) if count else np.nan,
            "temperature_p99_c": float(np.quantile(values[valid], 0.99)) if count else np.nan,
            "hot_hours": int((values[valid] > requirements.climate_hot_threshold_c).sum()),
            "hot_hour_fraction": float(
                np.mean(values[valid] > requirements.climate_hot_threshold_c)
            )
            if count
            else np.nan,
        }
        rows.append(record)
        if not count:
            continue
        it_kw = requirements.it_load_mw * 1000
        for technology, plant in cooling_alternatives(it_kw * 1.1).items():
            results = [plant.evaluate(it_kw, float(value)) for value in values[valid]]
            energy = sum(result.electric_kw for result in results)
            cooling_rows.append(
                {
                    "site_id": site_id,
                    "technology": technology,
                    "evaluated_hours": count,
                    "complete_period": complete,
                    "it_energy_mwh": it_kw * count / 1000,
                    "cooling_energy_mwh": energy / 1000,
                    "it_plus_cooling_ratio": 1 + energy / (it_kw * count),
                    "peak_cooling_mw": max(result.electric_kw for result in results) / 1000,
                    "economizer_hours": sum(result.economizer_active for result in results),
                    "basis": "Illustrative existing cooling model; IT plus cooling boundary",
                }
            )
    if len({(row["period_start"], row["period_end"]) for row in rows}) > 1:
        for row in rows:
            row["climate_score_eligible"] = False
            row["comparison_note"] = "Weather periods differ; climate ranking withheld"
    return pd.DataFrame(rows), pd.DataFrame(cooling_rows)


def _closest_climate(
    climate: pd.DataFrame,
    longitude: float,
    latitude: float,
    radius_km: float,
) -> dict[str, Any]:
    if climate.empty or not {"latitude", "longitude"}.issubset(climate):
        return {}
    located = climate.dropna(subset=["latitude", "longitude"]).copy()
    if located.empty:
        return {}
    _, _, distance = GEOD.inv(
        np.full(len(located), longitude),
        np.full(len(located), latitude),
        located.longitude.to_numpy(float),
        located.latitude.to_numpy(float),
    )
    located["distance_km"] = np.asarray(distance) / 1000
    nearest = cast(dict[str, Any], located.sort_values("distance_km").iloc[0].to_dict())
    return nearest if nearest["distance_km"] <= radius_km else {}


def _project_neighbors(
    projects: pd.DataFrame,
    parcel_id: str,
    longitude: float,
    latitude: float,
    requirements: SitingRequirements,
) -> list[dict[str, Any]]:
    if projects.empty or not {"latitude", "longitude"}.issubset(projects):
        return []
    frame = projects.copy()
    frame["latitude"] = pd.to_numeric(frame.latitude, errors="coerce")
    frame["longitude"] = pd.to_numeric(frame.longitude, errors="coerce")
    frame = frame[frame.latitude.between(-90, 90) & frame.longitude.between(-180, 180)]
    if frame.empty:
        return []
    _, _, distance = GEOD.inv(
        np.full(len(frame), longitude),
        np.full(len(frame), latitude),
        frame.longitude.to_numpy(float),
        frame.latitude.to_numpy(float),
    )
    frame["distance_km"] = np.asarray(distance) / 1000
    categories = frame.get("category", pd.Series("unknown", index=frame.index))
    radii = np.where(
        categories.isin(["data_centers", "data_center", "datacenter"]),
        requirements.datacenter_radius_km,
        requirements.generation_radius_km,
    )
    frame = frame[frame.distance_km <= radii]
    records = []
    for row in frame.to_dict("records"):
        category = str(row.get("category", "unknown"))
        radius = (
            requirements.datacenter_radius_km
            if category
            in {
                "data_centers",
                "data_center",
                "datacenter",
            }
            else requirements.generation_radius_km
        )
        if row["distance_km"] <= radius:
            row["parcel_id"] = parcel_id
            row["distance_basis"] = (
                "Published point to parcel representative point; not a cable route"
            )
            row["capacity_not_assumed_deliverable"] = True
            records.append(row)
    return cast(list[dict[str, Any]], records)


def _select_grid_node(
    grid: pd.DataFrame,
    parcel: BaseGeometry,
    transformer: Transformer,
    requirements: SitingRequirements,
    indexes: dict[str, dict[str, tuple[pd.DataFrame, Any]]],
) -> dict[str, Any]:
    """Use exact polygon-to-point nearest distances with reusable projected indexes.

    Indexes change only the search cost, not the boundary-distance definition or
    the policy: adequate nearby nodes, unknown nearby nodes, adequate remote
    nodes, unknown remote nodes, then the closest located node. Equal-distance
    choices use node ID for stable replay.
    """
    crs_key = str(transformer.target_crs)
    if crs_key not in indexes:
        located = grid[grid.coordinate_available].copy()
        groups: dict[str, tuple[pd.DataFrame, Any]] = {}
        for status in ("pass", "unknown", "all"):
            frame = located if status == "all" else located[located.capacity_status == status]
            frame = frame.reset_index(drop=True)
            if frame.empty:
                continue
            x, y = transformer.transform(
                frame.longitude.to_numpy(float), frame.latitude.to_numpy(float)
            )
            groups[status] = (frame, shapely.STRtree(shapely.points(x, y)))
        indexes[crs_key] = groups
    nearest: dict[str, dict[str, Any]] = {}
    for status, (frame, tree) in indexes[crs_key].items():
        indices, distances = tree.query_nearest(parcel, all_matches=True, return_distance=True)
        candidates = frame.iloc[indices].copy()
        candidates["distance_km"] = distances / 1000
        nearest[status] = cast(
            dict[str, Any], candidates.sort_values(["distance_km", "node_id"]).iloc[0].to_dict()
        )
    for status in ("pass", "unknown"):
        row = nearest.get(status)
        if row and row["distance_km"] <= requirements.max_grid_distance_km:
            return row
    for status in ("pass", "unknown", "all"):
        if status in nearest:
            return nearest[status]
    return {}


def evaluate_siting(
    data: SitingDataset,
    requirements: SitingRequirements | None = None,
) -> SitingStudy:
    """Screen every parcel, preserving rejections and each unresolved requirement.

    Rank lower/upper bounds treat unknown score components as [0,1], so missing
    price or climate cannot silently receive a favorable imputed value. Weights
    are transparent user policy. Nearby generation and data centers are context,
    not evidence of deliverable energy, reserved capacity or service redundancy.
    """
    p = requirements or SitingRequirements()
    grid = screen_grid_nodes(data.grid, p)
    climate, cooling = summarize_weather(data.weather, data.weather_locations, p)
    # Decode and validate large environmental polygons once, not once per parcel.
    layers: dict[str, dict[str, Any]] = {}
    layer_unions: dict[str, BaseGeometry] = {}
    for name, layer in data.layers.items():
        if name == "parcels":
            layers[name] = layer
            continue
        geometries = [_valid_geometry(feature) for feature in layer.get("features", [])]
        layers[name] = {
            **layer,
            "_screen_geometry_complete": all(geometry is not None for geometry in geometries)
            and not any(
                feature.get("properties", {}).get("geometry_review_required")
                for feature in layer.get("features", [])
            ),
        }
        layer_unions[name] = unary_union(
            [geometry for geometry in geometries if geometry is not None]
        )
    parcels = layers.get("parcels", {}).get("features", [])
    parcel_geometries = [_valid_geometry(feature) for feature in parcels]
    valid_parcels = [geometry for geometry in parcel_geometries if geometry is not None]
    if valid_parcels:
        extent = box(
            min(g.bounds[0] for g in valid_parcels),
            min(g.bounds[1] for g in valid_parcels),
            max(g.bounds[2] for g in valid_parcels),
            max(g.bounds[3] for g in valid_parcels),
        )
        # An exact clip to the bounding box of every input parcel leaves each
        # parcel intersection unchanged; original source/query coverage is retained.
        layer_unions = {
            name: geometry.intersection(extent) for name, geometry in layer_unions.items()
        }
    flood = unary_union(
        [
            layer_unions[name]
            for name in ("flood_10", "flood_100", "flood_500", "flood_zfp")
            if name in layer_unions
        ]
    )
    protected = layer_unions.get("protected_natura", Point())
    candidates: list[dict[str, Any]] = []
    gates: list[dict[str, Any]] = []
    neighbors: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    features: list[dict[str, Any]] = []
    terrain_lookup = {
        str(row["parcel_id"]): row for row in data.metadata.get("terrain_metrics", [])
    }
    grid_indexes: dict[str, dict[str, tuple[pd.DataFrame, Any]]] = {}
    seen: set[str] = set()
    for feature in parcels:
        properties = dict(feature.get("properties") or {})
        parcel_id = str(properties.get("parcel_id") or properties.get("cadastral_ref") or "")
        if not parcel_id or parcel_id in seen:
            raise ValueError("parcels must have unique parcel_id or cadastral_ref")
        seen.add(parcel_id)
        parcel_gates: list[dict[str, Any]] = []

        def gate(
            name: str,
            status: str,
            value: Any,
            threshold: Any,
            reason: str,
            source: str = "",
            *,
            required: bool = True,
            _rows: list[dict[str, Any]] = parcel_gates,
            _id: str = parcel_id,
        ) -> None:
            _rows.append(
                {
                    "parcel_id": _id,
                    "criterion": name,
                    "status": status,
                    "value": value,
                    "threshold": threshold,
                    "reason": reason,
                    "source_id": source,
                    "required": required,
                }
            )

        geometry = _valid_geometry(feature)
        source = str(properties.get("source_id") or layers.get("parcels", {}).get("source_id", ""))
        if geometry is None or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
            gate(
                "parcel_geometry",
                "fail",
                None,
                "Valid polygon",
                "Invalid/missing parcel geometry",
                source,
            )
            gates.extend(parcel_gates)
            candidates.append(
                {
                    "parcel_id": parcel_id,
                    "name": properties.get("name", parcel_id),
                    "status": "rejected",
                    "failed_gates": 1,
                    "unknown_gates": 0,
                    "score_lower": 0.0,
                    "score_upper": 100.0,
                    "evidence_fraction": 0.0,
                }
            )
            continue
        point = geometry.representative_point()
        longitude, latitude = point.x, point.y
        if not (-19 <= longitude <= 5 and 27 <= latitude <= 44.5):
            raise ValueError("parcel is outside the supported Spain geographic envelope")
        transformer = _crs_transformer(longitude, latitude)
        projected = transform(transformer.transform, geometry)
        area = projected.area
        repaired = bool(properties.get("geometry_review_required", False))
        gate(
            "parcel_geometry",
            "unknown" if repaired else "pass",
            area,
            "Valid polygon",
            "Repaired source geometry requires review"
            if repaired
            else "CRS84 polygon projected to local UTM",
            source,
        )
        gate(
            "plot_area",
            "pass" if area >= p.minimum_plot_area_m2 else "fail",
            area,
            p.minimum_plot_area_m2,
            "Total parcel geometry area in square metres",
            source,
        )

        flood_intersection = geometry.intersection(flood)
        protected_intersection = geometry.intersection(protected)
        flood_area = transform(transformer.transform, flood_intersection).area
        protected_area = transform(transformer.transform, protected_intersection).area
        flood_fraction = min(1.0, flood_area / area)
        protected_fraction = min(1.0, protected_area / area)
        exclusions = unary_union([flood_intersection, protected_intersection])
        inset = projected.buffer(-p.setback_m)
        buildable = inset.difference(transform(transformer.transform, exclusions))
        gate(
            "mapped_buildable_area",
            "pass" if buildable.area >= p.minimum_buildable_area_m2 else "fail",
            buildable.area,
            p.minimum_buildable_area_m2,
            "After setback and mapped exclusions; unmapped hazards remain unresolved",
            source,
        )
        survey = layer_unions.get("flood_coverage", Point())
        flood_layer_present = all(
            name in layers for name in ("flood_10", "flood_100", "flood_500", "flood_zfp")
        )
        flood_complete = (
            flood_layer_present
            and survey.covers(geometry)
            and _query_covers(layers.get("flood_coverage", {}), geometry)
            and all(
                _query_covers(layers[name], geometry)
                for name in ("flood_10", "flood_100", "flood_500", "flood_zfp")
                if name in layers
            )
        )
        gate(
            "flood",
            "fail" if flood_area > 0 else "pass" if flood_complete else "unknown",
            flood_fraction,
            0,
            "Any mapped flood/ZFP overlap fails the conservative screen"
            if flood_area > 0
            else "No intersection inside verified survey coverage"
            if flood_complete
            else "No mapped intersection does not establish flood-free land",
            str(layers.get("flood_500", {}).get("source_id", "")),
        )
        natura = layers.get("protected_natura", {})
        gate(
            "natura_2000",
            "fail"
            if protected_area > 0
            else "pass"
            if _query_covers(natura, geometry)
            else "unknown",
            protected_fraction,
            0,
            "Natura overlap fails this screening policy; other protected designations need review"
            if protected_area > 0
            else "Natura nonintersection needs complete query coverage",
            str(natura.get("source_id", "")),
        )

        selected = _select_grid_node(grid, projected, transformer, p, grid_indexes)
        distance = optional_number(selected.get("distance_km"))
        capacity_status = str(selected.get("capacity_status", "unknown"))
        unlocated_possible = grid[~grid.coordinate_available & (grid.capacity_status != "fail")]
        if capacity_status == "fail" and not unlocated_possible.empty:
            capacity_status = "unknown"
            selected["capacity_explanation"] = (
                "Located nodes fail capacity; unlocated potential nodes remain unresolved"
            )
        gate(
            "published_grid_capacity",
            capacity_status,
            selected.get("demand_capacity_mw"),
            p.required_import_mw,
            str(selected.get("capacity_explanation", "No located demand node")),
            str(selected.get("source_id", "")),
        )
        distance_status = (
            "unknown"
            if distance is None
            else "pass"
            if distance <= p.max_grid_distance_km
            else "fail"
        )
        if distance_status == "fail" and not bool(grid.coordinate_available.all()):
            distance_status = "unknown"
        gate(
            "grid_distance",
            distance_status,
            distance,
            p.max_grid_distance_km,
            "Distance to selected published-capacity node boundary; unmapped nodes may be nearer",
            str(selected.get("coordinate_source", "")),
        )

        for name, allowed in (
            ("zoning_status", "compatible"),
            ("availability_status", "available"),
            ("grid_connection_status", "confirmed"),
            ("other_protected_land_status", "clear"),
        ):
            value, review_source, reason = _review_value(properties, name, p)
            status = "unknown" if value is None else "pass" if value == allowed else "fail"
            gate(name, status, value, allowed, reason, review_source)
        for name, threshold, upper in (
            ("maximum_height_m", p.required_building_height_m, False),
            ("independent_fiber_routes", p.minimum_independent_fiber_routes, False),
            ("water_available_m3_day", p.water_requirement_m3_day, False),
            ("slope_deg", p.maximum_slope_deg, True),
            ("fiber_distance_km", p.max_fiber_distance_km, True),
        ):
            value, review_source, reason = _review_value(properties, name, p)
            numeric = optional_number(value)
            if numeric is not None and (
                numeric < 0
                or (name == "slope_deg" and numeric >= 90)
                or (name == "independent_fiber_routes" and numeric != int(numeric))
            ):
                numeric, reason = None, "Invalid nonphysical measurement"
            status = (
                "unknown"
                if numeric is None
                else "pass"
                if (numeric <= threshold if upper else numeric >= threshold)
                else "fail"
            )
            if not upper and threshold == 0:
                status, reason = (
                    "pass",
                    "No requirement under the supplied scenario; other needs excluded",
                )
            gate(name, status, numeric, threshold, reason, review_source)

        climate_near = _closest_climate(climate, longitude, latitude, p.weather_radius_km)
        price, price_source, price_reason = _review_value(
            properties, "price_eur_m2", p, max_age=p.max_price_age_days
        )
        price = optional_number(price)
        if price is not None and price < 0:
            price = None
        gate(
            "land_price",
            "pass" if price is not None else "unknown",
            price,
            "Current sourced asking price",
            price_reason,
            price_source,
            required=False,
        )
        scores: dict[str, float | None] = {
            "grid_distance": max(0.0, 1 - distance / p.max_grid_distance_km)
            if distance is not None and capacity_status == "pass"
            else None,
            "buildable_area": min(1.0, buildable.area / (2 * p.minimum_buildable_area_m2))
            if flood_complete and _query_covers(natura, geometry) and not repaired
            else None,
            "land_price": max(0.0, 1 - price / p.land_price_reference_eur_m2)
            if price is not None
            else None,
            "climate": (1 - float(climate_near["hot_hour_fraction"]))
            if climate_near.get("climate_score_eligible")
            else None,
        }
        lower = sum(p.weights[name] * value for name, value in scores.items() if value is not None)
        known_weight = sum(p.weights[name] for name, value in scores.items() if value is not None)
        failed = sum(row["status"] == "fail" for row in parcel_gates if row["required"])
        unknown = sum(row["status"] == "unknown" for row in parcel_gates if row["required"])
        state = "rejected" if failed else "needs_evidence" if unknown else "passes_screen"
        neighbor_rows = _project_neighbors(data.projects, parcel_id, longitude, latitude, p)
        neighbors.extend(neighbor_rows)
        for scene in data.imagery.get("features", []):
            footprint = _valid_geometry(scene)
            if footprint is not None and footprint.intersects(geometry):
                images.append(
                    {
                        "parcel_id": parcel_id,
                        **scene.get("properties", {}),
                        "scene_id": scene.get("id", scene.get("properties", {}).get("scene_id")),
                    }
                )
        record = {
            "parcel_id": parcel_id,
            "name": str(properties.get("name") or parcel_id),
            "cadastral_ref": properties.get("cadastral_ref"),
            "member_parcel_ids": properties.get("member_parcel_ids", [parcel_id]),
            "is_assembly": bool(properties.get("assembly", False)),
            "terrain_p95_slope_deg": terrain_lookup.get(parcel_id, {}).get("slope_p95_deg"),
            "terrain_max_slope_deg": terrain_lookup.get(parcel_id, {}).get("slope_max_deg"),
            "terrain_status": terrain_lookup.get(parcel_id, {}).get("terrain_status"),
            "terrain_coverage_fraction": terrain_lookup.get(parcel_id, {}).get("coverage_fraction"),
            "status": state,
            "latitude": latitude,
            "longitude": longitude,
            "plot_area_m2": area,
            "mapped_buildable_area_m2": buildable.area,
            "required_import_mw": p.required_import_mw,
            "grid_node_id": selected.get("node_id"),
            "grid_node_name": selected.get("name"),
            "published_demand_capacity_mw": selected.get("demand_capacity_mw"),
            "published_capacity_age_days": selected.get("age_days"),
            "grid_validity_status": selected.get("validity_status"),
            "grid_capacity_status": capacity_status,
            "queued_demand_mw": selected.get("queued_demand_mw"),
            "grid_distance_km": distance,
            "flood_overlap_fraction": flood_fraction,
            "natura_overlap_fraction": protected_fraction,
            "price_eur_m2": price,
            "indicative_land_cost_eur": price * area if price is not None else None,
            "assumed_connection_route_allowance_eur": distance * p.assumed_cable_cost_eur_km
            if distance is not None
            else None,
            "weather_site_id": climate_near.get("site_id"),
            "weather_distance_km": climate_near.get("distance_km"),
            "temperature_p99_c": climate_near.get("temperature_p99_c"),
            "weather_coverage_fraction": climate_near.get("coverage_fraction"),
            "nearby_inventory_records": len(neighbor_rows),
            "failed_gates": failed,
            "unknown_gates": unknown,
            "score_lower": lower * 100,
            "score_upper": (lower + 1 - known_weight) * 100,
            "evidence_fraction": known_weight,
            **{f"score_{name}": value for name, value in scores.items()},
            "source_id": source,
        }
        candidates.append(record)
        gates.extend(parcel_gates)
        features.append(
            {
                "type": "Feature",
                "id": parcel_id,
                "geometry": mapping(geometry),
                "properties": record,
            }
        )
    frame = pd.DataFrame(candidates)
    if not frame.empty:
        order = {"passes_screen": 0, "needs_evidence": 1, "rejected": 2}
        frame["_order"] = frame.status.map(order)
        frame = frame.sort_values(
            ["_order", "failed_gates", "score_lower", "parcel_id"],
            ascending=[True, True, False, True],
        ).drop(columns="_order")
        frame.insert(0, "review_order", np.arange(1, len(frame) + 1))
    warnings = list(data.warnings)
    if p.grid_demand_category != "cep_cad2":
        warnings.append(
            f"Demand category {p.grid_demand_category} is a scenario assumption; "
            "confirm the actual facility classification and technical qualification. "
            "A data center cannot assume non-CEP treatment from its business description."
        )
    if not bool(grid.coordinate_available.all()):
        warnings.append(
            "Some grid nodes lack verified coordinates; geographic screening is incomplete."
        )
    if not data.weather:
        warnings.append("No weather observations loaded; climate ranking remains unknown.")
    if data.projects.empty:
        warnings.append(
            "No EDI inventory loaded; generation and existing data-center context is unavailable."
        )
    return SitingStudy(
        p,
        frame,
        pd.DataFrame(gates),
        grid,
        pd.DataFrame(neighbors),
        climate,
        cooling,
        pd.DataFrame(images),
        data.sources,
        warnings,
        {"type": "FeatureCollection", "features": features},
    )
