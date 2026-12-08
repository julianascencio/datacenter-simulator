"""Offline replay, CLI, evidence and loopback workbench integration checks."""

from __future__ import annotations

import copy
import hashlib
import http.client
import json
import re
import threading
from collections.abc import Iterator
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import requests

from datacenter_simulator.analysis.site_selection import create_siting_server, main
from datacenter_simulator.connectors.site_selection_bundle import (
    apply_parcel_evidence,
    load_siting_bundle,
    save_siting_bundle,
)
from datacenter_simulator.methods.site_selection import evaluate_siting
from datacenter_simulator.models.site_selection import SitingDataset
from datacenter_simulator.use_cases.site_selection import synthetic_spain_dataset
from datacenter_simulator.utilities.site_selection import render_siting_report


@pytest.fixture(scope="module")
def demo_data() -> SitingDataset:
    return synthetic_spain_dataset()


def test_bundle_preserves_geometry_nulls_and_source_hash(
    demo_data: SitingDataset, tmp_path: Path
) -> None:
    path = save_siting_bundle(demo_data, tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert manifest["data_status"] == "synthetic"
    loaded = load_siting_bundle(tmp_path)
    # GeoJSON arrays may start as Shapely tuples and deserialize as JSON lists.
    assert loaded.layers == json.loads(json.dumps(demo_data.layers))
    assert loaded.sources == demo_data.sources
    assert loaded.grid.node_id.tolist() == demo_data.grid.node_id.tolist()
    assert pd.isna(loaded.grid.iloc[0].queued_demand_mw)
    assert loaded.grid.iloc[1].queued_demand_mw == 0
    assert len(loaded.weather["demo-boecillo"]) == 8760
    assert list(loaded.coverage.columns) == list(demo_data.coverage.columns)
    path.write_text(path.read_text() + "\n")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        load_siting_bundle(tmp_path)


def test_bundle_rejects_an_unrecognized_or_redirected_manifest(
    demo_data: SitingDataset, tmp_path: Path
) -> None:
    save_siting_bundle(demo_data, tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["bundle"] = "../another-file.json"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="unsupported siting manifest"):
        load_siting_bundle(tmp_path)


def test_cli_demo_and_replay_work_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("demo and replay must not contact an upstream source")

    monkeypatch.setattr(requests.sessions.Session, "request", no_network)
    output = tmp_path / "demo"
    main(["demo", "--output", str(output)])
    message = json.loads(capsys.readouterr().out)
    assert message["parcels"] == 6
    assert message["required_import_mw"] == pytest.approx(143)
    assert (output / "site-selection.html").exists()
    assert (output / "candidate-sites.geojson").exists()
    original = json.loads((output / "study.json").read_text())
    replay = tmp_path / "replay"
    main(["screen", "--data-dir", str(output / "inputs"), "--output", str(replay)])
    message = json.loads(capsys.readouterr().out)
    assert message["parcels"] == 6
    roundtrip = json.loads((replay / "study.json").read_text())
    assert roundtrip["requirements"] == original["requirements"]
    assert roundtrip["candidates"] == original["candidates"]
    assert roundtrip["gates"] == original["gates"]


def test_cli_explicit_it_load_overrides_json_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "scenario.json"
    config.write_text(json.dumps({"it_load_mw": 100, "design_pue": 1.25}))
    main(["demo", "--config", str(config), "--it-mw", "30", "--output", str(tmp_path / "out")])
    message = json.loads(capsys.readouterr().out)
    assert message["required_import_mw"] == pytest.approx(41.25)
    settings = json.loads((tmp_path / "out" / "requirements.json").read_text())
    assert settings["it_load_mw"] == 30
    assert settings["design_pue"] == 1.25


def _evidence(**changes: Any) -> dict[str, Any]:
    return {
        "parcel_id": "DEMO-B",
        "field": "price_eur_m2",
        "value": 0,
        "source": "Synthetic reviewed contract; not a real land offer",
        "as_of": "2026-12-01",
        **changes,
    }


def test_evidence_overrides_are_attributed_and_do_not_mutate_source_geometry(
    demo_data: SitingDataset,
) -> None:
    evidence = [_evidence()]
    result = apply_parcel_evidence(demo_data, evidence)
    before = demo_data.layers["parcels"]["features"][1]
    after = result.layers["parcels"]["features"][1]
    assert before["geometry"] == after["geometry"]
    assert "price_eur_m2" not in before["properties"]
    assert after["properties"]["price_eur_m2"] == 0
    assert after["properties"]["price_eur_m2_source"] == evidence[0]["source"]
    assert after["properties"]["price_eur_m2_as_of"] == "2026-12-01"
    assert result.metadata["review_evidence"] == evidence
    assert "review_evidence" not in demo_data.metadata
    pd.testing.assert_frame_equal(result.grid, demo_data.grid)


@pytest.mark.parametrize(
    "changes",
    [
        {"parcel_id": "not-in-bundle"},
        {"field": "geometry"},
        {"field": "demand_capacity_mw"},
        {"source": ""},
        {"as_of": "yesterday"},
        {"value": -1},
        {"value": True},
        {"value": float("inf")},
        {"field": "independent_fiber_routes", "value": 1.5},
    ],
)
def test_unsupported_or_untraceable_evidence_is_rejected(
    demo_data: SitingDataset, changes: dict[str, Any]
) -> None:
    with pytest.raises(ValueError):
        apply_parcel_evidence(demo_data, [_evidence(**changes)])


def test_duplicate_evidence_does_not_silently_overwrite(demo_data: SitingDataset) -> None:
    with pytest.raises(ValueError, match="duplicate evidence"):
        apply_parcel_evidence(demo_data, [_evidence(), _evidence(value=100)])


def test_html_cannot_be_closed_by_an_upstream_label(demo_data: SitingDataset) -> None:
    hostile = '</script><img id="siting-xss" src="x" onerror="window.__XSS=1">'
    data = replace(demo_data, layers=copy.deepcopy(demo_data.layers))
    data.layers["parcels"]["features"][0]["properties"]["name"] = hostile
    html = render_siting_report(data, evaluate_siting(data))
    assert hostile not in html
    assert "\\u003c/script>\\u003cimg" in html
    match = re.search(r'<script id="siting-data" type="application/json">(.*?)</script>', html)
    assert match is not None
    encoded = json.loads(match.group(1))
    assert any(row["name"] == hostile for row in encoded["study"]["candidates"])
    assert not re.search(r"<script\s+[^>]*src=", html, flags=re.IGNORECASE)


@pytest.fixture(scope="module")
def workbench(demo_data: SitingDataset) -> Iterator[ThreadingHTTPServer]:
    server = create_siting_server(demo_data, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _request(
    server: ThreadingHTTPServer,
    method: str = "GET",
    path: str = "/api/study",
    body: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        connection.close()


def test_loopback_recalculation_changes_requirements_without_overwriting_inputs(
    workbench: ThreadingHTTPServer,
) -> None:
    assert workbench.server_address[0] == "127.0.0.1"
    origin = f"http://127.0.0.1:{workbench.server_port}"
    status, payload, headers = _request(
        workbench,
        "POST",
        "/api/screen",
        json.dumps({"it_load_mw": 30}),
        {"Content-Type": "application/json", "Origin": origin},
    )
    assert status == 200
    result = json.loads(payload)
    assert result["requirements"]["it_load_mw"] == 30
    assert result["required_import_mw"] == pytest.approx(42.9)
    assert len(result["candidates"]) == 6
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    status, original, _ = _request(workbench)
    assert status == 200
    assert json.loads(original)["requirements"]["it_load_mw"] == 100


@pytest.mark.parametrize(
    ("body", "headers", "expected"),
    [
        (
            '{"it_load_mw":30}',
            {"Content-Type": "application/json", "Origin": "https://evil.test"},
            403,
        ),
        ('{"it_load_mw":30}', {"Content-Type": "text/plain"}, 415),
        ('{"unknown_field":30}', {"Content-Type": "application/json"}, 400),
        ('{"design_pue":0.5}', {"Content-Type": "application/json"}, 400),
        ("[]", {"Content-Type": "application/json"}, 400),
        ("broken json", {"Content-Type": "application/json"}, 400),
        (" " * 16001, {"Content-Type": "application/json"}, 400),
    ],
)
def test_workbench_rejects_cross_origin_and_invalid_requests(
    workbench: ThreadingHTTPServer, body: str, headers: dict[str, str], expected: int
) -> None:
    status, payload, _ = _request(workbench, "POST", "/api/screen", body, headers)
    assert status == expected
    assert "error" in json.loads(payload)


def test_workbench_rejects_unknown_host_and_arbitrary_file_paths(
    workbench: ThreadingHTTPServer,
) -> None:
    status, _, _ = _request(workbench, headers={"Host": "evil.test"})
    assert status == 403
    status, _, _ = _request(workbench, path="/../../pyproject.toml")
    assert status == 404
