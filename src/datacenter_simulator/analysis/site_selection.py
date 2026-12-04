"""Spain siting ingestion, reproducible exports and a loopback scenario workbench."""

import argparse
import json
from dataclasses import asdict
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pandas as pd

from datacenter_simulator.connectors.site_selection_bundle import (
    apply_parcel_evidence,
    assemble_parcels,
    clean_json,
    load_siting_bundle,
    save_siting_bundle,
    write_json,
)
from datacenter_simulator.methods.site_selection import evaluate_siting
from datacenter_simulator.models.site_selection import (
    SitingDataset,
    SitingRequirements,
    SitingStudy,
)
from datacenter_simulator.use_cases.site_selection import (
    SPAIN_CONTEXT,
    SPAIN_PILOTS,
    operating_spain_datacenter_context,
    synthetic_spain_dataset,
)


def fetch_spain_dataset(
    bbox: tuple[float, float, float, float],
    *,
    cache_dir: str | Path,
    edi_checkout: str | Path | None = None,
    edi_expected_commit: str | None = None,
    orbital_checkout: str | Path | None = None,
    weather_start: str = "2025-01-01",
    weather_end: str = "2025-12-31",
    imagery_start: str = "2026-01-01",
    imagery_end: str = "2026-12-04",
    include_distribution: bool = True,
    demand_category: str = "cep_cad2",
    near_node: str | None = None,
) -> SitingDataset:
    """Fetch national grid plus bounded parcel/environment queries and EDI context.

    Authentication is delegated to the installed upstream clients. There is no
    ownership scraping, automatic offer creation or grant of connection rights.
    Optional missing services remain explicitly unavailable in the source log.
    """
    from datacenter_simulator.connectors.site_selection_grid import fetch_ree_demand
    from datacenter_simulator.connectors.site_selection_land import fetch_spain_land

    cache = Path(cache_dir)
    grid = fetch_ree_demand(
        cache_dir=cache / "grid",
        include_distribution=include_distribution,
        transmission_category=demand_category,
    )
    if near_node:
        match = grid.records[grid.records.node_id.astype(str) == near_node]
        if len(match) != 1 or match[["longitude", "latitude"]].isna().any().any():
            raise ValueError("near_node must identify exactly one located grid node")
        longitude, latitude = float(match.iloc[0].longitude), float(match.iloc[0].latitude)
        from pyproj import Geod

        geod = Geod(ellps="WGS84")
        west, _, _ = geod.fwd(longitude, latitude, 270, 1200)
        east, _, _ = geod.fwd(longitude, latitude, 90, 1200)
        _, south, _ = geod.fwd(longitude, latitude, 180, 1200)
        _, north, _ = geod.fwd(longitude, latitude, 0, 1200)
        bbox = (west, south, east, north)
    land = fetch_spain_land(bbox, cache_dir=cache / "land")
    data = SitingDataset(
        grid=grid.records,
        layers=land.layers,
        sources=[*grid.sources, *land.sources],
        warnings=[*grid.warnings, *land.warnings],
        metadata={**SPAIN_CONTEXT, "synthetic": False, "query_bbox": list(bbox)},
    )

    def unavailable(source_id: str, exc: Exception) -> None:
        # Avoid echoing environment variables, credentials or arbitrary exception URLs.
        data.sources.append(
            {
                "source_id": source_id,
                "status": "unavailable",
                "title": source_id,
                "notes": type(exc).__name__,
            }
        )
        data.warnings.append(
            f"{source_id} unavailable ({type(exc).__name__}); no substitute data used."
        )

    if edi_checkout is not None:
        try:
            from datacenter_simulator.connectors.site_selection_edi import load_edi_projects

            inventory = load_edi_projects(
                Path(edi_checkout), country_code="ESP", expected_commit=edi_expected_commit
            )
            data.projects = inventory.records
            data.coverage = inventory.coverage
            data.sources.extend(inventory.sources)
            data.sources.append(
                {
                    "source_id": "edi-projects",
                    "title": "EDI Spain project inventory",
                    "provider": "Energy Data Insights",
                    "status": "loaded_local",
                    **inventory.provenance,
                }
            )
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            unavailable("edi-projects", exc)
    else:
        data.warnings.append(
            "EDI inventory requires --edi-checkout; no private catalog is bundled."
        )
    supplement = operating_spain_datacenter_context()
    data.projects = pd.concat(
        [data.projects, pd.DataFrame(supplement["records"])], ignore_index=True
    )
    data.sources.extend(supplement["sources"])
    data.coverage = pd.concat(
        [
            data.coverage,
            pd.DataFrame(
                [
                    {
                        "category": "operator_data_center_supplement",
                        "records": len(supplement["records"]),
                        "geocoded_records": len(supplement["records"]),
                        "operating_records": len(supplement["records"]),
                        "national_census": False,
                        "status": "dated_operator_reports; cross-source identities unreconciled",
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    data.warnings.append(
        "Operating data-center supplement covers five operator-reported sites; "
        "it is not a national census and may overlap EDI identities."
    )
    try:
        from datacenter_simulator.connectors.site_selection_terrain import fetch_spain_terrain

        terrain = fetch_spain_terrain(data.layers["parcels"], bbox, cache_dir=cache / "terrain")
        data.metadata["terrain_metrics"] = clean_json(terrain.parcel_metrics)
        data.sources.extend(terrain.sources)
        data.warnings.extend(terrain.warnings)
        evidence = [
            {
                "parcel_id": parcel_id,
                "field": "slope_deg",
                "value": values["slope_deg"],
                "source": values["slope_deg_source"],
                "as_of": values["slope_deg_as_of"],
            }
            for parcel_id, values in terrain.overrides.items()
        ]
        if evidence:
            data = apply_parcel_evidence(data, evidence)
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        unavailable("ign-terrain", exc)
    longitude, latitude = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    try:
        from datacenter_simulator.connectors.site_selection_edi import fetch_edi_weather

        result = fetch_edi_weather(
            latitude,
            longitude,
            weather_start,
            weather_end,
            site_id="spain-pilot",
            checkout=edi_checkout,
            cache_directory=cache / "weather",
        )
        data.weather["spain-pilot"] = result.frame
        data.weather_locations.append(
            {
                "site_id": "spain-pilot",
                "latitude": latitude,
                "longitude": longitude,
                **result.provenance,
            }
        )
        data.sources.extend(result.sources)
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        unavailable("edi-weather", exc)
    try:
        from datacenter_simulator.connectors.site_selection_imagery import search_site_imagery

        data.imagery = search_site_imagery(
            list(bbox),
            imagery_start,
            imagery_end,
            checkout=orbital_checkout,
            cache_path=cache / "imagery.json",
        )
        data.sources.extend(data.imagery.get("sources", []))
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        unavailable("satellite-imagery", exc)
    return data


def _associations(frame: pd.DataFrame, *, imagery: bool = False) -> pd.DataFrame:
    columns = (
        ["parcel_id", "scene_id"]
        if imagery
        else [
            "parcel_id",
            "project_id",
            "distance_km",
            "distance_basis",
            "source_id",
            "capacity_not_assumed_deliverable",
        ]
    )
    return frame[[column for column in columns if column in frame]]


def study_payload(study: SitingStudy) -> dict[str, Any]:
    """A strict JSON view of results; tables retain every rejection and unknown."""
    return clean_json(
        {
            "requirements": asdict(study.requirements),
            "required_import_mw": study.requirements.required_import_mw,
            "candidates": study.candidates,
            "gates": study.gates,
            "grid": study.grid_screen,
            "nearby_projects": _associations(study.nearby_projects),
            "climate": study.climate,
            "cooling": study.cooling,
            "imagery_links": _associations(study.imagery_links, imagery=True),
            "sources": study.sources,
            "warnings": study.warnings,
        }
    )


def export_siting_study(
    output: str | Path,
    data: SitingDataset | None = None,
    requirements: SitingRequirements | None = None,
    *,
    save_inputs: bool = True,
) -> SitingStudy:
    """Export offline HTML, evidence tables, geometry, settings and replay inputs."""
    from datacenter_simulator.utilities.site_selection import render_siting_report

    data = synthetic_spain_dataset() if data is None else data
    requirements = requirements or SitingRequirements()
    study = evaluate_siting(data, requirements)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name in (
        "candidates",
        "gates",
        "grid_screen",
        "nearby_projects",
        "climate",
        "cooling",
        "imagery_links",
    ):
        frame = getattr(study, name)
        if name in {"nearby_projects", "imagery_links"}:
            frame = _associations(frame, imagery=name == "imagery_links")
        frame.to_csv(output / f"{name}.csv", index=False)
    data.projects.to_csv(output / "project_inventory.csv", index=False)
    data.coverage.to_csv(output / "inventory_coverage.csv", index=False)
    pd.DataFrame(data.metadata.get("terrain_metrics", [])).to_csv(
        output / "terrain_metrics.csv", index=False
    )
    write_json(output / "requirements.json", asdict(requirements))
    write_json(output / "study.json", study_payload(study))
    write_json(output / "candidate-sites.geojson", study.parcel_features)
    write_json(output / "source-register.json", data.sources)
    if save_inputs:
        save_siting_bundle(data, output / "inputs")
    (output / "site-selection.html").write_text(render_siting_report(data, study), encoding="utf-8")
    return study


def create_siting_server(
    data: SitingDataset,
    requirements: SitingRequirements | None = None,
    *,
    port: int = 0,
) -> ThreadingHTTPServer:
    """Create a local-only, bounded JSON scenario server without arbitrary file access.

    The service never fetches upstream data, writes evidence or performs external
    actions. Recalculation changes only the supplied in-memory screening policy.
    Cross-origin POST requests, non-JSON bodies and unknown fields are rejected.
    """
    from datacenter_simulator.utilities.site_selection import render_siting_report

    base_requirements = requirements or SitingRequirements()
    study = evaluate_siting(data, base_requirements)
    page = render_siting_report(data, study, live=True).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def reply(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def json_reply(self, status: int, value: Any) -> None:
            self.reply(
                status,
                json.dumps(clean_json(value), allow_nan=False).encode(),
                "application/json; charset=utf-8",
            )

        def allowed_host(self) -> bool:
            return self.headers.get("Host") in {
                f"127.0.0.1:{cast(ThreadingHTTPServer, self.server).server_port}",
                f"localhost:{cast(ThreadingHTTPServer, self.server).server_port}",
            }

        def do_GET(self) -> None:
            if not self.allowed_host():
                self.json_reply(403, {"error": "Loopback host required"})
            elif self.path in {"/", "/site-selection.html"}:
                self.reply(200, page, "text/html; charset=utf-8")
            elif self.path == "/api/study":
                self.json_reply(200, study_payload(study))
            else:
                self.json_reply(404, {"error": "Not found"})

        def do_POST(self) -> None:
            origin = self.headers.get("Origin")
            expected = f"http://{self.headers.get('Host')}"
            if not self.allowed_host() or (origin is not None and origin != expected):
                self.json_reply(403, {"error": "Same-origin loopback request required"})
                return
            if self.path != "/api/screen":
                self.json_reply(404, {"error": "Not found"})
                return
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self.json_reply(415, {"error": "application/json required"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16000:
                    raise ValueError("request body must contain 1..16000 bytes")
                self.connection.settimeout(10)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("requirements must be a JSON object")
                params = SitingRequirements(**{**asdict(base_requirements), **body})
                result = evaluate_siting(data, params)
            except (ValueError, TypeError, OSError) as exc:
                self.json_reply(400, {"error": str(exc)[:500]})
                return
            self.json_reply(200, study_payload(result))

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point; all source fetching is explicit and bounded."""
    parser = argparse.ArgumentParser(description="Spain data-center site selection")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Export an entirely synthetic offline demonstration")
    demo.add_argument("--output", type=Path, default=Path("outputs/site_selection/demo"))
    spain = commands.add_parser("spain", help="Fetch real sources, then screen a bounded area")
    spain.add_argument("--pilot", choices=sorted(SPAIN_PILOTS), default="boecillo")
    spain.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"))
    spain.add_argument("--near-node", help="Use a 2.4 km window around an exact located node ID")
    spain.add_argument("--edi-checkout", type=Path)
    spain.add_argument("--edi-commit")
    spain.add_argument("--orbital-checkout", type=Path)
    spain.add_argument("--transmission-only", action="store_true")
    spain.add_argument("--weather-start", default="2025-01-01")
    spain.add_argument("--weather-end", default="2025-12-31")
    spain.add_argument("--output", type=Path, default=Path("outputs/site_selection/spain"))
    screen = commands.add_parser("screen", help="Replay saved inputs without network access")
    screen.add_argument("--data-dir", type=Path, required=True)
    screen.add_argument("--output", type=Path, default=Path("outputs/site_selection/replay"))
    serve = commands.add_parser("serve", help="Open a local workbench with Python recalculation")
    serve.add_argument("--data-dir", type=Path, required=True)
    serve.add_argument("--port", type=int, default=8765)
    for command in (demo, spain, screen, serve):
        command.add_argument("--config", type=Path, help="JSON SitingRequirements overrides")
        command.add_argument("--evidence", type=Path, help="JSON list of sourced parcel evidence")
        command.add_argument(
            "--assemblies", type=Path, help="JSON object of assembly ID to parcel IDs"
        )
        command.add_argument("--it-mw", type=float)
        command.add_argument("--as-of", default=None, help="Screen date; live defaults to today")
    args = parser.parse_args(argv)
    changes = json.loads(args.config.read_text()) if args.config else {}
    if args.it_mw is not None:
        changes["it_load_mw"] = args.it_mw
    if args.as_of:
        changes["as_of"] = args.as_of
    elif args.command == "spain":
        changes.setdefault("as_of", date.today().isoformat())
    requirements = SitingRequirements(**changes)
    if args.command == "demo":
        data = synthetic_spain_dataset()
    elif args.command == "spain":
        bbox = tuple(args.bbox) if args.bbox else SPAIN_PILOTS[args.pilot]
        data = fetch_spain_dataset(
            bbox,
            cache_dir=args.output / "cache",
            edi_checkout=args.edi_checkout,
            edi_expected_commit=args.edi_commit,
            orbital_checkout=args.orbital_checkout,
            weather_start=args.weather_start,
            weather_end=args.weather_end,
            include_distribution=not args.transmission_only,
            demand_category=requirements.grid_demand_category,
            near_node=args.near_node,
        )
    else:
        data = load_siting_bundle(args.data_dir)
    if args.assemblies:
        data = assemble_parcels(data, json.loads(args.assemblies.read_text(encoding="utf-8")))
    if args.evidence:
        data = apply_parcel_evidence(data, json.loads(args.evidence.read_text(encoding="utf-8")))
    if args.command == "serve":
        server = create_siting_server(data, requirements, port=args.port)
        print(f"Site-selection workbench: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    else:
        study = export_siting_study(args.output, data, requirements)
        print(
            json.dumps(
                {
                    "report": str(args.output / "site-selection.html"),
                    "parcels": len(study.candidates),
                    "statuses": study.candidates.status.value_counts().to_dict()
                    if not study.candidates.empty
                    else {},
                    "required_import_mw": requirements.required_import_mw,
                }
            )
        )


if __name__ == "__main__":
    main()
