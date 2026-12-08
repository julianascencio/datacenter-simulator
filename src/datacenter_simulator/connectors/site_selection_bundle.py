"""Portable, hashed local replay bundles and sourced parcel evidence overrides.

Private upstream inventories and licensed cadastral geometry belong in ignored
local outputs, not in repository fixtures or publicly deployed example reports.
"""

import copy
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd

from datacenter_simulator.models.site_selection import SitingDataset

REVIEW_FIELDS = frozenset(
    {
        "zoning_status",
        "availability_status",
        "grid_connection_status",
        "other_protected_land_status",
        "maximum_height_m",
        "independent_fiber_routes",
        "fiber_distance_km",
        "water_available_m3_day",
        "slope_deg",
        "price_eur_m2",
    }
)


def clean_json(value: Any) -> Any:
    """Normalize pandas/NumPy scalars, NaN and timestamps without losing real zero."""
    if isinstance(value, pd.DataFrame):
        return json.loads(value.to_json(orient="records", date_format="iso"))
    if isinstance(value, dict):
        return {str(key): clean_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(item) for item in value]
    if isinstance(value, (pd.Timestamp, Path)):
        return str(value)
    if hasattr(value, "item"):
        return clean_json(value.item())
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if pd.notna(value) and abs(value) != float("inf") else None
    if value is pd.NA or value is pd.NaT:
        return None
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def write_json(path: Path, value: Any) -> None:
    """Atomically replace a strict UTF-8 JSON file in its own directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(clean_json(value), ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def _table(frame: pd.DataFrame) -> dict[str, Any]:
    return {"columns": list(frame.columns), "records": clean_json(frame)}


def _read_table(value: dict[str, Any]) -> pd.DataFrame:
    return pd.DataFrame(value["records"], columns=value["columns"])


def save_siting_bundle(data: SitingDataset, directory: str | Path) -> Path:
    """Save all normalized inputs and provenance for an offline, hash-checked replay."""
    target = Path(directory)
    content = {
        "schema_version": 1,
        "grid": _table(data.grid),
        "layers": data.layers,
        "projects": _table(data.projects),
        "weather": {name: _table(frame) for name, frame in data.weather.items()},
        "weather_locations": data.weather_locations,
        "imagery": data.imagery,
        "sources": data.sources,
        "warnings": data.warnings,
        "coverage": _table(data.coverage),
        "metadata": data.metadata,
    }
    path = target / "bundle.json"
    write_json(path, content)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    write_json(
        target / "manifest.json",
        {
            "schema_version": 1,
            "bundle": "bundle.json",
            "sha256": digest,
            "data_status": "synthetic"
            if data.metadata.get("synthetic")
            else "locally-held-source-data",
            "redistribution": (
                "Check source licenses and private inventory permissions before sharing"
            ),
        },
    )
    return path


def load_siting_bundle(directory: str | Path) -> SitingDataset:
    """Reject corrupt/incompatible bundles; never fetch a network dependency during replay."""
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1 or manifest.get("bundle") != "bundle.json":
        raise ValueError("unsupported siting manifest")
    raw = (directory / "bundle.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest.get("sha256"):
        raise ValueError("siting bundle SHA256 mismatch")
    data = json.loads(raw)
    if data.get("schema_version") != 1:
        raise ValueError("unsupported siting bundle schema")
    return SitingDataset(
        grid=_read_table(data["grid"]),
        layers=data["layers"],
        projects=_read_table(data["projects"]),
        weather={name: _read_table(frame) for name, frame in data["weather"].items()},
        weather_locations=data["weather_locations"],
        imagery=data["imagery"],
        sources=data["sources"],
        warnings=data["warnings"],
        coverage=_read_table(data["coverage"]),
        metadata=data["metadata"],
    )


def apply_parcel_evidence(data: SitingDataset, evidence: list[dict[str, Any]]) -> SitingDataset:
    """Apply explicit reviewed values with source/date, retaining an audit trail.

    Rows contain parcel_id, field, value, source and as_of. They cannot alter
    geometry or published grid measurements. A supplied statement is attributed
    to its source; this function does not independently verify the statement.
    """
    layers = copy.deepcopy(data.layers)
    lookup = {
        str(
            feature.get("properties", {}).get("parcel_id")
            or feature.get("properties", {}).get("cadastral_ref")
        ): feature
        for feature in layers.get("parcels", {}).get("features", [])
    }
    from datetime import date

    from datacenter_simulator.methods.site_selection import optional_number

    seen: set[tuple[str, str]] = set()
    for row in evidence:
        parcel_id, field = str(row.get("parcel_id", "")), str(row.get("field", ""))
        if parcel_id not in lookup or field not in REVIEW_FIELDS:
            raise ValueError("evidence references an unknown parcel or unsupported field")
        if (parcel_id, field) in seen:
            raise ValueError("duplicate evidence for a parcel field")
        seen.add((parcel_id, field))
        source = row.get("source")
        if not isinstance(source, str) or not source.strip() or len(source) > 4000:
            raise ValueError("review evidence requires a bounded nonempty source")
        date.fromisoformat(row["as_of"])
        value = row.get("value")
        if field.endswith("_status"):
            if not isinstance(value, str) or len(value) > 200:
                raise ValueError("status evidence must be a short string")
        else:
            numeric = optional_number(value)
            if numeric is None or numeric < 0:
                raise ValueError("numeric evidence must be finite and nonnegative")
            if field == "independent_fiber_routes" and numeric != int(numeric):
                raise ValueError("independent route count must be an integer")
        properties = lookup[parcel_id].setdefault("properties", {})
        properties[field] = value
        properties[field + "_source"] = source
        properties[field + "_as_of"] = row["as_of"]
    metadata = copy.deepcopy(data.metadata)
    metadata.setdefault("review_evidence", []).extend(copy.deepcopy(evidence))
    return replace(data, layers=layers, metadata=metadata)


def assemble_parcels(data: SitingDataset, groups: dict[str, list[str]]) -> SitingDataset:
    """Append explicit contiguous parcel assemblies without inheriting legal clearances.

    Shared geometry is unioned once. Disconnected or overlapping source members
    are rejected, and original parcels remain individually reviewable. Assembly
    ownership, pricing and planning must be evidenced for the complete assembly.
    """
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    layers = copy.deepcopy(data.layers)
    collection = layers.get("parcels", {})
    lookup = {
        str(
            f.get("properties", {}).get("parcel_id") or f.get("properties", {}).get("cadastral_ref")
        ): f
        for f in collection.get("features", [])
    }
    source_features = collection.get("features", [])
    if len(lookup) != len(source_features) or any(key in {"", "None"} for key in lookup):
        raise ValueError("source parcels require present and unique identifiers")
    additions = []
    for identifier, members in groups.items():
        if not isinstance(identifier, str) or not identifier or identifier in lookup:
            raise ValueError("assembly identifier must be new and nonempty")
        if not isinstance(members, list) or len(members) < 2 or len(set(members)) != len(members):
            raise ValueError("assembly requires at least two unique parcel identifiers")
        if any(member not in lookup for member in members):
            raise ValueError("assembly references an unknown parcel")
        geometries = [shape(lookup[member]["geometry"]) for member in members]
        if any(
            g.is_empty or not g.is_valid or g.geom_type not in {"Polygon", "MultiPolygon"}
            for g in geometries
        ):
            raise ValueError("assembly members require valid polygon geometry")
        geometry = unary_union(geometries)
        if geometry.geom_type != "Polygon":
            raise ValueError("assembly must be contiguous along shared edges")
        if sum(g.area for g in geometries) - geometry.area > max(1e-14, geometry.area * 1e-8):
            raise ValueError("assembly member polygons overlap; reconcile source boundaries")
        additions.append(
            {
                "type": "Feature",
                "geometry": mapping(geometry),
                "properties": {
                    "parcel_id": identifier,
                    "name": identifier,
                    "assembly": True,
                    "member_parcel_ids": list(members),
                    "source_id": collection.get("source_id"),
                    "zoning_status": "unknown",
                    "availability_status": "unknown",
                    "geometry_review_required": any(
                        lookup[m].get("properties", {}).get("geometry_review_required", False)
                        for m in members
                    ),
                },
            }
        )
    collection.setdefault("features", []).extend(additions)
    metadata = copy.deepcopy(data.metadata)
    metadata.setdefault("parcel_assemblies", {}).update(copy.deepcopy(groups))
    return replace(data, layers=layers, metadata=metadata)
