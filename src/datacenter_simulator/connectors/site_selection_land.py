"""Bounded, traceable Spanish cadastral and environmental screening data.

Catastro's CP service does not implement result paging. Requests are tiled below
its documented 1 km² limit and deduplicated. Raw responses belong in an ignored
local cache, not package data: the cadastral licence restricts redistribution of
the original information. A returned parcel says nothing about ownership, sale
availability or permission to build a data centre.

All public geometry returned here is GeoJSON longitude/latitude (OGC:CRS84).
``coverage_status`` describes retrieval completeness for the requested layer;
it never asserts that the government has surveyed all flood hazards in an area.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests
from defusedxml import ElementTree
from pyproj import CRS, Transformer
from shapely import make_valid
from shapely.geometry import MultiPolygon, Polygon, box, mapping, shape
from shapely.ops import transform

CADASTRE_URL = "https://ovc.catastro.meh.es/INSPIRE/wfsCP.aspx"
FLOOD_URL = "https://gis.miteco.gob.es/geoserver/agua/wfs"
NATURA_URL = "https://iepnb.gob.es/geoserver/RN2000/rn2000/wms"
CADASTRE_LICENSE = "https://www.catastro.hacienda.gob.es/webinspire/documentos/Licencia.pdf"
DEFAULT_PILOT_BBOX = (-4.732, 41.513, -4.704, 41.533)
FLOOD_LAYERS = {
    "flood_10": "agua:Zi_laminas_q10",
    "flood_100": "agua:Zi_laminas_q100",
    "flood_500": "agua:Zi_laminas_q500",
    "flood_zfp": "agua:ZI_Laminas_ZFP",
}
_MAX_RESPONSE_BYTES = 30_000_000
_CRS84 = CRS.from_user_input("OGC:CRS84")


@dataclass
class LandDataset:
    """Layer geometry, source provenance and explicit gaps in coverage."""

    layers: dict[str, dict[str, Any]] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def extend(self, other: LandDataset) -> None:
        self.layers.update(other.layers)
        self.sources.extend(other.sources)
        self.warnings.extend(other.warnings)


class LandSourceError(ValueError):
    """A response cannot safely be used as spatial screening evidence."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _bbox(value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    if len(value) != 4 or not all(math.isfinite(float(x)) for x in value):
        raise ValueError("bbox requires four finite west, south, east, north coordinates")
    west, south, east, north = (float(x) for x in value)
    if not (-18.5 <= west < east <= 4.5 and 27.5 <= south < north <= 44.0):
        raise ValueError("bbox must be a non-empty local area within Spain's geographic bounds")
    return west, south, east, north


def _fc(source_id: str, features: list[dict[str, Any]], coverage: str) -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "features": features,
        "source_id": source_id,
        "coverage_status": coverage,
    }


def _source(
    source_id: str,
    title: str,
    url: str,
    provider: str,
    license_name: str | None,
    attribution: str,
    bbox: tuple[float, float, float, float],
    *,
    status: str = "unavailable",
    notes: str = "",
) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "title": title,
        "url": url,
        "provider": provider,
        "retrieved_at": None,
        "as_of": None,
        "license": license_name,
        "attribution": attribution,
        "sha256": None,
        "coverage": f"CRS84 query bbox {','.join(map(str, bbox))}",
        "status": status,
        "notes": notes,
    }


class _Client:
    def __init__(
        self,
        cache_dir: str | Path | None,
        timeout: float,
        session: Any | None,
        cache_max_age_hours: float = 24,
    ) -> None:
        if timeout <= 0 or cache_max_age_hours < 0:
            raise ValueError("timeout must be positive and cache age must be non-negative")
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.timeout = timeout
        self.session = session if session is not None else requests.Session()
        self.cache_age_seconds = cache_max_age_hours * 3600
        self.receipts: list[dict[str, Any]] = []

    def get(self, url: str, params: dict[str, Any]) -> bytes:
        key = hashlib.sha256(json.dumps([url, params], sort_keys=True).encode("utf-8")).hexdigest()
        target = self.cache_dir / f"{key}.response" if self.cache_dir is not None else None
        receipt_path = target.with_suffix(".json") if target is not None else None
        if target is not None and receipt_path is not None and target.exists():
            try:
                receipt = json.loads(receipt_path.read_text())
                retrieved_at = datetime.fromisoformat(receipt["retrieved_at"])
                age = (datetime.now(UTC) - retrieved_at).total_seconds()
                data = target.read_bytes()
                if (
                    0 <= age < self.cache_age_seconds
                    and len(data) <= _MAX_RESPONSE_BYTES
                    and hashlib.sha256(data).hexdigest() == receipt["sha256"]
                ):
                    self.receipts.append(receipt)
                    return data
            except (OSError, ValueError, KeyError, TypeError):
                pass
        response = self.session.get(
            url,
            params=params,
            timeout=self.timeout,
            headers={"User-Agent": "datacenter-simulator/Spain-site-screening", "Accept": "*/*"},
        )
        response.raise_for_status()
        data = response.content
        if len(data) > _MAX_RESPONSE_BYTES:
            raise LandSourceError("Source response exceeds the bounded download limit")
        content_type = response.headers.get("Content-Type", "").lower()
        if "text/html" in content_type or data.lstrip().lower().startswith(b"<!doctype html"):
            raise LandSourceError("Source returned an HTML page instead of geospatial data")
        if not data.strip():
            raise LandSourceError("Source returned an empty response")
        receipt = {
            "url": getattr(response, "url", url),
            "request_params": params,
            "retrieved_at": _now(),
            "content_type": content_type,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        if target is not None and receipt_path is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            receipt_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        self.receipts.append(receipt)
        return data


def _provenance(source: dict[str, Any], receipts: list[dict[str, Any]]) -> None:
    if receipts:
        source["retrieved_at"] = max(x["retrieved_at"] for x in receipts)
        # A multi-request source hashes the ordered response hashes; receipts retain originals.
        source["sha256"] = hashlib.sha256(
            "\n".join(x["sha256"] for x in receipts).encode("ascii")
        ).hexdigest()


def _polygons(geometry: Any) -> Any:
    """Repair polygon topology, retaining only actual area components."""
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if isinstance(geometry, (Polygon, MultiPolygon)):
        return geometry
    found = []
    for child in getattr(geometry, "geoms", []):
        polygon = _polygons(child)
        if isinstance(polygon, Polygon) and not polygon.is_empty:
            found.append(polygon)
        elif isinstance(polygon, MultiPolygon):
            found.extend(polygon.geoms)
    return MultiPolygon(found)


def _valid_geometry(geometry: Any) -> Any:
    if geometry.is_empty:
        raise LandSourceError("Empty geometry")
    bounds = geometry.bounds
    if not all(math.isfinite(x) for x in bounds):
        raise LandSourceError("Non-finite geometry")
    if not (-180 <= bounds[0] <= bounds[2] <= 180 and -90 <= bounds[1] <= bounds[3] <= 90):
        raise LandSourceError("Geometry is outside longitude/latitude bounds; check source CRS")
    return geometry


def _crs(value: str) -> CRS:
    if value.upper() in {"EPSG::4326", "EPSG::4258"}:
        value = value.replace("::", ":")
    elif value.startswith("EPSG::"):
        value = value.replace("::", ":")
    try:
        return CRS.from_user_input(value)
    except Exception as exc:
        raise LandSourceError(f"Unsupported or missing geometry CRS: {value}") from exc


def _number(value: Any) -> int | None:
    try:
        parsed = int(value)
        return parsed if parsed >= 0 else None
    except (ValueError, TypeError):
        return None


def parse_cadastral_gml(data: bytes | str) -> dict[str, Any]:
    """Parse CP GML, including holes, multipart geometry and authoritative axis order.

    GML EPSG:4326 uses latitude then longitude. Projected ETRS89/UTM uses eastings
    then northings. We reorder source axes once, then always use ``always_xy``.
    This function deliberately does not interpret cadastral labels as land use.
    """
    raw_hash = hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()
    try:
        root = ElementTree.fromstring(data)
    except Exception as exc:
        raise LandSourceError(f"Invalid or unsafe cadastral XML: {exc}") from exc
    if root.tag.rsplit("}", 1)[-1] != "FeatureCollection":
        detail = " ".join(root.itertext()).strip()[:250]
        raise LandSourceError(f"Cadastral service did not return features: {detail}")
    features, warnings = [], []
    for parcel in root.findall(".//{*}CadastralParcel"):
        reference = parcel.findtext("{*}nationalCadastralReference")
        if not reference:
            warnings.append("Skipped a cadastral parcel without its national reference")
            continue
        try:
            container = parcel.find("{*}geometry")
            if container is None:
                raise LandSourceError("Missing geometry")
            srs_nodes = [x for x in container.iter() if x.get("srsName")]
            if not srs_nodes:
                raise LandSourceError("Missing declared CRS")
            source_crs = _crs(srs_nodes[0].get("srsName", ""))
            swap_axes = bool(source_crs.axis_info and source_crs.axis_info[0].direction == "north")
            converter = Transformer.from_crs(source_crs, _CRS84, always_xy=True)

            def ring(node: Any, swap: bool = swap_axes) -> list[tuple[float, float]]:
                if node is None:
                    raise LandSourceError("Missing polygon ring")
                pos_list = node.find(".//{*}posList")
                if pos_list is None or not pos_list.text:
                    raise LandSourceError("Missing GML posList")
                dimension = int(pos_list.get("srsDimension", "2"))
                numbers = [float(x) for x in pos_list.text.split()]
                if dimension < 2 or len(numbers) % dimension:
                    raise LandSourceError("Invalid GML coordinate dimensions")
                points = [(numbers[i], numbers[i + 1]) for i in range(0, len(numbers), dimension)]
                if swap:
                    points = [(y, x) for x, y in points]
                if len(points) < 4:
                    raise LandSourceError("Incomplete polygon ring")
                return points

            polygons = []
            patches = container.findall(".//{*}PolygonPatch")
            if not patches:
                patches = container.findall(".//{*}Polygon")
            for patch in patches:
                exterior = ring(patch.find("{*}exterior"))
                holes = [ring(x) for x in patch.findall("{*}interior")]
                polygons.append(Polygon(exterior, holes))
            if not polygons:
                raise LandSourceError("No polygon surfaces")
            geometry = transform(converter.transform, MultiPolygon(polygons))
            was_valid = geometry.is_valid
            geometry = _valid_geometry(_polygons(geometry))
            if not was_valid:
                warnings.append(
                    f"Repaired invalid cadastral geometry {reference}; needs review; "
                    f"response SHA256 {raw_hash}"
                )
            area_text = parcel.findtext("{*}areaValue")
            area = float(area_text) if area_text else None
            if area is not None and (not math.isfinite(area) or area < 0):
                area = None
            features.append(
                {
                    "type": "Feature",
                    "id": reference,
                    "geometry": mapping(geometry),
                    "properties": {
                        "parcel_id": reference,
                        "cadastral_ref": reference,
                        "name": f"Cadastral parcel {reference}",
                        "declared_area_m2": area,
                        "zoning_status": "unknown",
                        "zoning_source": None,
                        "availability_status": "unknown",
                        "price_eur_m2": None,
                        "price_as_of": None,
                        "cadastral_label": parcel.findtext("{*}label"),
                        "source_lifespan_start": parcel.findtext("{*}beginLifespanVersion"),
                        "geometry_repaired": not was_valid,
                        "geometry_review_required": not was_valid,
                        "source_response_sha256": raw_hash,
                    },
                }
            )
        except Exception as exc:
            warnings.append(f"Skipped invalid parcel {reference}: {exc}")
    return {
        "type": "FeatureCollection",
        "features": features,
        "numberMatched": _number(root.get("numberMatched")),
        "numberReturned": _number(root.get("numberReturned")),
        "timeStamp": root.get("timeStamp"),
        "warnings": warnings,
    }


def _cadastre_tiles(
    bbox: tuple[float, float, float, float],
    max_tiles: int,
) -> tuple[int, list[tuple[float, float, float, float]]]:
    west, south, east, north = bbox
    longitude, latitude = (west + east) / 2, (south + north) / 2
    zone = int((longitude + 180) // 6) + 1
    # Catastro advertises WGS84/UTM 27N and 28N for the Canary Islands.
    epsg = (32600 if latitude < 32 else 25800) + zone
    converter = Transformer.from_crs(_CRS84, f"EPSG:{epsg}", always_xy=True)
    xmin, ymin, xmax, ymax = converter.transform_bounds(west, south, east, north, densify_pts=21)
    columns, rows = math.ceil((xmax - xmin) / 900), math.ceil((ymax - ymin) / 900)
    if columns * rows > max_tiles:
        raise ValueError(f"Query needs {columns * rows} cadastral tiles; limit is {max_tiles}")
    dx, dy = (xmax - xmin) / columns, (ymax - ymin) / rows
    return epsg, [
        (xmin + x * dx, ymin + y * dy, xmin + (x + 1) * dx, ymin + (y + 1) * dy)
        for x in range(columns)
        for y in range(rows)
    ]


def fetch_cadastral_parcels(
    bbox: tuple[float, float, float, float],
    *,
    cache_dir: str | Path | None = None,
    max_features: int = 5000,
    max_tiles: int = 64,
    timeout: float = 30,
    session: Any | None = None,
    cache_max_age_hours: float = 24,
) -> LandDataset:
    """Fetch bounded parcel geometry; tile instead of inventing unsupported paging."""
    bbox = _bbox(bbox)
    if max_features < 1 or max_tiles < 1:
        raise ValueError("feature and tile limits must be positive")
    epsg, tiles = _cadastre_tiles(bbox, max_tiles)
    source = _source(
        "es_catastro_cp",
        "Catastro INSPIRE cadastral parcels",
        CADASTRE_URL,
        "Dirección General del Catastro",
        CADASTRE_LICENSE,
        "Fuente: Dirección General del Catastro",
        bbox,
        notes=(
            "Original cadastral information must not be redistributed untransformed. "
            "Coverage excludes Basque Country and Navarra. Public geometry and declared area "
            "do not establish ownership, zoning, availability or buildable area. "
            "Cadastral zoning is an indexing system, not municipal planning permission."
        ),
    )
    client = _Client(cache_dir, timeout, session, cache_max_age_hours)
    features: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    complete, successful = True, 0
    query_area = box(*bbox)
    for tile in tiles:
        try:
            raw = client.get(
                CADASTRE_URL,
                {
                    "service": "wfs",
                    "version": "2.0.0",
                    "request": "getfeature",
                    "Typenames": "cp.cadastralparcel",
                    "SRSname": f"EPSG::{epsg}",
                    "bbox": ",".join(f"{coordinate:.3f}" for coordinate in tile),
                },
            )
            parsed = parse_cadastral_gml(raw)
            successful += 1
            warnings.extend(parsed["warnings"])
            returned = parsed["numberReturned"]
            matched = parsed["numberMatched"]
            if (
                returned is None
                or matched is None
                or matched != returned
                or returned >= 5000
                or returned != len(parsed["features"])
            ):
                complete = False
                warnings.append(
                    "Cadastral tile retrieval is incomplete or inconsistent: "
                    f"matched={matched}, reported_returned={returned}, "
                    f"parsed={len(parsed['features'])}; "
                    f"response SHA256 {hashlib.sha256(raw).hexdigest()}"
                )
            for feature in parsed["features"]:
                if shape(feature["geometry"]).intersects(query_area):
                    features[feature["id"]] = feature
            if len(features) > max_features:
                complete = False
                features = dict(list(features.items())[:max_features])
                warnings.append("Cadastral query reached the configured feature limit")
                break
        except (requests.RequestException, OSError, LandSourceError, ValueError) as exc:
            complete = False
            warnings.append(f"Cadastral tile unavailable: {exc}")
    status = "complete_for_query" if complete else ("partial" if successful else "unknown")
    if not features:
        # Empty parcels may be an unserved cadastral jurisdiction, sea or an incomplete service.
        status = "unknown"
        warnings.append(
            "No cadastral parcels returned; jurisdiction and coverage remain unverified"
        )
    source["status"] = (
        "available" if complete and features else ("partial" if features else "unavailable")
    )
    _provenance(source, client.receipts)
    layer = _fc(source["source_id"], list(features.values()), status)
    layer["query_bbox"] = list(bbox)
    return LandDataset({"parcels": layer}, [source], warnings)


def normalize_geojson(
    data: dict[str, Any],
    *,
    default_crs: str = "OGC:CRS84",
    polygon_only: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Normalize RFC7946 XY geometry, or explicitly declared projected GeoJSON."""
    if data.get("type") != "FeatureCollection" or not isinstance(data.get("features"), list):
        raise LandSourceError("Source did not return a GeoJSON FeatureCollection")
    declared = data.get("crs")
    if declared and declared.get("type") != "name":
        raise LandSourceError("Unsupported GeoJSON CRS declaration")
    crs_name = declared.get("properties", {}).get("name") if declared else default_crs
    source_crs = _crs(crs_name or default_crs)
    converter = Transformer.from_crs(source_crs, _CRS84, always_xy=True)
    features, warnings = [], []
    for index, feature in enumerate(data["features"]):
        try:
            geometry = transform(converter.transform, shape(feature["geometry"]))
            was_valid = geometry.is_valid
            if polygon_only:
                geometry = _polygons(geometry)
            elif not geometry.is_valid:
                geometry = make_valid(geometry)
            geometry = _valid_geometry(geometry)
            feature_id = feature.get("id")
            if feature_id is None:
                feature_id = hashlib.sha256(
                    json.dumps(
                        [mapping(geometry), feature.get("properties")],
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
            features.append(
                {
                    "type": "Feature",
                    "id": str(feature_id),
                    "geometry": mapping(geometry),
                    "properties": {
                        **(feature.get("properties") or {}),
                        "geometry_repaired": not was_valid,
                        "geometry_review_required": not was_valid,
                    },
                }
            )
            if not was_valid:
                warnings.append(f"Repaired invalid source geometry {feature_id}; needs review")
        except Exception as exc:
            warnings.append(f"Skipped invalid source feature {index}: {exc}")
    return features, warnings


def fetch_wfs_geojson(
    bbox: tuple[float, float, float, float],
    *,
    endpoint: str,
    typename: str,
    layer_key: str,
    source_id: str,
    title: str,
    provider: str,
    license_name: str | None,
    attribution: str,
    cache_dir: str | Path | None = None,
    max_features: int = 5000,
    page_size: int = 100,
    timeout: float = 30,
    session: Any | None = None,
    cache_max_age_hours: float = 24,
    polygon_only: bool = True,
    output_crs: str = "EPSG:3857",
) -> LandDataset:
    """Page a bounded WFS2 GeoJSON query, detecting ignored offsets and lost rows."""
    bbox = _bbox(bbox)
    if max_features < 1 or page_size < 1:
        raise ValueError("feature and page limits must be positive")
    source = _source(source_id, title, endpoint, provider, license_name, attribution, bbox)
    client = _Client(cache_dir, timeout, session, cache_max_age_hours)
    features: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    complete, successful, offset = False, False, 0
    invalid = False
    expected_matched = None
    query_area = box(*bbox)
    while offset < max_features:
        try:
            count = min(page_size, max_features - offset)
            params: dict[str, Any] = {
                "service": "WFS",
                "version": "2.0.0",
                "request": "GetFeature",
                # MITECO rounds GeoJSON to four decimal places in the output CRS.
                # A metre-based response avoids rounding coordinates to ~10 m in degrees.
                "typeNames": typename,
                "srsName": output_crs,
                "bbox": ",".join(map(str, bbox)) + ",EPSG:4326",
                "outputFormat": "application/json",
                "count": count,
            }
            if offset:
                params["startIndex"] = offset
            raw = client.get(endpoint, params)
            data = json.loads(raw)
            parsed, page_warnings = normalize_geojson(data, polygon_only=polygon_only)
            raw_hash = hashlib.sha256(raw).hexdigest()
            warnings.extend(f"{warning}; response SHA256 {raw_hash}" for warning in page_warnings)
            for feature in parsed:
                feature["properties"]["source_response_sha256"] = raw_hash
            successful = True
            received = len(data["features"])
            if received > count:
                warnings.append("WFS ignored the requested page size; retrieval is incomplete")
                invalid = True
                parsed = parsed[:count]
            if len(parsed) != received:
                invalid = True
            matched = _number(data.get("numberMatched", data.get("totalFeatures")))
            if expected_matched is not None and matched != expected_matched:
                invalid = True
                warnings.append("WFS matched count changed while paging; refresh the query")
            if matched is not None:
                expected_matched = matched
            new_ids = 0
            for feature in parsed:
                geometry = shape(feature["geometry"])
                # WFS BBOX is an envelope filter. A valid long river polygon can
                # have an overlapping envelope without intersecting the AOI itself.
                if not geometry.envelope.intersects(query_area):
                    invalid = True
                    warnings.append(
                        "WFS returned geometry outside the query; check CRS and filtering"
                    )
                    continue
                if feature["id"] not in features:
                    new_ids += 1
                features[feature["id"]] = feature
            offset += received
            if matched is not None and offset >= matched:
                complete = not invalid and offset == matched and len(features) == matched
                if not complete:
                    warnings.append("WFS returned duplicate, missing or invalid matched features")
                break
            if received == 0:
                complete = not invalid and (matched is None or offset == matched)
                if not complete:
                    warnings.append("WFS ended before its reported matched feature count")
                break
            if new_ids == 0:
                warnings.append("WFS pagination repeated a page; remaining coverage is unknown")
                break
            if received < count and matched is None:
                # Without a total or an empty follow-up, a short page can be a server cap.
                continue
        except (requests.RequestException, OSError, ValueError, LandSourceError) as exc:
            warnings.append(f"{title} unavailable: {exc}")
            break
    if not complete and offset >= max_features:
        warnings.append(f"{title} reached its {max_features}-feature retrieval limit")
    status = "complete_for_query" if complete else ("partial" if successful else "unknown")
    source["status"] = "available" if complete else ("partial" if successful else "unavailable")
    source["notes"] = (
        f"Layer {typename}. Retrieval completeness does not establish survey coverage. "
        "Consult feature-level study dates; download time is not the study date. "
        f"Requested {output_crs} to preserve source precision, normalized to CRS84."
    )
    _provenance(source, client.receipts)
    layer = _fc(source_id, list(features.values())[:max_features], status)
    layer["query_bbox"] = list(bbox)
    return LandDataset({layer_key: layer}, [source], warnings)


def fetch_spain_land(
    bbox: tuple[float, float, float, float] = DEFAULT_PILOT_BBOX,
    *,
    cache_dir: str | Path | None = None,
    include_environment: bool = True,
    max_features: int = 5000,
    timeout: float = 30,
    session: Any | None = None,
    cache_max_age_hours: float = 24,
) -> LandDataset:
    """Fetch parcels plus official fluvial flood and Natura2000 layers for a local AOI.

    No ownership or availability database is inferred. Industrial inventories,
    municipal zoning, legal water capacity and diverse fibre routes require their
    own evidence. The absence of a polygon is never an environmental clearance.
    """
    bbox = _bbox(bbox)
    common: dict[str, Any] = {
        "cache_dir": cache_dir,
        "max_features": max_features,
        "timeout": timeout,
        "session": session,
        "cache_max_age_hours": cache_max_age_hours,
    }
    result = fetch_cadastral_parcels(bbox, **common)
    if not include_environment:
        return result
    for key, typename in FLOOD_LAYERS.items():
        result.extend(
            fetch_wfs_geojson(
                bbox,
                endpoint=FLOOD_URL,
                typename=typename,
                layer_key=key,
                source_id=f"es_snczi_{key}",
                title=f"SNCZI {key.replace('_', ' ')}",
                provider="MITECO",
                license_name="Free use with MITECO attribution",
                attribution=(
                    "Fuente: © Ministerio para la Transición Ecológica y el Reto Demográfico"
                ),
                **common,
            )
        )
    result.extend(
        fetch_wfs_geojson(
            bbox,
            endpoint=NATURA_URL,
            typename="RN2000:rn2000",
            layer_key="protected_natura",
            source_id="es_miteco_natura2000",
            title="MITECO Natura 2000",
            provider="MITECO / Banco de Datos de la Naturaleza",
            license_name="Free use with MITECO attribution",
            attribution=("Fuente: © Ministerio para la Transición Ecológica y el Reto Demográfico"),
            page_size=10,
            **common,
        )
    )
    # ARPSI identifies significant-risk reaches; it is not the extent of a completed survey.
    result.layers["flood_coverage"] = _fc("es_snczi_survey_coverage_unverified", [], "unknown")
    result.warnings.append(
        "No verified flood-study coverage polygon is available. An empty T10/T100/T500/ZFP "
        "intersection is unknown flood risk, not a pass. SNCZI fluvial layers do not cover "
        "every watercourse or all pluvial/coastal hazards."
    )
    result.warnings.append(
        "Parcel ownership, sale availability, price, municipal zoning, water entitlements and "
        "diverse fibre routes are unverified. A cadastral polygon is not developable land."
    )
    return result
