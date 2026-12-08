"""Bounded IGN digital-terrain acquisition and parcel slope screening.

Slope is derived from the terrain grid, not satellite colour or a flat fallback.
Download dates do not substitute for the underlying elevation survey's vintage.
Unknown vintage, incomplete coverage and constant/zero surfaces require review.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests
from pyproj import CRS, Transformer
from scipy.ndimage import binary_erosion
from shapely.geometry import box, mapping, shape
from shapely.ops import transform

IGN_WCS_URL = "https://servicios.idee.es/wcs-inspire/mdt"
IGN_TERRAIN_REFERENCE = "https://pnoa.ign.es/pnoa-lidar/visualizadores-y-servicios-web"
_MAX_CELLS = 4_000_000
_MAX_BYTES = 100_000_000


@dataclass
class TerrainDataset:
    """Measured terrain indicators and separately eligible evidence overrides."""

    parcel_metrics: pd.DataFrame = field(default_factory=pd.DataFrame)
    overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    raster_path: str | None = None


def _rasterio() -> Any:
    try:
        import rasterio
    except ImportError as exc:
        raise ImportError("Terrain screening requires rasterio; install the siting extra") from exc
    return rasterio


def analyze_terrain_raster(
    raster_path: str | Path,
    parcels: dict[str, Any],
    *,
    source: dict[str, Any],
    minimum_coverage: float = 0.99,
    maximum_resolution_m: float = 25.1,
    max_cells: int = _MAX_CELLS,
) -> TerrainDataset:
    """Measure max/p95 slope using finite differences and a complete 3×3 halo.

    Polygon cells use ``all_touched`` conservatively. Masked/nodata elevations,
    nonphysical elevations and every cell lacking its surrounding halo are
    excluded. Parcel area outside the raster remains missing. Integer elevation
    quantisation is recorded, with a conservative slope bound for that numerical
    uncertainty; this bound does not replace surveyed vertical accuracy.

    Overrides use the conservative maximum, not p95. No override is emitted
    without a source vintage; its age is subsequently checked by the core gates.
    """
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum_coverage must be in (0, 1]")
    if maximum_resolution_m <= 0 or max_cells < 9:
        raise ValueError("resolution and cell limits must be positive")
    rasterio = _rasterio()
    from rasterio.features import geometry_mask, geometry_window
    from rasterio.windows import Window, WindowError

    path = Path(raster_path)
    if path.stat().st_size > _MAX_BYTES:
        raise ValueError("Terrain raster exceeds the download size limit")
    result = TerrainDataset(sources=[dict(source)], raster_path=str(path.resolve()))
    result.sources[0]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    vintage = source.get("as_of")
    try:
        date.fromisoformat(str(vintage))
        vintage_known = True
    except (ValueError, TypeError):
        vintage_known = False
    if not vintage_known:
        result.warnings.append(
            "DEM survey vintage is unknown. Derived slopes are review indicators; "
            "the download date cannot establish current terrain evidence."
        )
    rows = []
    with rasterio.open(path) as dataset:
        if dataset.count != 1 or dataset.width * dataset.height > max_cells:
            raise ValueError("Terrain requires one bounded elevation band")
        if not dataset.crs:
            raise ValueError("Terrain raster must declare its projected coordinate system")
        raster_crs = CRS.from_user_input(dataset.crs)
        if not raster_crs.is_projected or raster_crs.utm_zone is None:
            raise ValueError("Terrain slope requires a projected UTM grid in metres")
        if any(axis.unit_name.lower() not in {"metre", "meter"} for axis in raster_crs.axis_info):
            raise ValueError("Terrain horizontal units must be metres")
        affine = dataset.transform
        if affine.b != 0 or affine.d != 0 or affine.a <= 0 or affine.e >= 0:
            raise ValueError("Terrain raster must be north-up without rotated pixels")
        dx, dy = float(affine.a), float(-affine.e)
        if max(dx, dy) > maximum_resolution_m:
            raise ValueError("Terrain resolution is too coarse for parcel slope screening")
        if dataset.width < 3 or dataset.height < 3:
            raise ValueError("Terrain raster is too small for a complete gradient halo")
        values = dataset.read(1, masked=True).astype(float)
        scale, offset = float(dataset.scales[0]), float(dataset.offsets[0])
        if not math.isfinite(scale) or scale <= 0 or not math.isfinite(offset):
            raise ValueError("Invalid terrain elevation scale or offset")
        elevations = values.filled(np.nan) * scale + offset
        valid = np.isfinite(elevations) & (elevations >= -500) & (elevations <= 9000)
        valid &= ~np.ma.getmaskarray(values)
        gradient_valid = binary_erosion(valid, structure=np.ones((3, 3)), border_value=0)
        gy, gx = np.gradient(np.where(valid, elevations, np.nan), dy, dx)
        slope = np.degrees(np.arctan(np.hypot(gx, gy)))
        gradient_valid &= np.isfinite(slope)
        quantum = scale if np.issubdtype(np.dtype(dataset.dtypes[0]), np.integer) else 0.0
        upper_slope = np.degrees(
            np.arctan(
                np.hypot(
                    np.abs(gx) + quantum / (2 * dx),
                    np.abs(gy) + quantum / (2 * dy),
                )
            )
        )
        raster_extent = box(*dataset.bounds)
        converter = Transformer.from_crs("OGC:CRS84", raster_crs, always_xy=True)
        identifiers: set[str] = set()
        for feature in parcels.get("features", []):
            props = feature.get("properties") or {}
            parcel_id = str(props.get("parcel_id") or props.get("cadastral_ref") or "")
            if not parcel_id or parcel_id in identifiers:
                raise ValueError("Terrain parcels require unique parcel identifiers")
            identifiers.add(parcel_id)
            row: dict[str, Any] = {
                "parcel_id": parcel_id,
                "slope_max_deg": None,
                "slope_p95_deg": None,
                "slope_max_quantization_bound_deg": None,
                "coverage_fraction": 0.0,
                "raster_footprint_coverage_fraction": 0.0,
                "valid_gradient_cells": 0,
                "valid_elevation_cells": 0,
                "selected_raster_cells": 0,
                "gradient_halo_pixels": 1,
                "nodata_value": (
                    float(dataset.nodata)
                    if dataset.nodata is not None and math.isfinite(float(dataset.nodata))
                    else None
                ),
                "pixel_resolution_x_m": dx,
                "pixel_resolution_y_m": dy,
                "elevation_quantization_m": quantum if quantum else None,
                "elevation_min_m": None,
                "elevation_max_m": None,
                "raster_crs": raster_crs.to_string(),
                "source_id": source.get("source_id"),
                "source_as_of": vintage if vintage_known else None,
                "retrieved_at": source.get("retrieved_at"),
                "source_sha256": result.sources[0]["sha256"],
                "terrain_status": "unknown",
                "override_eligible": False,
                "method": (
                    "Central differences; projected metres; complete 3x3 halo; all-touched cells"
                ),
            }
            try:
                raw_geometry = shape(feature.get("geometry") or {})
                if (
                    raw_geometry.is_empty
                    or not raw_geometry.is_valid
                    or raw_geometry.geom_type not in {"Polygon", "MultiPolygon"}
                ):
                    raise ValueError("Invalid parcel polygon")
                geometry = transform(converter.transform, raw_geometry)
                if not math.isfinite(geometry.area) or geometry.area <= 0:
                    raise ValueError("Nonphysical projected parcel area")
                footprint_coverage = min(
                    1.0,
                    geometry.intersection(raster_extent).area / geometry.area,
                )
                row["raster_footprint_coverage_fraction"] = footprint_coverage
                if footprint_coverage == 0:
                    row["terrain_status"] = "outside_raster"
                    rows.append(row)
                    continue
                window = geometry_window(dataset, [mapping(geometry)], boundless=True)
                window = window.intersection(Window(0, 0, dataset.width, dataset.height))
                r0, c0 = int(window.row_off), int(window.col_off)
                height, width = int(window.height), int(window.width)
                selection = geometry_mask(
                    [mapping(geometry)],
                    out_shape=(height, width),
                    transform=dataset.window_transform(window),
                    all_touched=True,
                    invert=True,
                )
                valid_subset = gradient_valid[r0 : r0 + height, c0 : c0 + width] & selection
                selected_cells = int(selection.sum())
                samples = int(valid_subset.sum())
                coverage = footprint_coverage * samples / selected_cells if selected_cells else 0.0
                row.update(
                    coverage_fraction=coverage,
                    valid_gradient_cells=samples,
                    selected_raster_cells=selected_cells,
                    valid_elevation_cells=int(
                        (valid[r0 : r0 + height, c0 : c0 + width] & selection).sum()
                    ),
                )
                if samples:
                    sample_slopes = slope[r0 : r0 + height, c0 : c0 + width][valid_subset]
                    sample_elevations = elevations[r0 : r0 + height, c0 : c0 + width][valid_subset]
                    row.update(
                        slope_max_deg=float(np.max(sample_slopes)),
                        slope_p95_deg=float(np.quantile(sample_slopes, 0.95)),
                        slope_max_quantization_bound_deg=float(
                            np.max(upper_slope[r0 : r0 + height, c0 : c0 + width][valid_subset])
                        ),
                        elevation_min_m=float(np.min(sample_elevations)),
                        elevation_max_m=float(np.max(sample_elevations)),
                    )
                    constant = np.ptp(sample_elevations) == 0
                else:
                    constant = False
                physical_valid = (
                    samples >= 9
                    and coverage >= minimum_coverage
                    and not constant
                    and not props.get("geometry_review_required")
                )
                row["terrain_status"] = (
                    "constant_surface_requires_review"
                    if constant
                    else "complete"
                    if physical_valid and vintage_known
                    else "measured_vintage_unknown"
                    if physical_valid
                    else "incomplete"
                )
                if physical_valid and vintage_known:
                    row["override_eligible"] = True
                    result.overrides[parcel_id] = {
                        "slope_deg": row["slope_max_quantization_bound_deg"],
                        "slope_deg_source": source.get("url") or source.get("source_id"),
                        "slope_deg_as_of": vintage,
                    }
            except (ValueError, TypeError, KeyError, WindowError) as exc:
                row["terrain_status"] = "invalid"
                result.warnings.append(f"Terrain parcel {parcel_id}: {exc}")
            rows.append(row)
        result.sources[0]["notes"] = (
            str(source.get("notes") or "")
            + f" Raster {dataset.width}x{dataset.height}, {raster_crs.to_string()}, "
            f"{dx:.4f}x{dy:.4f} m pixels; nodata={dataset.nodata}; height scale={scale}. "
            "Grid slope is a screening indicator, not a current geotechnical survey. "
            "Quantization bound excludes unknown measurement and interpolation error."
        )
    result.parcel_metrics = pd.DataFrame(rows)
    return result


def fetch_spain_terrain(
    parcels: dict[str, Any],
    bbox: tuple[float, float, float, float],
    *,
    cache_dir: str | Path,
    resolution_m: int = 5,
    source_as_of: str | None = None,
    minimum_coverage: float = 0.99,
    timeout: float = 30,
    session: Any | None = None,
    max_cells: int = _MAX_CELLS,
) -> TerrainDataset:
    """Acquire a local IGN WCS GeoTIFF with a three-pixel gradient buffer.

    Peninsular/Balearic requests use ETRS89 / UTM 30N; Canary requests use the
    official REGCAN95 / UTM 28N coverage (EPSG:4083). Full-country raster requests
    are rejected. Supply ``source_as_of`` only from verified survey lineage.
    """
    from datacenter_simulator.connectors.site_selection_land import _bbox

    bbox = _bbox(bbox)
    if resolution_m not in {5, 25} or max_cells < 9 or timeout <= 0:
        raise ValueError("Terrain requires 5 or 25 m resolution and positive request limits")
    if source_as_of is not None:
        date.fromisoformat(source_as_of)
    epsg = 4083 if (bbox[1] + bbox[3]) / 2 < 32 else 25830
    converter = Transformer.from_crs("OGC:CRS84", f"EPSG:{epsg}", always_xy=True)
    xmin, ymin, xmax, ymax = converter.transform_bounds(*bbox, densify_pts=21)
    pad = 3 * resolution_m
    xmin, ymin = (math.floor(value / resolution_m) * resolution_m - pad for value in (xmin, ymin))
    xmax, ymax = (math.ceil(value / resolution_m) * resolution_m + pad for value in (xmax, ymax))
    if (xmax - xmin) * (ymax - ymin) / resolution_m**2 > max_cells:
        raise ValueError("Requested terrain area exceeds the bounded raster cell limit")
    params = [
        ("service", "WCS"),
        ("version", "2.0.1"),
        ("request", "GetCoverage"),
        ("coverageId", f"Elevacion{epsg}_{resolution_m}"),
        ("format", "image/tiff"),
        ("subset", f"x({xmin},{xmax})"),
        ("subset", f"y({ymin},{ymax})"),
    ]
    key = hashlib.sha256(json.dumps(params).encode()).hexdigest()
    cache = Path(cache_dir)
    path, receipt_path = cache / f"{key}.tif", cache / f"{key}.json"
    source = {
        "source_id": f"es_ign_mdt_{resolution_m}m",
        "title": f"IGN MDT {resolution_m} m terrain",
        "url": IGN_WCS_URL,
        "provider": "IGN / CNIG / Sistema Cartográfico Nacional",
        "retrieved_at": None,
        "as_of": source_as_of,
        "license": "CC-BY 4.0 compatible IGN geographic information reuse",
        "attribution": "Modelo Digital del Terreno del SCNE, CC-BY 4.0 scne.es",
        "sha256": None,
        "coverage": f"CRS84 bbox {bbox}; gradient buffer {pad} m",
        "status": "unavailable",
        "notes": f"Product reference: {IGN_TERRAIN_REFERENCE}",
    }
    try:
        cached = None
        if path.exists() and receipt_path.exists():
            try:
                cached = json.loads(receipt_path.read_text())
                age = datetime.now(UTC) - datetime.fromisoformat(cached["retrieved_at"])
                if (
                    not 0 <= age.total_seconds() < 7 * 86400
                    or hashlib.sha256(path.read_bytes()).hexdigest() != cached["sha256"]
                ):
                    cached = None
            except (ValueError, KeyError, OSError):
                cached = None
        if cached is None:
            client = session if session is not None else requests.Session()
            response = client.get(IGN_WCS_URL, params=params, timeout=timeout)
            response.raise_for_status()
            payload = response.content
            if len(payload) > _MAX_BYTES or not payload.startswith((b"II*\x00", b"MM\x00*")):
                raise ValueError("IGN did not return a bounded GeoTIFF elevation raster")
            cache.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
            cached = {
                "retrieved_at": datetime.now(UTC).isoformat(),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "request_params": params,
                "url": getattr(response, "url", IGN_WCS_URL),
            }
            receipt_path.write_text(json.dumps(cached, indent=2))
        source.update(
            retrieved_at=cached["retrieved_at"],
            sha256=cached["sha256"],
            status="available",
            url=cached.get("url", IGN_WCS_URL),
        )
        return analyze_terrain_raster(
            path,
            parcels,
            source=source,
            minimum_coverage=minimum_coverage,
            max_cells=max_cells,
            maximum_resolution_m=resolution_m * 1.01,
        )
    except (requests.RequestException, OSError, ValueError, ImportError) as exc:
        source["status"] = "unavailable"
        return TerrainDataset(sources=[source], warnings=[f"IGN terrain unavailable: {exc}"])
