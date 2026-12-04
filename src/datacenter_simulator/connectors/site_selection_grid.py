"""Spain demand-access screening from public operator/regulator publications.

CNMC's official map supplies transmission and distribution point geometry and
published demand fields. These are non-additive, informative snapshots, never
connection offers. Reporting periods are months, not precise measurement dates.
Raw downloads stay in the caller's cache; upstream redistribution terms are not
inferred from public API accessibility.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import requests

CNMC_PAGE = (
    "https://www.cnmc.es/sectores-que-regulamos/energia/"
    "supervision-del-mercado-electrico/informe-acceso-y-conexion-redes"
)
CNMC_MAP = "https://experience.arcgis.com/experience/c7dc433cb2e44d53a908a8a467523f5a"
ARCGIS_ROOT = "https://services9.arcgis.com/F9FmuOlj5xjEjPRZ/arcgis/rest/services"
TRANSMISSION_URL = f"{ARCGIS_ROOT}/Demanda_en_Transporte_v2/FeatureServer/11"
DISTRIBUTION_URL = f"{ARCGIS_ROOT}/Demanda_en_Distribucion/FeatureServer/4"
PERIOD_URL = f"{ARCGIS_ROOT}/Capacidad_Periodo/FeatureServer/10/query"
REE_PAGE = "https://www.ree.es/es/clientes/consumidor/acceso-conexion/conoce-la-capacidad-de-acceso"
WITHDRAWN_ON = "2026-11-26"
Category = Literal["cep_cad1", "cep_cad2", "non_cep"]
CAPACITY_FIELDS = {
    "cep_cad1": "CAP_DEMANDA_CEP_CAD1",
    "cep_cad2": "CAP_DEMANDA_CEP_CAD2",
    "non_cep": "CAP_DEMANDA_NOCEP",
}


@dataclass
class GridDataset:
    """Normalized rows, source ledger and qualification warnings."""

    records: pd.DataFrame
    sources: list[dict[str, Any]]
    warnings: list[str]


def _period(value: str) -> tuple[str, str]:
    if not re.fullmatch(r"\d{6}", value):
        raise ValueError("CNMC PERIODO must be MMYYYY")
    month, year = int(value[:2]), int(value[2:])
    anchor = date(year, month, 1)
    return anchor.strftime("%Y-%m"), anchor.isoformat()


def _number(value: Any, field: str, *, missing: bool = True) -> float:
    if value is None or value == "":
        if missing:
            return math.nan
        raise ValueError(f"missing {field}")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a numeric JSON field, not {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be finite and nonnegative")
    return number


def _key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).upper().split())


def _validity(kind: str, anchor: str, evaluated_on: str) -> tuple[str, str | None]:
    # This explicit historical rule remains true after the temporary suspension
    # ends: neither a new reporting month nor the scheduled restart proves that
    # the operator published verified replacement H2030 capacity calculations.
    if kind == "transmission" and evaluated_on >= WITHDRAWN_ON:
        if anchor < WITHDRAWN_ON:
            return "withdrawn_historical", WITHDRAWN_ON
        return "unverified_planning_basis", None
    return "published_informative", None


def parse_cnmc_demand(
    payload: dict[str, Any],
    *,
    kind: Literal["transmission", "distribution"],
    reporting_period: str,
    transmission_category: Category = "cep_cad2",
    evaluated_on: str | None = None,
    source_id: str | None = None,
) -> pd.DataFrame:
    """Decode the verified CNMC schema, preserving unavailable values as NaN.

    ``as_of`` is the first day of the reported month for conservative age checks;
    ``date_precision='month'`` records that no exact observation day was supplied.
    Queue values describe the published admitted/not-evaluated field, not proof
    of no competing requests today. All original attributes remain available.
    """
    if kind not in {"transmission", "distribution"}:
        raise ValueError("kind must identify a demand transmission/distribution layer")
    if transmission_category not in CAPACITY_FIELDS:
        raise ValueError("unsupported transmission demand category")
    evaluated_on = evaluated_on or datetime.now(UTC).date().isoformat()
    date.fromisoformat(evaluated_on)
    month, anchor = _period(reporting_period)
    if "error" in payload:
        raise ValueError(f"ArcGIS returned an error: {payload['error']}")
    if payload.get("exceededTransferLimit"):
        raise ValueError("partial ArcGIS payload: retrieve all pages before parsing")
    spatial = payload.get("spatialReference", {})
    if spatial.get("latestWkid", spatial.get("wkid")) != 4326:
        raise ValueError("CNMC payload must explicitly use WGS84 EPSG:4326")
    features = payload.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError("CNMC payload requires a nonempty features list")
    field = CAPACITY_FIELDS[transmission_category] if kind == "transmission" else "CAP_DISPONIBLE"
    required = {"OBJECTID", "GESTOR_RED", "SUBESTACION", "NIVEL_TENSION", field}
    source_id = source_id or f"cnmc-demand-{kind}-{month}"
    status, withdrawal = _validity(kind, anchor, evaluated_on)
    rows: list[dict[str, Any]] = []
    object_ids: set[int] = set()
    for feature in features:
        if not isinstance(feature, dict) or not isinstance(feature.get("attributes"), dict):
            raise ValueError("CNMC features require attribute objects")
        attrs = feature.get("attributes", {})
        if not required <= attrs.keys():
            raise ValueError(
                f"unsupported CNMC {kind} schema; missing {sorted(required - attrs.keys())}"
            )
        oid = attrs["OBJECTID"]
        if type(oid) is not int or oid in object_ids:
            raise ValueError("CNMC OBJECTID must be a unique integer within a snapshot")
        object_ids.add(oid)
        name, operator = attrs["SUBESTACION"], attrs["GESTOR_RED"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(operator, str)
            or not operator.strip()
        ):
            raise ValueError("CNMC node and operator names must be nonempty strings")
        voltage = _number(attrs["NIVEL_TENSION"], "NIVEL_TENSION", missing=False)
        if voltage <= 0:
            raise ValueError("NIVEL_TENSION must be greater than zero")
        geometry = feature.get("geometry") or {}
        if not isinstance(geometry, dict):
            raise ValueError("CNMC geometry must be an object or null")
        lon, lat = geometry.get("x"), geometry.get("y")
        good_geometry = (
            isinstance(lon, (int, float))
            and not isinstance(lon, bool)
            and isinstance(lat, (int, float))
            and not isinstance(lat, bool)
            and math.isfinite(lon)
            and math.isfinite(lat)
            and -180 <= lon <= 180
            and -90 <= lat <= 90
            and (lon, lat) != (0, 0)
        )
        reserved = attrs.get("CAP_COMPROMETIDA")
        if reserved not in (0, 1, None):
            raise ValueError("CAP_COMPROMETIDA is a 0/1 reserved-node flag, not MW")
        row = dict(attrs)
        row.update(
            node_id=f"cnmc:{kind}:{reporting_period}:{operator}:{oid}",
            node_key=f"{operator}|{_key(name)}|{voltage:g}",
            name=name,
            operator=operator,
            operator_name=attrs.get("DESCRIPCION"),
            voltage_kv=voltage,
            demand_capacity_mw=_number(attrs[field], field),
            queued_demand_mw=_number(attrs.get("CAP_ADMITIDA_NO_EVALUADA"), "queue"),
            capacity_basis="demand",
            capacity_category=transmission_category if kind == "transmission" else "distribution",
            capacity_field=field,
            as_of=anchor,
            reporting_period=month,
            date_precision="month",
            latitude=float(lat) if good_geometry and lat is not None else math.nan,
            longitude=float(lon) if good_geometry and lon is not None else math.nan,
            coordinate_source=source_id if good_geometry else None,
            coordinate_precision="published substation point; not surveyed connection route",
            coordinate_quality="published" if good_geometry else "unknown",
            source_id=source_id,
            network_level=kind,
            grid_level=kind,
            current_status=status,
            validity_status=status,
            withdrawal_date=withdrawal,
            validity_source=(
                "ree-h2030-capacity-withdrawal"
                if status in {"withdrawn_historical", "unverified_planning_basis"}
                else source_id
            ),
            planning_basis=("H2026" if kind == "transmission" and anchor < WITHDRAWN_ON else None),
            reserved_for_allocation=reserved,
            position_available_count=attrs.get("POSICIONES_LIBRES"),
            non_additive=True,
            connection_right_confirmed=False,
        )
        if kind == "transmission":
            for category, column in CAPACITY_FIELDS.items():
                row[f"demand_capacity_{category}_mw"] = _number(attrs.get(column), column)
        rows.append(row)
    return pd.DataFrame(rows)


def _json_get(
    session: requests.Session, url: str, params: dict[str, Any], timeout: float
) -> dict[str, Any]:
    response = session.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or "error" in payload:
        raise ValueError(f"public ArcGIS request failed: {payload}")
    return payload


def _fetch_layer(session: requests.Session, url: str, timeout: float) -> dict[str, Any]:
    """Verify expected count and pagination; never accept a silently truncated map."""
    count_payload = _json_get(
        session, f"{url}/query", {"f": "json", "where": "1=1", "returnCountOnly": "true"}, timeout
    )
    count = count_payload.get("count")
    if type(count) is not int or count < 0 or count > 200_000:
        raise ValueError("unexpected CNMC layer count")
    all_features: list[dict[str, Any]] = []
    spatial: dict[str, Any] | None = None
    offset = 0
    while offset < count:
        payload = _json_get(
            session,
            f"{url}/query",
            {
                "f": "json",
                "where": "1=1",
                "outFields": "*",
                "outSR": 4326,
                "returnGeometry": "true",
                "orderByFields": "OBJECTID",
                "resultOffset": offset,
                "resultRecordCount": 2000,
            },
            timeout,
        )
        features = payload.get("features")
        if not isinstance(features, list) or not features:
            raise ValueError("CNMC pagination ended before the reported count")
        page_spatial = payload.get("spatialReference")
        if (
            not isinstance(page_spatial, dict)
            or page_spatial.get("latestWkid", page_spatial.get("wkid")) != 4326
        ):
            raise ValueError("CNMC response must explicitly declare EPSG:4326")
        if spatial is None:
            spatial = page_spatial
        elif page_spatial != spatial:
            raise ValueError("CNMC coordinate reference changed within pagination")
        all_features.extend(features)
        offset += len(features)
        if offset < count and not payload.get("exceededTransferLimit"):
            raise ValueError("CNMC returned fewer rows than its advertised count")
    if len(all_features) != count:
        raise ValueError("CNMC layer changed while being downloaded; retry the snapshot")
    return {"spatialReference": spatial or {"wkid": 4326}, "features": all_features}


def _verified_cache_bytes(root: Path, name: str, manifest: dict[str, Any]) -> bytes:
    receipt = manifest.get("files", {}).get(name)
    if not isinstance(receipt, dict) or not isinstance(receipt.get("sha256"), str):
        raise ValueError(f"grid cache has no retrieval receipt for {name}; refresh the snapshot")
    raw = (root / name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
        raise ValueError(f"grid cache SHA256 mismatch for {name}")
    return raw


def _cached_json(root: Path, name: str, manifest: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(_verified_cache_bytes(root, name, manifest))
    if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
        raise ValueError(f"invalid cached feature collection: {name}")
    expected = manifest["files"][name].get("feature_count")
    if type(expected) is not int or len(payload["features"]) != expected:
        raise ValueError(f"grid cache count differs from retrieval receipt for {name}")
    return payload


def _source(
    path: Path,
    source_id: str,
    title: str,
    url: str,
    as_of: str | None,
    retrieved_at: str,
    status: str,
    coverage: str,
    notes: str,
) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "title": title,
        "url": url,
        "provider": "CNMC / grid operators",
        "retrieved_at": retrieved_at,
        "as_of": as_of,
        "license": None,
        "attribution": (
            "CNMC public access-and-connection map; original data supplied by grid operators"
        ),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "coverage": coverage,
        "status": status,
        "notes": notes,
    }


def load_cnmc_demand_cache(
    cache_dir: str | Path,
    *,
    transmission_category: Category = "cep_cad2",
    evaluated_on: str | None = None,
    include_distribution: bool = True,
) -> GridDataset:
    """Replay downloaded public snapshots without a network request."""
    evaluated_on = evaluated_on or datetime.now(UTC).date().isoformat()
    root = Path(cache_dir)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1 or not isinstance(manifest.get("files"), dict):
        raise ValueError("unsupported or unhashed grid cache manifest; refresh the snapshot")
    period_payload = _cached_json(root, "cnmc_period.json", manifest)
    period_rows = period_payload.get("features", [])
    if len(period_rows) != 1:
        raise ValueError("ambiguous CNMC reporting-period table")
    period = str(period_rows[0]["attributes"]["PERIODO"])
    month, anchor = _period(period)
    frames, sources = [], []
    warnings = [
        "CNMC capacities are informative, non-additive and not connection offers.",
        "CNMC reporting dates have month precision; as_of anchors the first day "
        "for conservative age checks.",
        "Publication metadata supplies no explicit redistribution license; "
        "raw data stays in the local cache.",
        "The chosen transmission demand category must be validated against "
        "the planned electrical design.",
    ]
    layers: list[tuple[Literal["transmission", "distribution"], str]] = [
        ("transmission", TRANSMISSION_URL),
        ("distribution", DISTRIBUTION_URL),
    ]
    for kind, url in layers:
        if kind == "distribution" and not include_distribution:
            continue
        path = root / f"cnmc_{kind}.json"
        payload = _cached_json(root, path.name, manifest)
        records = parse_cnmc_demand(
            payload,
            kind=kind,
            reporting_period=period,
            transmission_category=transmission_category,
            evaluated_on=evaluated_on,
        )
        frames.append(records)
        status, _ = _validity(kind, anchor, evaluated_on)
        sources.append(
            _source(
                path,
                f"cnmc-demand-{kind}-{month}",
                f"CNMC demand access: {kind}",
                url,
                anchor,
                manifest["retrieved_at"],
                status,
                f"Spain; {len(records)} published voltage-node rows",
                "Original attributes retained. CAP_COMPROMETIDA is a reserved-node flag. "
                "Admitted/not-evaluated demand is a published snapshot, "
                "not an exhaustive live queue. "
                "OBJECTID-derived node_id is snapshot-scoped, not a persistent REE node code.",
            )
        )
    notice_path = root / "ree_notice.html"
    _verified_cache_bytes(root, notice_path.name, manifest)
    if notice_path.exists():
        sources.append(
            {
                **_source(
                    notice_path,
                    "ree-h2030-capacity-withdrawal",
                    "REE H2030 capacity withdrawal",
                    REE_PAGE,
                    WITHDRAWN_ON,
                    manifest["retrieved_at"],
                    "verified_notice",
                    "Spain transmission",
                    "Previous H2026 demand/generation capacities ceased validity "
                    "on 26 November 2026. New-capacity analysis scheduled to resume "
                    "on 27 January 2027; old values do not revive.",
                ),
                "provider": "Red Electrica",
                "attribution": "Red Electrica official demand access page",
            }
        )
    combined = pd.concat(frames, ignore_index=True)
    if combined.current_status.eq("withdrawn_historical").any():
        warnings.append(
            "REE H2026 transmission capacities were withdrawn on 2026-11-26: "
            "historical values cannot pass a current-capacity gate."
        )
    if combined.current_status.eq("unverified_planning_basis").any():
        warnings.append(
            "The transmission reporting month has advanced, but replacement H2030 "
            "capacity publication is not verified. These values cannot pass a capacity gate."
        )
    if combined.latitude.isna().any():
        warnings.append(
            f"{int(combined.latitude.isna().sum())} grid rows have unknown coordinates "
            "and cannot be spatially matched."
        )
    return GridDataset(combined, sources, warnings)


def fetch_cnmc_demand(
    cache_dir: str | Path,
    *,
    include_distribution: bool = True,
    transmission_category: Category = "cep_cad2",
    evaluated_on: str | None = None,
    timeout: float = 45,
) -> GridDataset:
    """Fetch complete national official demand layers and preserve dated provenance.

    Public read-only ArcGIS Query endpoints are linked by the CNMC's demand map.
    A before/after reporting-period check and layer counts detect partial/stale
    pagination. No access token or user account is used.
    """
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    evaluated_on = evaluated_on or datetime.now(UTC).date().isoformat()
    retrieved = datetime.now(UTC).isoformat()
    with requests.Session() as session:
        period = _json_get(
            session, PERIOD_URL, {"f": "json", "where": "1=1", "outFields": "*"}, timeout
        )
        transmission = _fetch_layer(session, TRANSMISSION_URL, timeout)
        distribution = (
            _fetch_layer(session, DISTRIBUTION_URL, timeout) if include_distribution else None
        )
        after = _json_get(
            session, PERIOD_URL, {"f": "json", "where": "1=1", "outFields": "*"}, timeout
        )
        if period.get("features") != after.get("features"):
            raise ValueError("CNMC reporting period changed during retrieval; retry")
        notice = session.get(REE_PAGE, timeout=timeout)
        notice.raise_for_status()
    receipts: dict[str, dict[str, Any]] = {}
    for name, payload in (
        ("period", period),
        ("transmission", transmission),
        ("distribution", distribution),
    ):
        if payload is not None:
            filename = f"cnmc_{name}.json"
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            (root / filename).write_bytes(raw)
            receipts[filename] = {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "feature_count": len(payload.get("features", [])),
            }
    notice_bytes = notice.text.encode("utf-8")
    (root / "ree_notice.html").write_bytes(notice_bytes)
    receipts["ree_notice.html"] = {"sha256": hashlib.sha256(notice_bytes).hexdigest()}
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "files": receipts,
                "retrieved_at": retrieved,
                "reporting_period_source": PERIOD_URL,
                "official_map": CNMC_MAP,
                "official_landing_page": CNMC_PAGE,
                "transmission_category": transmission_category,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    result = load_cnmc_demand_cache(
        root,
        transmission_category=transmission_category,
        evaluated_on=evaluated_on,
        include_distribution=include_distribution,
    )
    result.records.to_csv(root / "grid.csv", index=False)
    result.records.to_json(root / "grid.json", orient="records", force_ascii=False, indent=2)
    (root / "grid_sources.json").write_text(
        json.dumps(result.sources, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def fetch_ree_demand(cache_dir: str | Path, **kwargs: Any) -> GridDataset:
    """Retrieve REE's demand rows through the official CNMC public map.

    The operator's November 2026 XLSX/CSV URLs return 404 after withdrawal. This
    explicit regulator-source path retains geometry, demand classes and the
    withdrawal status; it never labels the old values current or mixes generation.
    """
    kwargs.setdefault("include_distribution", False)
    return fetch_cnmc_demand(cache_dir, **kwargs)


def join_grid_coordinates(records: pd.DataFrame, coordinates: pd.DataFrame) -> pd.DataFrame:
    """Join exact normalized name + voltage only when uniquely identified.

    Ambiguous names/voltage levels retain missing coordinates, including multiple
    distribution busbars at one named substation. No fuzzy/geographic guess is made.
    Existing coordinates are preserved. Coordinates require an explicit source.
    """
    required = {"name", "voltage_kv", "latitude", "longitude", "coordinate_source"}
    if not required.issubset(coordinates.columns) or not {"name", "voltage_kv"}.issubset(
        records.columns
    ):
        raise ValueError("coordinate join requires name, voltage and sourced latitude/longitude")
    result = records.copy()
    for column in ("latitude", "longitude", "coordinate_source"):
        if column not in result:
            result[column] = math.nan if column != "coordinate_source" else None

    def key_for(row: pd.Series) -> tuple[str, str, float]:
        operator = (
            str(row["operator"]) if "operator" in records and "operator" in coordinates else ""
        )
        return operator, _key(str(row["name"])), float(row["voltage_kv"])

    keys = coordinates.apply(key_for, axis=1)
    counts = keys.value_counts()
    lookup = {
        key: row
        for key, (_, row) in zip(keys, coordinates.iterrows(), strict=True)
        if counts[key] == 1
    }
    for index, row in result.iterrows():
        if pd.notna(row["latitude"]) and pd.notna(row["longitude"]):
            continue
        key = key_for(row)
        if key in lookup and pd.notna(lookup[key]["coordinate_source"]):
            point = lookup[key]
            if (
                pd.isna(point["latitude"])
                or pd.isna(point["longitude"])
                or not -90 <= point["latitude"] <= 90
                or not -180 <= point["longitude"] <= 180
                or (point["longitude"], point["latitude"]) == (0, 0)
            ):
                continue
            for column in ("latitude", "longitude", "coordinate_source"):
                result.loc[index, column] = lookup[key][column]
    return result
