"""Freeze a telemetry model, assess held-out repeats, and import independent meters.

NVML calibration and NVML holdout share an instrument: they establish repeat
prediction error, never independent meter validation. PR #60 performs the actual
boundary/window checks and gain fitting. Unknown NVML metrology uncertainty is
reported as unknown, separately from repeat variability.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import mean, stdev
from typing import Any

import pandas as pd

from datacenter_simulator.connectors.measurement_validation import MeterTrace, write_campaign
from datacenter_simulator.methods.measurement_validation import (
    calibrate_boundary,
    integrate_meter,
    validate_campaign,
)
from datacenter_simulator.models.measurement_validation import (
    BoundaryCalibration,
    CaptureSpec,
    EnergyPrediction,
    MeasurementPoint,
    MeasurementRun,
    MeasurementWindow,
    utc,
)

IDENTITY_FIELDS = (
    "plan_sha256",
    "configuration_sha256",
    "workload_sha256",
    "quality_sha256",
    "topology_sha256",
)
BASE_MODEL = "workstation-unit-j-per-completed-task-v1"
NVML_UNCERTAINTY = "uncharacterized; repeat variability is not instrument uncertainty"


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON value: {value}")


def _read(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(
        path.read_text(encoding="utf-8"), parse_constant=_reject_constant
    )
    if not isinstance(result, dict):
        raise ValueError("a JSON object is required")
    return result


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _hash(value: Any, name: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{name} requires a SHA256 hex digest")
    return value


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def _identity(results: dict[str, Any]) -> dict[str, str]:
    identity = {field: _hash(results.get(field), field) for field in IDENTITY_FIELDS}
    identity["source_sha256"] = _hash(results["provenance"].get("source_sha256"), "source_sha256")
    return identity


def _verify_measured_artifacts(path: Path, results: dict[str, Any], role: str) -> None:
    """Recompute every stored aggregate and enforce the preregistered cohort."""
    from datacenter_simulator.connectors.gpu import GPUTrace
    from datacenter_simulator.workstation_benchmark.plan import digest
    from datacenter_simulator.workstation_benchmark.runner import summarize_energy

    if results.get("status") != "complete":
        raise ValueError("measured campaigns must be complete; rerun failed campaigns")
    plan = _read(path.parent / "plan.json")
    if digest(plan) != results["plan_sha256"]:
        raise ValueError("saved experiment plan digest mismatch")
    identity_keys = ("window_id", "case_id", "role", "repeat")
    observed = [{key: w.get(key) for key in identity_keys} for w in results["windows"]]
    if observed != plan["phases"][role]:
        raise ValueError("measured windows/order must exactly match the preregistered plan")
    cases = {case["case_id"]: case for case in plan["cases"]}
    for window in results["windows"]:
        if reason := _reason(window):
            raise ValueError(f"incomplete measured evidence: {reason}")
        case = cases[window["case_id"]]
        if (
            window.get("batch_size") != case["batch_size"]
            or window.get("workload_kind") != case["workload_kind"]
            or window["completed_tasks"] % case["batch_size"]
            or window.get("attempted_tasks") != window["completed_tasks"]
            or window.get("failed_tasks") != 0
        ):
            raise ValueError("completed task accounting disagrees with the planned batch contract")
        tokens = window["completed_tasks"] * case.get("new_tokens", 0)
        if window.get("completed_tokens") != tokens:
            raise ValueError("completed token accounting disagrees with the planned output length")
        name = Path(_text(window.get("trace_file"), "trace_file"))
        if name.name != str(name) or "\\" in str(name) or name.is_absolute():
            raise ValueError("trace file must be a local basename")
        if name.name != window["window_id"] + ".csv":
            raise ValueError("trace file must identify the exact measurement window")
        csv = path.parent / name
        sidecar = csv.with_suffix(".metadata.json")
        if _sha(csv) != _hash(window.get("trace_sha256"), "trace_sha256"):
            raise ValueError("raw telemetry digest mismatch")
        if _sha(sidecar) != _hash(window.get("trace_metadata_sha256"), "trace_metadata_sha256"):
            raise ValueError("raw telemetry metadata digest mismatch")
        if _read(csv.with_suffix(".json")) != window:
            raise ValueError("per-window record differs from the campaign aggregate")
        trace = GPUTrace.read_csv(csv)
        if trace.metadata["kind"] != "measured" or trace.metadata["boundary"] != "gpu_board":
            raise ValueError("measured inference requires measured GPU-board telemetry")
        if trace.metadata.get("identity", {}).get("uuid") != results["provenance"]["gpu_uuid"]:
            raise ValueError("raw telemetry GPU identity differs from campaign provenance")
        if (
            utc(window["start_utc"]) != trace.samples.timestamp.iloc[0]
            or utc(window["end_utc"]) != trace.samples.timestamp.iloc[-1]
        ):
            raise ValueError("raw telemetry does not cover the declared window exactly")
        recomputed = summarize_energy(trace, max_gap_s=plan["max_gap_s"])
        for field in ("energy_j", "duration_s"):
            if not math.isclose(window[field], recomputed[field], rel_tol=1e-9, abs_tol=1e-8):
                raise ValueError(f"stored {field} disagrees with raw telemetry")
        if window.get("energy_method") != recomputed["energy_method"]:
            raise ValueError("stored energy method disagrees with raw telemetry")
        if recomputed["duration_s"] < plan["min_window_s"]:
            raise ValueError("raw telemetry is shorter than the preregistered observation window")


def _load_results(path: Path, role: str) -> dict[str, Any]:
    results = _read(path)
    if results.get("schema_version") != 1 or results.get("evidence_kind") not in {
        "measured",
        "synthetic",
    }:
        raise ValueError("unsupported results schema/evidence kind")
    _text(results.get("campaign_id"), "campaign_id")
    provenance = results.get("provenance")
    if not isinstance(provenance, dict):
        raise ValueError("results require provenance")
    _identity(results)
    _text(provenance.get("gpu_uuid"), "provenance.gpu_uuid")
    capture = provenance.get("nvml_capture_identity")
    if not isinstance(capture, dict):
        raise ValueError("results require nvml_capture_identity")
    for field in ("device_hash", "firmware_hash", "control_hash"):
        _text(capture.get(field), field)
    windows = results.get("windows")
    if not isinstance(windows, list) or not windows:
        raise ValueError("results require nonempty windows")
    ids = set()
    repeats = set()
    for window in windows:
        identity = _text(window.get("window_id"), "window_id")
        case = _text(window.get("case_id"), "case_id")
        if identity in ids:
            raise ValueError("duplicate window_id")
        ids.add(identity)
        if window.get("role") != role:
            raise ValueError(f"{role}-only results are required; do not reuse held-out data")
        repetition = window.get("repeat")
        if isinstance(repetition, bool) or not isinstance(repetition, int) or repetition < 0:
            raise ValueError("repeat must be a nonnegative integer")
        if (case, repetition) in repeats:
            raise ValueError("duplicate case/repeat")
        repeats.add((case, repetition))
    if results["evidence_kind"] == "measured":
        _verify_measured_artifacts(path, results, role)
    return results


def _reason(window: dict[str, Any]) -> str | None:
    if window.get("status") != "complete":
        return f"window status is {window.get('status')!r}"
    if window.get("quality_passed") is not True:
        return "workload completion quality gate failed"
    tasks = window.get("completed_tasks")
    if isinstance(tasks, bool) or not isinstance(tasks, int) or tasks <= 0:
        return "completed_tasks must be a positive integer"
    energy = window.get("energy_j")
    if isinstance(energy, bool) or not isinstance(energy, (int, float)):
        return "window energy is unavailable"
    if not math.isfinite(energy) or energy <= 0:
        return "window energy must be positive and finite"
    try:
        duration = (utc(window["end_utc"]) - utc(window["start_utc"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        return "valid UTC window boundaries are required"
    if duration <= 0:
        return "window must have positive duration"
    reported = window.get("duration_s")
    if not isinstance(reported, (int, float)) or not math.isfinite(reported):
        return "window duration is unavailable"
    if not math.isclose(duration, reported, abs_tol=0.01, rel_tol=0.001):
        return "monotonic duration and UTC window disagree"
    return None


def _capture(results: dict[str, Any], longest_window_s: float) -> CaptureSpec:
    identity = results["provenance"]["nvml_capture_identity"]
    return CaptureSpec(
        point_id="nvml-board",
        interpretation="interval_average",
        max_gap_s=longest_window_s + 0.01,
        clock_uncertainty_s=0,
        device_hash=identity["device_hash"],
        firmware_hash=identity["firmware_hash"],
        control_hash=identity["control_hash"],
        boundary="gpu_board",
        scope_id=results["provenance"]["gpu_uuid"],
    )


def _campaign(
    results: dict[str, Any], case: str, windows: list[dict[str, Any]]
) -> tuple[MeasurementRun, list[MeterTrace], list[EnergyPrediction]]:
    """Adapt already-integrated windows, without pretending to resample raw NVML.

    PR60 requires numerical uncertainty fields. Zero is used only for the
    arithmetic adapter; it is replaced by unknown in every exported report.
    These aggregates are not evidence of acquisition bandwidth or meter accuracy.
    """
    scope = results["provenance"]["gpu_uuid"]
    point = MeasurementPoint(
        "nvml-board",
        "gpu_board",
        scope,
        "Derived NVML window energy; instrument uncertainty uncharacterized",
        evidence_kind=results["evidence_kind"],
    )
    declared = tuple(
        MeasurementWindow(
            w["window_id"], w["start_utc"], w["end_utc"], w["role"], w["completed_tasks"]
        )
        for w in windows
    )
    run = MeasurementRun(
        id=f"{results['campaign_id']}:{case}",
        workload_hash=_digest({"workload": results["workload_sha256"], "case": case}),
        configuration_hash=results["configuration_sha256"],
        quality_hash=results["quality_sha256"],
        topology_hash=results["topology_sha256"],
        points=(point,),
        windows=declared,
        operating_conditions=str(
            results["provenance"].get("operating_conditions", "Recorded in results")
        ),
    )
    rows = []
    predictions = []
    for w in windows:
        duration = (utc(w["end_utc"]) - utc(w["start_utc"])).total_seconds()
        rows.append(
            {
                "timestamp": w["start_utc"],
                "duration_s": duration,
                "power_kw": w["energy_j"] / duration / 1000,
            }
        )
        predictions.append(
            EnergyPrediction(
                w["window_id"],
                point.id,
                point.boundary,
                point.scope_id,
                w["completed_tasks"] / 3.6e6,
                BASE_MODEL,
                run.configuration_hash,
                run.quality_hash,
            )
        )
    frame = pd.DataFrame(rows).sort_values("timestamp")
    frame["timestamp"] = pd.to_datetime(frame.timestamp, utc=True)
    frame = frame.sort_values("timestamp")
    trace = MeterTrace(_capture(results, float(frame.duration_s.max())), frame)
    return run, [trace], predictions


def _statistics(windows: list[dict[str, Any]]) -> dict[str, float]:
    values = [float(w["energy_j"]) / w["completed_tasks"] for w in windows]
    return {
        "mean_j_per_task": mean(values),
        "stdev_j_per_task": stdev(values) if len(values) > 1 else 0.0,
        "min_j_per_task": min(values),
        "max_j_per_task": max(values),
    }


def freeze_model(results_path: str | Path, output_path: str | Path) -> dict[str, Any]:
    """Fit each case using calibration-only completed windows and freeze once.

    The weighted fit is sum(J)/sum(completed tasks). It is local to the same
    workload, batch, settings and machine; held-out repeats test repeatability,
    not transfer to unseen models, batches, power limits or hardware.
    """
    source = Path(results_path)
    results = _load_results(source, "calibration")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for window in results["windows"]:
        if reason := _reason(window):
            raise ValueError(f"cannot calibrate {window['window_id']}: {reason}")
        grouped[window["case_id"]].append(window)
    chronological = sorted(results["windows"], key=lambda window: utc(window["start_utc"]))
    if any(
        utc(a["end_utc"]) > utc(b["start_utc"])
        for a, b in zip(chronological, chronological[1:], strict=False)
    ):
        raise ValueError("calibration windows overlap across cases")
    cases = {}
    for case, windows in grouped.items():
        if len(windows) < 2:
            raise ValueError("at least two calibration repeats are required per case")
        run, traces, predictions = _campaign(results, case, windows)
        report = validate_campaign(run, traces, predictions)
        artifact = calibrate_boundary(run, report, "nvml-board")
        cases[case] = {
            "j_per_task": artifact.gain,
            "calibration_repeats": len(windows),
            "calibration_windows": [w["window_id"] for w in windows],
            "calibration": asdict(artifact),
            "statistics": _statistics(windows),
        }
    model = {
        "schema_version": 1,
        "model_kind": "per-case-j-per-completed-task-v1",
        "evidence_kind": results["evidence_kind"],
        "frozen_at_utc": datetime.now(UTC).isoformat(),
        "source_results_sha256": _sha(source),
        "identity": _identity(results),
        "provenance": results["provenance"],
        "cases": cases,
        "uncertainty_status": NVML_UNCERTAINTY,
        "limits": "Same-case held-out repeat prediction; no independent instrument validation",
    }
    _write(Path(output_path), model)
    return model


def _calibration(raw: dict[str, Any]) -> BoundaryCalibration:
    value = dict(raw)
    value["run_identity"] = tuple(value["run_identity"])
    value["training_windows"] = tuple(tuple(w) for w in value["training_windows"])
    value["capture_identity"] = tuple(value["capture_identity"])
    return BoundaryCalibration(**value)


def _load_meter(path: Path, results: dict[str, Any]) -> tuple[dict[str, Any], MeterTrace]:
    manifest = _read(path)
    if manifest.get("schema_version") != 1:
        raise ValueError("unsupported meter manifest schema")
    if manifest.get("independent_of_nvml") is not True:
        raise ValueError("independent meter must use hardware independent of NVML")
    if manifest.get("evidence_kind") != results["evidence_kind"]:
        raise ValueError(
            "meter evidence kind must match; synthetic evidence cannot validate hardware"
        )
    for field in (
        "meter_model",
        "meter_serial",
        "calibration_reference",
        "uncertainty_basis",
        "clock_alignment",
        "measurement_scope_description",
        "metrology_scope",
    ):
        _text(manifest.get(field), field)
    try:
        calibration_date = date.fromisoformat(manifest["calibration_date"])
        valid_until = date.fromisoformat(manifest["calibration_valid_until"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("meter calibration dates must be ISO dates") from exc
    if valid_until < calibration_date:
        raise ValueError("meter calibration validity range is reversed")
    capture_data = manifest.get("capture")
    if not isinstance(capture_data, dict):
        raise ValueError("meter requires capture metadata")
    for field in (
        "relative_uncertainty",
        "absolute_uncertainty_kw",
        "clock_uncertainty_s",
        "max_gap_s",
    ):
        if capture_data.get(field) is None:
            raise ValueError(f"meter requires an explicit {field}")
    capture = CaptureSpec(**capture_data)
    if capture.relative_uncertainty == 0 and capture.absolute_uncertainty_kw == 0:
        raise ValueError("meter amplitude uncertainty must be documented and nonzero")
    if capture.boundary not in {"gpu_board", "server_ac"}:
        raise ValueError("supported independent meter boundaries are gpu_board and server_ac")
    if capture.boundary == "gpu_board" and capture.scope_id != results["provenance"]["gpu_uuid"]:
        raise ValueError("independent board meter scope must match the measured GPU UUID")
    name = Path(_text(manifest.get("file"), "file"))
    if str(name) != name.name or name.is_absolute() or "\\" in str(name):
        raise ValueError("meter CSV must be a local basename")
    csv = path.parent / name
    if _sha(csv) != _hash(manifest.get("raw_sha256"), "raw_sha256"):
        raise ValueError("independent meter CSV digest mismatch")
    for window in results["windows"]:
        if _reason(window) is None:
            if not (
                calibration_date <= utc(window["start_utc"]).date()
                and utc(window["end_utc"]).date() <= valid_until
            ):
                raise ValueError(
                    "meter calibration validity does not cover the measurement windows"
                )
    return manifest, MeterTrace(capture, pd.read_csv(csv))


def _external_rows(
    results: dict[str, Any],
    model: dict[str, Any],
    trace: MeterTrace,
    manifest: dict[str, Any],
    output: Path,
) -> pd.DataFrame:
    rows = []
    valid = [w for w in results["windows"] if _reason(w) is None]
    if not valid:
        return pd.DataFrame()
    capture = trace.capture
    host_clock = results["provenance"].get("host_clock_uncertainty_s")
    query_bounds = [w.get("boundary_query_uncertainty_s") for w in valid]
    if (
        not isinstance(host_clock, (int, float))
        or isinstance(host_clock, bool)
        or not math.isfinite(host_clock)
        or host_clock < 0
        or any(
            not isinstance(bound, (int, float))
            or isinstance(bound, bool)
            or not math.isfinite(bound)
            or bound < 0
            for bound in query_bounds
        )
    ):
        return pd.DataFrame(
            [
                {
                    "window_id": w["window_id"],
                    "case_id": w["case_id"],
                    "boundary": capture.boundary,
                    "scope_id": capture.scope_id,
                    "status": "insufficient_evidence",
                    "reason": "host UTC alignment or NVML boundary query uncertainty is unknown",
                }
                for w in valid
            ]
        )
    # Conservative sum: meter clock + documented host UTC error + query timing.
    capture = replace(
        capture,
        clock_uncertainty_s=capture.clock_uncertainty_s + float(host_clock) + max(query_bounds),
    )
    trace = MeterTrace(capture, trace.samples)
    if capture.boundary == "gpu_board":
        point = MeasurementPoint(
            capture.point_id,
            "gpu_board",
            capture.scope_id,
            f"Independent hardware: {manifest['meter_model']} / {manifest['meter_serial']}",
            evidence_kind=results["evidence_kind"],
        )
        run = MeasurementRun(
            results["campaign_id"] + ":independent-board",
            results["workload_sha256"],
            results["configuration_sha256"],
            results["quality_sha256"],
            results["topology_sha256"],
            (point,),
            tuple(
                MeasurementWindow(
                    w["window_id"], w["start_utc"], w["end_utc"], "validation", w["completed_tasks"]
                )
                for w in valid
            ),
            "Independent GPU input energy against frozen calibration; "
            + manifest["metrology_scope"],
            max_clock_uncertainty_s=float(results.get("max_clock_uncertainty_s", 0.1)),
        )
        predictions = [
            EnergyPrediction(
                w["window_id"],
                capture.point_id,
                "gpu_board",
                capture.scope_id,
                model["cases"][w["case_id"]]["j_per_task"] * w["completed_tasks"] / 3.6e6,
                "Frozen telemetry-calibrated per-case model",
                results["configuration_sha256"],
                results["quality_sha256"],
            )
            for w in valid
        ]
        report = validate_campaign(run, [trace], predictions)
        write_campaign(output / "independent-campaign", run, [trace], predictions)
        report["case_id"] = report.window_id.map({w["window_id"]: w["case_id"] for w in valid})
        report["comparison_kind"] = "independent_gpu_board_model_validation"
        return report
    for window in valid:
        row: dict[str, Any] = {
            "window_id": window["window_id"],
            "case_id": window["case_id"],
            "boundary": "server_ac",
            "scope_id": capture.scope_id,
            "completed_tasks": window["completed_tasks"],
            "comparison_kind": "whole_workstation_meter_only_no_gpu_prediction",
        }
        if capture.clock_uncertainty_s > float(results.get("max_clock_uncertainty_s", 0.1)):
            row.update(
                status="insufficient_evidence", reason="clock uncertainty exceeds requirement"
            )
        else:
            row.update(integrate_meter(trace, window["start_utc"], window["end_utc"]))
        if row.get("status") == "assessed":
            row["measured_j_per_task"] = row["energy_kwh"] * 3.6e6 / window["completed_tasks"]
        row["predicted_j_per_task"] = None
        rows.append(row)
    return pd.DataFrame(rows)


def _metrics(frame: pd.DataFrame) -> dict[str, Any]:
    assessed = frame[frame.status == "assessed"] if "status" in frame else pd.DataFrame()
    summary: dict[str, Any] = {
        "windows": len(frame),
        "assessed": len(assessed),
        "insufficient_evidence": len(frame) - len(assessed),
    }
    if len(assessed) and "relative_error" in assessed:
        residuals = assessed.relative_error.dropna()
        if len(residuals):
            summary["mean_relative_error"] = float(residuals.mean())
            summary["mean_absolute_relative_error"] = float(residuals.abs().mean())
            summary["maximum_absolute_relative_error"] = float(residuals.abs().max())
    return summary


def _check_model_rates(model: dict[str, Any]) -> None:
    cases = model.get("cases")
    if not isinstance(cases, dict) or not cases:
        raise ValueError("frozen model requires nonempty case calibrations")
    for case in cases.values():
        rate = case.get("j_per_task")
        if (
            isinstance(rate, bool)
            or not isinstance(rate, (int, float))
            or not math.isfinite(rate)
            or rate <= 0
        ):
            raise ValueError("frozen j_per_task must be positive and finite")
        artifact = _calibration(case["calibration"])
        if rate != artifact.gain:
            raise ValueError("frozen j_per_task disagrees with its PR60 calibration gain")


def _case_statistics(report: pd.DataFrame, model: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Keep workload cases separate; SD describes repeat variability only."""
    rows = {}
    for case_id, calibration in model["cases"].items():
        subset = report[report.case_id == case_id]
        row = _metrics(subset)
        values = (
            subset.loc[subset.status == "assessed", "measured_j_per_task"].dropna().tolist()
            if "measured_j_per_task" in subset
            else []
        )
        row.update(
            n=len(values),
            mean_measured_j_per_task=mean(values) if values else None,
            stdev_measured_j_per_task=stdev(values) if len(values) > 1 else None,
            min_measured_j_per_task=min(values) if values else None,
            max_measured_j_per_task=max(values) if values else None,
            frozen_predicted_j_per_task=calibration["j_per_task"],
        )
        rows[case_id] = row
    return rows


def validate_results(
    results_path: str | Path,
    model_path: str | Path,
    output_dir: str | Path,
    meter_manifest_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate disjoint, later repeats against an already-frozen model.

    A server-AC meter yields its own J/task only. It never validates a board
    prediction or supplies a PSU efficiency implicitly. There is no hidden
    accuracy threshold: this routine reports residuals and evidence sufficiency.
    """
    source, model_file, output = Path(results_path), Path(model_path), Path(output_dir)
    results, model = _load_results(source, "validation"), _read(model_file)
    if (
        model.get("schema_version") != 1
        or model.get("model_kind") != "per-case-j-per-completed-task-v1"
    ):
        raise ValueError("unsupported frozen calibration model")
    _check_model_rates(model)
    if model.get("identity") != _identity(results):
        raise ValueError(
            "calibration identity changed: plan/configuration/workload/quality/topology/source"
        )
    if model.get("evidence_kind") != results["evidence_kind"]:
        raise ValueError("synthetic and measured evidence cannot be interchanged")
    if results.get("calibration_model_sha256") != _sha(model_file):
        raise ValueError("validation was not bound to this frozen calibration model")
    frozen = utc(model["frozen_at_utc"])
    trained_ids = {w for case in model["cases"].values() for w in case["calibration_windows"]}
    training = [
        interval
        for case in model["cases"].values()
        for interval in case["calibration"]["training_windows"]
    ]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    failures: list[dict[str, Any]] = []
    for window in results["windows"]:
        if window["case_id"] not in model["cases"]:
            raise ValueError("held-out case has no frozen calibration")
        if window["window_id"] in trained_ids:
            raise ValueError("held-out window_id reuses calibration evidence")
        if reason := _reason(window):
            failures.append(
                {
                    "window_id": window["window_id"],
                    "case_id": window["case_id"],
                    "status": "insufficient_evidence",
                    "reason": reason,
                }
            )
            continue
        start, end = utc(window["start_utc"]), utc(window["end_utc"])
        if start < frozen:
            raise ValueError("held-out acquisition must start after the model was frozen")
        if any(start < utc(b) and end > utc(a) for a, b in training):
            raise ValueError("held-out window overlaps calibration evidence")
        grouped[window["case_id"]].append(window)
    # Also reject overlapping windows across different cases.
    ordered = sorted(
        (w for group in grouped.values() for w in group), key=lambda w: utc(w["start_utc"])
    )
    if any(
        utc(a["end_utc"]) > utc(b["start_utc"]) for a, b in zip(ordered, ordered[1:], strict=False)
    ):
        raise ValueError("held-out windows overlap")
    meter = _load_meter(Path(meter_manifest_path), results) if meter_manifest_path else None
    output.mkdir(parents=True, exist_ok=False)
    reports = []
    for index, (case, windows) in enumerate(grouped.items()):
        run, traces, predictions = _campaign(results, case, windows)
        calibration = _calibration(model["cases"][case]["calibration"])
        report = validate_campaign(run, traces, predictions, calibration=calibration)
        report["case_id"] = case
        report["uncertainty_kwh"] = None
        report["uncertainty_status"] = NVML_UNCERTAINTY
        report["comparison_kind"] = "internal_nvml_held_out_repeat_prediction"
        reports.append(report)
        campaign_path = write_campaign(output / f"nvml-case-{index:03d}", run, traces, predictions)
        campaign = _read(campaign_path)
        campaign["adapter_note"] = (
            "Derived NVML window integrals, not raw acquisition. Capture uncertainty zeros are "
            "arithmetic placeholders; instrument uncertainty is unknown. Use calibration.json "
            "with PR60 validate_campaign for the same calibrated predictions."
        )
        campaign_path.write_text(
            json.dumps(campaign, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        _write(campaign_path.parent / "calibration.json", asdict(calibration))
    if failures:
        reports.append(pd.DataFrame(failures))
    report = pd.concat(reports, ignore_index=True) if reports else pd.DataFrame()
    report.to_csv(output / "nvml-held-out.csv", index=False)
    case_statistics = _case_statistics(report, model)
    pd.DataFrame(
        [{"case_id": case, **statistics} for case, statistics in case_statistics.items()]
    ).to_csv(output / "case-summary.csv", index=False)
    summary: dict[str, Any] = {
        "schema_version": 1,
        "evidence_kind": results["evidence_kind"],
        "model_sha256": _sha(model_file),
        "results_sha256": _sha(source),
        "internal_nvml": _metrics(report),
        "cases": case_statistics,
        "repeat_variability_note": (
            "Sample standard deviation across held-out repeats of the same case; "
            "not meter uncertainty or a confidence interval. Null means fewer than two repeats."
        ),
        "aggregate_error_note": "Overall residuals mix cases; interpret the per-case results.",
        "independent_validation": "not_supplied",
        "uncertainty_status": NVML_UNCERTAINTY,
        "limits": "Held-out repeats of the same case; no generalization or accuracy certification",
    }
    if meter:
        manifest, trace = meter
        independent = _external_rows(results, model, trace, manifest, output)
        if failures:
            independent = pd.concat([independent, pd.DataFrame(failures)], ignore_index=True)
        independent.to_csv(output / "independent-meter.csv", index=False)
        summary["independent_meter"] = _metrics(independent)
        summary["independent_meter"]["boundary"] = trace.capture.boundary
        summary["independent_meter"]["scope_id"] = trace.capture.scope_id
        if (
            not summary["independent_meter"]["assessed"]
            or summary["independent_meter"]["insufficient_evidence"]
        ):
            summary["independent_validation"] = "insufficient_evidence"
        else:
            summary["independent_validation"] = (
                "gpu_board_residuals_reported"
                if trace.capture.boundary == "gpu_board"
                else "not_applicable_server_ac_is_a_different_boundary"
            )
        summary["meter_manifest_sha256"] = _sha(Path(meter_manifest_path))  # type: ignore[arg-type]
    _write(output / "validation-summary.json", summary)
    return summary
