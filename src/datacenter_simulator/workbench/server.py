"""Loopback product server, shared by the standalone launcher and the virtual office."""

import argparse
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import webbrowser
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID

from .engine import COOLING, LIMITS, MODEL_VERSION, PRESETS, PROFILES, parse_scenario, simulate_day

ASSETS = Path(__file__).with_name("static")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css"),
    "/studio.js": ("studio.js", "text/javascript"),
}


def default_database() -> Path:
    return (
        Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share"))
        / "ASVA/datacenter-studies.sqlite3"
    )


class StudyStore:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=8)
        try:
            db.execute(
                "CREATE TABLE IF NOT EXISTS studies "
                "(id TEXT PRIMARY KEY, created TEXT NOT NULL, "
                "name TEXT NOT NULL, result TEXT NOT NULL)"
            )
        except Exception:
            db.close()
            raise
        return db

    def list(self) -> list[dict[str, str]]:
        with closing(self.connect()) as db:
            return [
                {"id": a, "created": b, "name": c}
                for a, b, c in db.execute(
                    "SELECT id,created,name FROM studies ORDER BY created DESC,id"
                )
            ]

    def get(self, ident: str) -> dict[str, Any]:
        with closing(self.connect()) as db:
            row = db.execute("SELECT created,result FROM studies WHERE id=?", (ident,)).fetchone()
        if not row:
            raise KeyError(ident)
        return {"id": ident, "created": row[0], "result": json.loads(row[1])}

    def save(self, ident: str, result: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(ident, str) or str(UUID(ident)) != ident:
            raise ValueError("Invalid study ID.")
        created = datetime.now(UTC).isoformat(timespec="microseconds")
        payload = json.dumps(result, allow_nan=False, separators=(",", ":"))
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO studies VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING",
                (ident, created, result["inputs"]["name"], payload),
            )
            stored = db.execute(
                "SELECT created,result FROM studies WHERE id=?", (ident,)
            ).fetchone()
            if json.loads(stored[1])["inputs"] != result["inputs"]:
                raise FileExistsError("This study ID already belongs to a different scenario.")
        return {"id": ident, "created": stored[0]}


class Studio(ThreadingHTTPServer):
    def __init__(self, database: Path, parent_origin: str = "", port: int = 0) -> None:
        if parent_origin and not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", parent_origin):
            raise ValueError("The embedding office must use a loopback origin.")
        self.store = StudyStore(database)
        self.parent_origin = parent_origin
        self.token = secrets.token_urlsafe(32)
        self.worker: threading.Thread | None = None
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"
        self.launch_url = f"{self.origin}/#{self.token}"

    def start(self) -> None:
        self.worker = threading.Thread(
            target=self.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="facility-workbench",
            daemon=True,
        )
        self.worker.start()

    def server_close(self) -> None:
        if self.worker and self.worker.is_alive():
            self.shutdown()
            self.worker.join()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: Studio

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_data(self, status: int, data: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        parent = self.server.parent_origin or "'none'"
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; "
            f"object-src 'none'; form-action 'none'; frame-ancestors {parent}",
        )
        self.end_headers()
        self.wfile.write(data)

    def json(self, status: int, data: object) -> None:
        self.send_data(status, json.dumps(data, allow_nan=False).encode(), "application/json")

    def allowed(self, write: bool = False) -> bool:
        token = self.headers.get("X-Studio-Session", "")
        return (
            self.headers.get("Host") == self.server.authority
            and token.isascii()
            and hmac.compare_digest(token, self.server.token)
            and (not write or self.headers.get("Origin") == self.server.origin)
        )

    def do_GET(self) -> None:
        if self.headers.get("Host") != self.server.authority:
            self.json(403, {"error": "Invalid workstation host."})
            return
        if self.path in FILES:
            name, mime = FILES[self.path]
            self.send_data(200, (ASSETS / name).read_bytes(), mime)
            return
        if not self.allowed():
            self.json(403, {"error": "Open the simulator from the workstation launcher."})
            return
        try:
            if self.path == "/api/catalog":
                self.json(
                    200,
                    {
                        "model": MODEL_VERSION,
                        "cooling": COOLING,
                        "profiles": PROFILES,
                        "limits": LIMITS,
                        "presets": {k: asdict(s) for k, s in PRESETS.items()},
                    },
                )
            elif self.path == "/api/studies":
                self.json(200, self.server.store.list())
            elif match := re.fullmatch(r"/api/studies/([a-f0-9-]{36})", self.path):
                self.json(200, self.server.store.get(match[1]))
            else:
                self.json(404, {"error": "Unknown product route."})
        except KeyError:
            self.json(404, {"error": "Study not found."})
        except (OSError, sqlite3.Error):
            self.json(503, {"error": "The study database is unavailable."})

    def do_POST(self) -> None:
        if not self.allowed(write=True):
            self.json(403, {"error": "Reopen the simulator to reconnect."})
            return
        if self.path not in {"/api/simulate", "/api/studies"}:
            self.json(404, {"error": "Unknown product route."})
            return
        if self.headers.get_content_type() != "application/json":
            self.json(415, {"error": "Send JSON scenario inputs."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                self.json(413, {"error": "Scenario exceeds the input size limit."})
                return
            self.connection.settimeout(8)
            data = json.loads(self.rfile.read(length))
            if self.path == "/api/simulate":
                self.json(200, simulate_day(parse_scenario(data)))
            else:
                if not isinstance(data, dict) or set(data) != {"id", "inputs"}:
                    raise ValueError("Supply the study ID and inputs.")
                self.json(
                    200,
                    self.server.store.save(
                        data["id"], simulate_day(parse_scenario(data["inputs"]))
                    ),
                )
        except FileExistsError as exc:
            self.json(409, {"error": str(exc)})
        except (ValueError, RecursionError) as exc:
            self.json(400, {"error": str(exc)})
        except (OSError, sqlite3.Error):
            self.json(503, {"error": "Unable to complete the request. The study can be retried."})


def main() -> None:
    parser = argparse.ArgumentParser(description="Open the Data Center Simulator workbench.")
    parser.add_argument("--database", type=Path, default=default_database())
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with Studio(args.database, port=args.port) as studio:
        print(f"Open Data Center Simulator: {studio.launch_url}", flush=True)
        if not args.no_browser:
            webbrowser.open(studio.launch_url)
        try:
            studio.serve_forever()
        except KeyboardInterrupt:
            pass
