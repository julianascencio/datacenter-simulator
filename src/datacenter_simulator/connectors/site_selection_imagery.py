"""Bounded public STAC imagery with optional native Orbital PV integration.

Scene footprints and previews are contextual evidence, not cadastral surveys.
Pixel size, acquisition date and cloud cover remain explicit and nullable.
"""

from __future__ import annotations

import hashlib
import importlib
import ipaddress
import json
import math
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import pandas as pd
from shapely.geometry import box, mapping, shape

EARTH_SEARCH = "https://earth-search.aws.element84.com/v1"
DEFAULT_COLLECTION = "sentinel-2-c1-l2a"
PUBLIC_IMAGERY_HOSTS = frozenset(
    {
        "earth-search.aws.element84.com",
        "e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com",
        "sentinel-cogs.s3.us-west-2.amazonaws.com",
        "sentinel-s2-l2a.s3.amazonaws.com",
        "roda.sentinel-hub.com",
        "planetarycomputer.microsoft.com",
        "sentinel2l2a01.blob.core.windows.net",
        "landsateuwest.blob.core.windows.net",
    }
)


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


def _sha(data: bytes | bytearray) -> str:
    return hashlib.sha256(data).hexdigest()


def _https(url: Any, allowed_hosts: frozenset[str], *, query: bool = False) -> str:
    if not isinstance(url, str):
        raise ValueError("Imagery URL must be a string")
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if (
        parts.scheme != "https"
        or host not in allowed_hosts
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or parts.fragment
        or (parts.query and not query)
        or host in {"localhost", "localhost.localdomain"}
        or host.endswith((".local", ".internal"))
        or (address is not None and not address.is_global)
    ):
        raise ValueError("Imagery requires unsigned HTTPS URLs on explicitly approved public hosts")
    return url


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _time(value: str, *, end: bool = False) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("Imagery dates must be finite")
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    if end and len(value) == 10:
        stamp += pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return stamp


class PublicStacClient:
    """Small standard STAC transport; native Orbital PV clients can be injected.

    All retrieval is bounded and redirects are disabled. The host allowlist is
    explicit configuration, never extended using untrusted STAC links.
    """

    def __init__(
        self,
        endpoint: str = EARTH_SEARCH,
        *,
        timeout_s: float = 30,
        allowed_hosts: frozenset[str] = PUBLIC_IMAGERY_HOSTS,
    ) -> None:
        self.endpoint = _https(endpoint, allowed_hosts).rstrip("/")
        self.allowed_hosts = allowed_hosts
        self.timeout_s = timeout_s

    def _json(self, url: str, *, method: str = "GET", body: Any = None) -> dict[str, Any]:
        import requests

        _https(url, self.allowed_hosts, query=True)
        with requests.request(
            method, url, json=body, timeout=self.timeout_s, stream=True, allow_redirects=False
        ) as response:
            response.raise_for_status()
            if 300 <= response.status_code < 400:
                raise ValueError("STAC redirects require explicit review")
            data = bytearray()
            for block in response.iter_content(64 * 1024):
                data.extend(block)
                if len(data) > 16_000_000:
                    raise ValueError("STAC response exceeds 16 MB")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError("STAC response must be an object")
        return result

    def collection(self, collection_id: str) -> dict[str, Any]:
        if not collection_id or any(c in collection_id for c in "/?#"):
            raise ValueError("Invalid STAC collection identifier")
        return self._json(f"{self.endpoint}/collections/{collection_id}")

    def search(
        self,
        *,
        collections: list[str],
        bbox: list[float],
        time_min: str,
        time_max: str,
        query: dict[str, Any],
        max_items: int,
        **_: Any,
    ) -> dict[str, Any]:
        body = {
            "collections": collections,
            "bbox": bbox,
            "datetime": f"{time_min}/{time_max}",
            "query": query,
            "limit": min(max_items, 100),
            "sortby": [{"field": "properties.datetime", "direction": "desc"}],
        }
        url, method = self.endpoint + "/search", "POST"
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        more = False
        matched = None
        for _page in range(10):
            document = self._json(url, method=method, body=body if method == "POST" else None)
            if document.get("type") != "FeatureCollection":
                raise ValueError("Expected a STAC FeatureCollection")
            for feature in document.get("features", []):
                identity = str(feature.get("collection")) + ":" + str(feature.get("id"))
                if identity not in seen:
                    seen.add(identity)
                    rows.append(feature)
            matched = document.get("numberMatched", document.get("context", {}).get("matched"))
            next_link = next((x for x in document.get("links", []) if x.get("rel") == "next"), None)
            more = next_link is not None
            if len(rows) >= max_items or next_link is None:
                break
            url = _https(next_link["href"], self.allowed_hosts, query=True)
            method = str(next_link.get("method", "GET")).upper()
            if method not in {"GET", "POST"}:
                raise ValueError("Unsupported STAC pagination method")
            if method == "POST":
                update = next_link.get("body", {})
                body = {**body, **update} if next_link.get("merge") else update
        return {
            "type": "FeatureCollection",
            "features": rows[:max_items],
            "context": {
                "matched": matched,
                "limit_reached": more or len(rows) > max_items,
                "returned": min(len(rows), max_items),
            },
        }


def create_orbital_stac_client(
    checkout: str | Path | None = None, endpoint: str = EARTH_SEARCH
) -> Any:
    """Load the inspected Orbital PV StacConnector API without copying its code.

    Install the authorized Orbital PV workspace and its dependencies first.
    Its native current package requires Python 3.13; public STAC and cache replay
    remain usable on the simulator's Python 3.11+ runtime.
    """
    if sys.version_info < (3, 13):
        raise ImportError("Native Orbital PV requires Python >=3.13; use PublicStacClient on 3.11+")
    source = (
        Path(checkout).resolve() / "packages/space-pv-connectors/src"
        if checkout is not None
        else None
    )
    if source is not None and not source.is_dir():
        raise FileNotFoundError(source)
    loaded = sys.modules.get("space_pv_connectors")
    if source is not None and loaded is not None:
        if not Path(loaded.__file__).resolve().is_relative_to(source):
            raise ImportError(
                "Another Orbital PV checkout is already imported; use a fresh process"
            )
    if source is not None:
        sys.path.insert(0, str(source))
    try:
        module = importlib.import_module("space_pv_connectors.stac")
        return module.StacConnector(endpoint=endpoint)
    finally:
        if source is not None:
            sys.path.remove(str(source))


def normalise_stac_scenes(
    document: dict[str, Any],
    *,
    bbox: list[float],
    start: str,
    end: str,
    collection: str = DEFAULT_COLLECTION,
    collection_metadata: dict[str, Any] | None = None,
    max_cloud_cover_pct: float = 20,
    geometry: dict[str, Any] | None = None,
    allowed_hosts: frozenset[str] = PUBLIC_IMAGERY_HOSTS,
) -> dict[str, Any]:
    """Validate acquisitions and exact footprints; unknown cloud cover cannot pass a cap."""
    if len(bbox) != 4 or any(_number(v) is None for v in bbox):
        raise ValueError("bbox requires four finite WGS84 coordinates")
    west, south, east, north = bbox
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("bbox requires west < east and south < north")
    if _number(max_cloud_cover_pct) is None or not 0 <= max_cloud_cover_pct <= 100:
        raise ValueError("Cloud-cover cap must be in [0, 100]")
    area = shape(geometry) if geometry is not None else box(*bbox)
    if not area.is_valid or area.is_empty or not box(*bbox).covers(area):
        raise ValueError("Candidate geometry must be valid and contained by the search bounds")
    first, last = _time(start), _time(end, end=True)
    if first > last:
        raise ValueError("Imagery period is reversed")
    if document.get("type") != "FeatureCollection" or not isinstance(
        document.get("features"), list
    ):
        raise ValueError("Expected a STAC FeatureCollection")
    metadata = collection_metadata or {}
    features: list[dict[str, Any]] = []
    exclusions: dict[str, int] = {}
    seen: set[str] = set()
    for item in document["features"]:
        reason = None
        properties = item.get("properties") or {}
        identity = item.get("id")
        try:
            footprint = shape(item.get("geometry"))
            stamp = _time(properties.get("datetime", ""))
            if not isinstance(identity, str) or not identity:
                reason = "missing_identity"
            elif item.get("collection") != collection:
                reason = "wrong_collection"
            elif (
                not footprint.is_valid
                or footprint.is_empty
                or footprint.geom_type not in {"Polygon", "MultiPolygon"}
                or not box(-180, -90, 180, 90).covers(footprint)
            ):
                reason = "invalid_footprint"
            elif not footprint.intersects(area):
                reason = "no_footprint_intersection"
            elif not first <= stamp <= last:
                reason = "outside_period"
        except (ValueError, TypeError, AttributeError):
            reason = "invalid_scene_metadata"
        cloud = _number(properties.get("eo:cloud_cover"))
        if reason is None and (cloud is None or not 0 <= cloud <= max_cloud_cover_pct):
            reason = "unknown_or_excessive_cloud_cover"
        if reason is not None:
            exclusions[reason] = exclusions.get(reason, 0) + 1
            continue
        if identity in seen:
            continue
        seen.add(identity)
        assets = item.get("assets") or {}

        def href(name: str, scene_assets: dict[str, Any] = assets) -> str | None:
            value = scene_assets.get(name, {}).get("href")
            try:
                return _https(value, allowed_hosts) if value else None
            except ValueError:
                return None

        visual = assets.get("visual", {})
        gsd = _number(visual.get("gsd", properties.get("gsd")))
        if gsd is None:
            resolutions = [
                _number(b.get("spatial_resolution")) for b in visual.get("raster:bands", [])
            ]
            if resolutions and all(v is not None and v > 0 for v in resolutions):
                gsd = max(v for v in resolutions if v is not None)
        source_id = f"imagery:{collection}:{identity}"
        features.append(
            {
                "type": "Feature",
                "id": source_id,
                "geometry": mapping(footprint),
                "properties": {
                    "scene_id": identity,
                    "collection": collection,
                    "datetime": stamp.isoformat(),
                    "cloud_cover_pct": cloud,
                    "thumbnail_url": href("thumbnail") or href("rendered_preview"),
                    "visual_asset_url": href("visual"),
                    "gsd_m": gsd if gsd and gsd > 0 else None,
                    "provider": "Element 84 Earth Search"
                    if collection.startswith("sentinel-2")
                    else metadata.get("title", "STAC provider"),
                    "license": properties.get("license", metadata.get("license", "unknown")),
                    "source_id": source_id,
                    "resolution_note": "Reported native/asset sampling; thumbnails may be coarser.",
                    "cloud_cover_scope": "Whole scene; local cloud-free coverage is unverified.",
                },
            }
        )
    return {
        "type": "FeatureCollection",
        "features": features,
        "metadata": {
            "bbox": bbox,
            "period_start": first.isoformat(),
            "period_end": last.isoformat(),
            "max_cloud_cover_pct": max_cloud_cover_pct,
            "returned": len(features),
            "examined": len(document["features"]),
            "excluded": exclusions,
            "provider_context": document.get("context", {}),
            "complete": not document.get("context", {}).get("limit_reached", True),
            "license": metadata.get("license", "unknown"),
            "notes": "Context imagery; no cadastral, zoning or ownership determination.",
        },
    }


def search_site_imagery(
    bbox: list[float],
    start: str,
    end: str,
    *,
    checkout: str | Path | None = None,
    client: Any = None,
    cache_path: str | Path | None = None,
    refresh: bool = False,
    offline: bool = False,
    max_cloud_cover_pct: float = 20,
    max_items: int = 20,
    geometry: dict[str, Any] | None = None,
    collection: str = DEFAULT_COLLECTION,
    endpoint: str = EARTH_SEARCH,
    allowed_hosts: frozenset[str] = PUBLIC_IMAGERY_HOSTS,
) -> dict[str, Any]:
    """Find real scenes through native Orbital PV, public STAC or verified offline replay."""
    if type(max_items) is not int or not 1 <= max_items <= 500:
        raise ValueError("max_items must be between 1 and 500")
    # Validate the query before a request or cache access.
    normalise_stac_scenes(
        {"type": "FeatureCollection", "features": []},
        bbox=bbox,
        start=start,
        end=end,
        max_cloud_cover_pct=max_cloud_cover_pct,
        geometry=geometry,
    )
    endpoint = _https(endpoint, allowed_hosts)
    query = {
        "bbox": bbox,
        "start": start,
        "end": end,
        "max_items": max_items,
        "max_cloud_cover_pct": max_cloud_cover_pct,
        "collection": collection,
        "endpoint": endpoint,
        "geometry": geometry,
    }
    path = Path(cache_path) if cache_path is not None else None
    sidecar = path.with_suffix(path.suffix + ".manifest.json") if path is not None else None
    if path is not None and sidecar is not None and path.exists() and not refresh:
        manifest = json.loads(sidecar.read_text())
        data = path.read_bytes()
        if manifest.get("query") != query or manifest.get("sha256") != _sha(data):
            raise ValueError("STAC cache query or checksum mismatch")
        payload = json.loads(data)
    else:
        if offline:
            raise FileNotFoundError("No verified STAC cache for this search")
        with _native_httpx_errors("Satellite imagery service request failed"):
            own_client = client is None
            if client is None:
                client = (
                    create_orbital_stac_client(checkout, endpoint)
                    if checkout is not None
                    else PublicStacClient(endpoint, allowed_hosts=allowed_hosts)
                )
            try:
                metadata = client.collection(collection)
                document = client.search(
                    collections=[collection],
                    bbox=bbox,
                    time_min=_time(start).isoformat(),
                    time_max=_time(end, end=True).isoformat(),
                    query={"eo:cloud_cover": {"lte": max_cloud_cover_pct}},
                    max_items=max_items,
                    sortby=[{"field": "properties.datetime", "direction": "desc"}],
                )
                payload = {
                    "document": document,
                    "collection_metadata": metadata,
                    "retrieved_at": datetime.now(UTC).isoformat(),
                    "adapter": type(client).__module__ + "." + type(client).__name__,
                }
            finally:
                if own_client and hasattr(client, "close"):
                    client.close()
        if path is not None and sidecar is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = (json.dumps(payload, indent=2, default=str) + "\n").encode()
            path.write_bytes(data)
            sidecar.write_text(json.dumps({"query": query, "sha256": _sha(data)}, indent=2) + "\n")
    result = normalise_stac_scenes(
        payload["document"],
        bbox=bbox,
        start=start,
        end=end,
        collection=collection,
        collection_metadata=payload["collection_metadata"],
        max_cloud_cover_pct=max_cloud_cover_pct,
        geometry=geometry,
        allowed_hosts=allowed_hosts,
    )
    result["metadata"].update(
        {
            "retrieved_at": payload["retrieved_at"],
            "adapter": payload["adapter"],
            "query": query,
            "source_url": endpoint,
        }
    )
    result["sources"] = [
        {
            "source_id": feature["properties"]["source_id"],
            "title": "Sentinel-2 scene " + feature["properties"]["scene_id"],
            "provider": feature["properties"]["provider"],
            "url": endpoint.rstrip("/")
            + "/collections/"
            + quote(collection, safe="")
            + "/items/"
            + quote(feature["properties"]["scene_id"], safe=""),
            "retrieved_at": payload["retrieved_at"],
            "as_of": feature["properties"]["datetime"][:10],
            "license": feature["properties"]["license"],
            "attribution": "Copernicus Sentinel data; Element 84 Earth Search",
            "status": "retrieved",
            "coverage": "Scene footprint; local cloud-free pixels are unverified",
            "notes": "Provider sampling is distinct from thumbnail display resolution.",
        }
        for feature in result["features"]
    ]
    return result


def download_scene_thumbnail(
    feature: dict[str, Any],
    destination: str | Path,
    *,
    max_bytes: int = 5_000_000,
    allowed_hosts: frozenset[str] = PUBLIC_IMAGERY_HOSTS,
) -> dict[str, Any]:
    """Explicitly download a bounded public preview; never imply native pixel resolution."""
    import requests

    if type(max_bytes) is not int or not 0 < max_bytes <= 50_000_000:
        raise ValueError("Preview download limit must be in (0, 50 MB]")
    url = _https(feature["properties"].get("thumbnail_url"), allowed_hosts)
    with requests.get(url, timeout=30, stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200 or response.headers.get("Content-Type", "").split(";")[
            0
        ] not in {"image/jpeg", "image/png", "image/webp"}:
            raise ValueError("Expected a direct JPEG, PNG or WebP preview")
        data = bytearray()
        for block in response.iter_content(64 * 1024):
            data.extend(block)
            if len(data) > max_bytes:
                raise ValueError("Thumbnail exceeds the explicit byte limit")
    path = Path(destination)
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    receipt = {
        "url": url,
        "sha256": _sha(data),
        "size_bytes": len(data),
        "retrieved_at": datetime.now(UTC).isoformat(),
        "scene_id": feature["properties"]["scene_id"],
        "asset_kind": "thumbnail",
    }
    path.with_suffix(path.suffix + ".json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt
