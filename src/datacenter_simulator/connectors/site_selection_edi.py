"""Local EDI project inventories and an optional, audited EDI weather bridge.

Catalogue membership is not proof of present operation, parcel accuracy, a power
purchase agreement or available grid access. No private catalogue ships here.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import ssl
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd

CATEGORIES = ("pv", "wind", "hydro", "gas", "bess", "data_centers")
CAPACITY_FIELDS = {
    "pv": ("capacity_ac_mw", "capacity_dc_mw", "capacity_unspecified_mw"),
    "wind": (
        "installed_capacity_mw",
        "commissioned_capacity_mw",
        "planned_capacity_mw",
        "awarded_capacity_mw",
        "historical_capacity_mw",
    ),
    "hydro": (
        "installed_capacity_mw",
        "operational_capacity_mw",
        "planned_capacity_mw",
        "historical_capacity_mw",
    ),
    "gas": (
        "installed_capacity_mw",
        "operational_capacity_mw",
        "planned_capacity_mw",
        "historical_capacity_mw",
    ),
    "bess": ("power_capacity_mw",),
    # Grid/facility capacities never become IT capacities without a design scenario.
    "data_centers": ("it_capacity_mw",),
}
WEATHER_COLUMNS = {
    "temperature_c": "temp_air_c",
    "relative_humidity_percent": "relative_humidity_pct",
    "wind_speed_ms": "wind_speed_m_s",
    "precipitation_mm": "precipitation_mm",
    "ghi_wm2": "ghi_w_m2",
}


@dataclass(frozen=True)
class EdiInventory:
    records: pd.DataFrame
    coverage: pd.DataFrame
    provenance: dict[str, Any]
    sources: list[dict[str, Any]]


@dataclass(frozen=True)
class EdiWeatherResult:
    frame: pd.DataFrame
    provenance: dict[str, Any]
    sources: list[dict[str, Any]]


@contextmanager
def _native_httpx_errors(message: str) -> Iterator[None]:
    """Normalize optional native-client errors without exposing request credentials."""
    try:
        yield
    except Exception as exc:
        httpx_module = sys.modules.get("httpx")
        error_class = getattr(httpx_module, "HTTPError", None)
        if isinstance(error_class, type) and isinstance(exc, error_class):
            raise RuntimeError(message) from None
        raise


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _snapshot(root: Path, expected_commit: str | None) -> tuple[str | None, dict[str, str]]:
    manifest_path = root / "edi-source-manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        commit = manifest.get("commit")
        hashes = {f["path"]: f["sha"] for f in manifest.get("files", [])}
    elif (root / ".git").exists():
        commit = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip()
        tree = subprocess.check_output(
            ["git", "-C", str(root), "ls-tree", "-r", "HEAD", "--", "catalogues"],
            text=True,
        )
        hashes = {line.split("\t", 1)[1]: line.split()[2] for line in tree.splitlines()}
    else:
        commit, hashes = None, {}
    if expected_commit is not None and (commit != expected_commit or not hashes):
        raise ValueError("EDI commit cannot be verified against a Git tree or source manifest")
    return commit, hashes


def _read_verified(path: Path, root: Path, hashes: dict[str, str]) -> bytes:
    data = path.read_bytes()
    relative = path.relative_to(root).as_posix()
    if hashes:
        expected = hashes.get(relative)
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if expected is None or actual != expected:
            raise ValueError(f"EDI source differs from the pinned snapshot: {relative}")
    return data


def _normalise_project(record: dict[str, Any], category: str, path: str) -> dict[str, Any]:
    identity = record.get("record_id")
    if not isinstance(identity, str) or not identity:
        raise ValueError(f"EDI project without record_id in {path}")
    latitude, longitude = _finite(record.get("latitude")), _finite(record.get("longitude"))
    located = (
        latitude is not None
        and longitude is not None
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    )
    source_ids = record.get("sources")
    if source_ids is None or (isinstance(source_ids, float) and math.isnan(source_ids)):
        source_ids = []
    elif isinstance(source_ids, np.ndarray):
        # Arrow list columns are NumPy arrays when materialized by pandas.
        source_ids = source_ids.tolist()
    if not isinstance(source_ids, list) or not all(isinstance(s, str) for s in source_ids):
        raise ValueError(f"Invalid EDI source IDs: {identity}")
    capacity, basis = None, None
    for field in CAPACITY_FIELDS[category]:
        value = _finite(record.get(field))
        if value is not None and value >= 0:
            capacity, basis = value, field
            break
    keys = (
        "record_scope",
        "aggregation_role",
        "parent_record_id",
        "facility_id",
        "phase_id",
        "capacity_scope",
        "status_as_of",
        "status_date_basis",
        "location_accuracy",
        "quality_status",
        "last_verified_at",
        "notes",
        "region",
        "locality",
        "it_capacity_mw",
        "it_capacity_basis",
        "grid_capacity_mw",
        "grid_capacity_basis",
        "facility_capacity_mw",
        "facility_capacity_basis",
        "capacity_reference_year",
    )
    return {
        **{key: record.get(key) for key in keys},
        **{key: record.get(key) for key in CAPACITY_FIELDS[category]},
        "project_id": f"edi:{category}:{identity}",
        "record_id": identity,
        "name": record["name"] if isinstance(record.get("name"), str) else identity,
        "category": category,
        "country_code": record.get("country_code"),
        "latitude": latitude if located else np.nan,
        "longitude": longitude if located else np.nan,
        "status": record["status"] if isinstance(record.get("status"), str) else "unknown",
        "capacity_mw": capacity,
        "capacity_basis": basis,
        "source_ids": source_ids,
        "source_registry_ids": [f"edi:{category}:{s}" for s in source_ids],
        "source_id": f"edi:{category}",
        "source_file": path,
        "capacity_aggregation_eligible": False,
    }


def load_edi_projects(
    checkout: str | Path,
    country_code: str = "ESP",
    *,
    expected_commit: str | None = None,
    categories: Sequence[str] = CATEGORIES,
) -> EdiInventory:
    """Read canonical local JSONL or generated project Parquet, retaining unknowns.

    ``edi-source-manifest.json`` can pin a mirror using Git blob hashes. Missing
    files remain explicit coverage gaps. A complete snapshot is not a census.
    Capacities are retained individually; this adapter never sums overlapping
    campuses, facilities, phases, historical rows or generation technologies.
    """
    root = Path(checkout).resolve()
    if not root.is_dir():
        raise FileNotFoundError(root)
    if not isinstance(country_code, str) or len(country_code) != 3:
        raise ValueError("EDI country_code must be an ISO alpha-3 code, e.g. ESP")
    if not categories or any(c not in CATEGORIES for c in categories):
        raise ValueError("Unknown or empty EDI catalogue selection")
    country_code = country_code.upper()
    commit, hashes = _snapshot(root, expected_commit)
    rows: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    retrieved = datetime.now(UTC).isoformat()
    for category in categories:
        prefix = f"catalogues/{category}/records/projects/"
        paths = sorted((root / prefix).glob("*.jsonl"))
        expected_paths = {p for p in hashes if p.startswith(prefix) and p.endswith(".jsonl")}
        if not paths:
            paths = [
                p
                for p in (
                    root / f"catalogues/{category}/projects.parquet",
                    root / f"artifacts/{category}/projects.parquet",
                )
                if p.exists()
            ]
        count_all = 0
        category_rows: list[dict[str, Any]] = []
        for path in paths:
            data = _read_verified(path, root, hashes)
            relative = path.relative_to(root).as_posix()
            files.append({"path": relative, "sha256": _sha(data), "size_bytes": len(data)})
            records = (
                pd.read_parquet(path).to_dict("records")
                if path.suffix == ".parquet"
                else (json.loads(line) for line in data.splitlines() if line.strip())
            )
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError(f"EDI project must be a JSON object in {relative}")
                count_all += 1
                if record.get("country_code") == country_code:
                    category_rows.append(
                        _normalise_project(
                            {str(k): v for k, v in record.items()}, category, relative
                        )
                    )
        missing = sorted(expected_paths - {p.relative_to(root).as_posix() for p in paths})
        coverage.append(
            {
                "category": category,
                "country_code": country_code,
                "files_loaded": len(paths),
                "expected_files": len(expected_paths) or None,
                "missing_files": missing,
                "all_country_records": count_all,
                "records": len(category_rows),
                "geocoded_records": sum(pd.notna(r["latitude"]) for r in category_rows),
                "operating_records": sum(
                    r["status"] in {"operating", "operational"} for r in category_rows
                ),
                "unknown_status_records": sum(r["status"] == "unknown" for r in category_rows),
                "status": "missing"
                if not paths
                else "partial_snapshot"
                if missing
                else "verified_snapshot"
                if hashes
                else "unpinned_local_snapshot",
                "national_census": False,
            }
        )
        source_id = f"edi:{category}"
        sources.append(
            {
                "source_id": source_id,
                "title": f"EDI {category} project catalogue",
                "provider": "Energy Data Insights",
                "url": "https://github.com/julianascencio/energy-data-insights/tree/"
                + (commit or "main")
                + f"/catalogues/{category}",
                "retrieved_at": retrieved,
                "as_of": None,
                "license": "Source-specific terms",
                "attribution": "Energy Data Insights and the underlying sources",
                "coverage": f"{country_code}; curated inventory, not a national census",
                "status": coverage[-1]["status"],
                "notes": "Operation, exact location and deliverable power need verification.",
            }
        )
        registry_path = root / f"catalogues/{category}/sources.json"
        registry = (
            json.loads(_read_verified(registry_path, root, hashes))
            if registry_path.exists()
            else {}
        )
        referenced = {s for row in category_rows for s in row["source_ids"]}
        for source in sorted(referenced):
            entry = registry.get(source, {})
            sources.append(
                {
                    **entry,
                    "source_id": f"edi:{category}:{source}",
                    "original_source_id": source,
                    "provider": entry.get("publisher", "Unknown"),
                    "title": entry.get("title", source),
                    "as_of": entry.get("published_at", entry.get("published_date")),
                    "status": "catalogue_reference" if entry else "missing_registry_entry",
                }
            )
        rows.extend(category_rows)
    frame = pd.DataFrame(rows)
    if frame.empty:
        frame = pd.DataFrame(
            columns=[
                "project_id",
                "name",
                "category",
                "latitude",
                "longitude",
                "status",
                "status_as_of",
                "capacity_mw",
                "capacity_basis",
                "source_id",
                "source_ids",
            ]
        )
    elif frame.project_id.duplicated().any():
        raise ValueError("Duplicate EDI project identities require upstream reconciliation")
    return EdiInventory(
        frame,
        pd.DataFrame(coverage),
        {
            "upstream_commit": commit,
            "country_code": country_code,
            "retrieved_at": retrieved,
            "files": files,
            "snapshot_pinned": bool(hashes),
            "snapshot_complete": bool(hashes)
            and all(c["status"] == "verified_snapshot" for c in coverage),
            "national_census": False,
            "capacity_aggregation_performed": False,
        },
        sources,
    )


@contextmanager
def _edi_package(checkout: str | Path | None) -> Iterator[Any]:
    if sys.version_info < (3, 12):
        raise ImportError("Live EDI weather requires Python >=3.12; cached replay supports 3.11")
    source = Path(checkout).resolve() / "data-retrieval/src" if checkout is not None else None
    if source is not None and not source.is_dir():
        raise FileNotFoundError(source)
    loaded = sys.modules.get("energy_data_retrieval")
    if source is not None and loaded is not None:
        if not Path(loaded.__file__).resolve().is_relative_to(source):
            raise ImportError("A different EDI checkout is already imported; use a fresh process")
    if source is not None:
        sys.path.insert(0, str(source))
    try:
        yield importlib.import_module("energy_data_retrieval.sources.open_meteo.client")
    except ImportError as exc:
        raise ImportError(
            "Install energy-data-retrieval from your authorized EDI checkout"
        ) from exc
    finally:
        if source is not None:
            sys.path.remove(str(source))


def _weather_frame(frame: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    stamps = pd.DatetimeIndex(pd.to_datetime(frame["timestamp"], utc=True))
    expected = pd.date_range(start, end + timedelta(days=1), inclusive="left", freq="h", tz="UTC")
    if stamps.hasnans or stamps.has_duplicates or not stamps.sort_values().equals(expected):
        raise ValueError("EDI weather must cover each requested UTC hour exactly once")
    result = pd.DataFrame(index=stamps)
    result.index.name = "timestamp"
    for original, canonical in WEATHER_COLUMNS.items():
        values = (
            pd.to_numeric(frame[original], errors="raise").to_numpy(dtype=float)
            if original in frame
            else np.full(len(frame), np.nan)
        )
        if np.isinf(values).any():
            raise ValueError(f"Infinite EDI weather values in {original}")
        result[canonical] = values
    humidity = result.relative_humidity_pct
    if ((humidity < 0) | (humidity > 100)).any():
        raise ValueError("EDI relative humidity must be percent in [0, 100]")
    for field in ("wind_speed_m_s", "precipitation_mm", "ghi_w_m2"):
        if (result[field] < 0).any():
            raise ValueError(f"Negative weather quantity: {field}")
    result = result.sort_index()
    result["timestamp"] = result.index
    result["time"] = result.index
    return result


def fetch_edi_weather(
    latitude: float,
    longitude: float,
    start: str | date,
    end: str | date,
    *,
    site_id: str = "site",
    checkout: str | Path | None = None,
    client: Any = None,
    cache_directory: str | Path | None = None,
    offline: bool = False,
    refresh: bool = False,
) -> EdiWeatherResult:
    """Retrieve ERA5 using EDI, or replay a query-bound, SHA-256 verified CSV.

    Dates are inclusive UTC calendar dates. Native EDI interval alignment is
    preserved. Unavailable precipitation remains NaN. Model data are neither
    station observations nor a substitute for a design-extreme climatology.
    """
    lat, lon = _finite(latitude), _finite(longitude)
    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("Weather coordinates must be finite WGS84 latitude/longitude")
    first = date.fromisoformat(str(start))
    last = date.fromisoformat(str(end))
    if first > last or not site_id:
        raise ValueError("Weather needs a nonempty site ID and ordered inclusive dates")
    query = {
        "latitude": lat,
        "longitude": lon,
        "start": str(first),
        "end": str(last),
        "site_id": site_id,
        "model": "ERA5",
        "schema_version": 1,
    }
    key = _sha(json.dumps(query, sort_keys=True).encode())[:24]
    directory = Path(cache_directory) if cache_directory is not None else None
    csv_path = directory / f"edi-weather-{key}.csv" if directory is not None else None
    meta_path = directory / f"edi-weather-{key}.json" if directory is not None else None
    if csv_path is not None and meta_path is not None and csv_path.exists() and not refresh:
        metadata = json.loads(meta_path.read_text())
        if metadata.get("query") != query or _sha(csv_path.read_bytes()) != metadata.get("sha256"):
            raise ValueError("EDI weather cache query or checksum mismatch")
        canonical = pd.read_csv(csv_path)
        native = canonical.rename(columns={v: k for k, v in WEATHER_COLUMNS.items()})
        result = _weather_frame(native, first, last)
        return EdiWeatherResult(result, metadata, metadata["sources"])
    if offline:
        raise FileNotFoundError("No verified EDI weather cache for this site and period")
    with _native_httpx_errors("EDI weather service request failed"):
        if client is None:
            with _edi_package(checkout) as module:
                import httpx

                transport_module = importlib.import_module("energy_data_retrieval.transport")
                transport = httpx.HTTPTransport(
                    proxy=os.environ.get("HTTPS_PROXY"),
                    verify=ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE")),
                )
                with transport_module.HTTPClient(
                    module.OPEN_METEO_HOSTS, transport=transport
                ) as http:
                    edi = module.OpenMeteoClient(
                        http, product=module.WeatherProduct.ERA5, include_degradation=True
                    )
                    chunks = list(
                        edi.iter_weather([module.Site(site_id, lat, lon)], first, last, workers=2)
                    )
        else:
            chunks = list(
                client.iter_weather(
                    [SimpleNamespace(site_id=site_id, latitude=lat, longitude=lon)],
                    first,
                    last,
                    workers=2,
                )
            )
    if not chunks or any(str(chunk.product).lower() != "era5" for chunk in chunks):
        raise ValueError("Expected explicit EDI ERA5 weather chunks")
    result = _weather_frame(pd.concat([c.frame for c in chunks], ignore_index=True), first, last)
    cells = sorted({(float(c.cell_latitude), float(c.cell_longitude)) for c in chunks})
    if any(not (-90 <= a <= 90 and -180 <= b <= 180) for a, b in cells):
        raise ValueError("Invalid EDI model-cell coordinates")
    source_id = f"weather:edi:era5:{key}"
    source = {
        "source_id": source_id,
        "title": "EDI / Open-Meteo ERA5 hourly reanalysis",
        "provider": "Open-Meteo / ECMWF",
        "url": "https://open-meteo.com/en/docs/historical-weather-api",
        "license": "CC BY 4.0; provider access terms also apply",
        "attribution": "Open-Meteo; ERA5 / Copernicus Climate Change Service",
        "retrieved_at": datetime.now(UTC).isoformat(),
        "as_of": str(last),
        "coverage": "Requested UTC period and nearest native ERA5 model cell",
        "status": "retrieved",
        "notes": "Modelled data, not station observations.",
    }
    metadata = {
        **query,
        "query": query,
        "source_id": source_id,
        "period_start": pd.Timestamp(first, tz="UTC").isoformat(),
        "period_end": (pd.Timestamp(last, tz="UTC") + pd.Timedelta(hours=23)).isoformat(),
        "model_cells": [{"latitude": a, "longitude": b} for a, b in cells],
        "hours": len(result),
        "station_observations": False,
        "timestamp_convention": "UTC interval start",
        "native_alignment": dict(chunks[0].frame.attrs),
        "unavailable_fields": [c for c in WEATHER_COLUMNS.values() if result[c].isna().all()],
        "requests": [
            asdict(c.request)
            if is_dataclass(c.request) and not isinstance(c.request, type)
            else dict(c.request)
            for c in chunks
        ],
        "sources": [source],
    }
    if checkout is not None:
        metadata["upstream_commit"] = _snapshot(Path(checkout).resolve(), None)[0]
    if csv_path is not None and meta_path is not None:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        data = result.to_csv(index=False).encode()
        metadata["sha256"] = _sha(data)
        csv_path.write_bytes(data)
        meta_path.write_text(json.dumps(metadata, indent=2, default=str) + "\n")
    return EdiWeatherResult(result, metadata, [source])
