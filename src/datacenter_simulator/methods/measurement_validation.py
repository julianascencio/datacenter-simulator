"""Independent boundary energy and transient evidence assessment.

No missing values are filled. Uncertainty values are conservative declared
instrument/clock bounds, not statistically estimated confidence intervals.
"""

import hashlib
import json
from dataclasses import asdict
from typing import Any

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.measurement_validation import MeterTrace
from datacenter_simulator.models.measurement_validation import (
    BoundaryCalibration,
    EnergyPrediction,
    MeasurementRun,
    ReserveObservation,
    ResponseCriteria,
    utc,
)


def integrate_meter(trace: MeterTrace, start_utc: str, end_utc: str) -> dict[str, Any]:
    """Integrate original intervals, linear point segments or bounded counters.

    A counter window needs actual counter readings at BOTH boundaries. A point
    trace uses linear interpolation only between valid, sufficiently close
    samples. No claim is made about unresolved peaks between those samples.
    """
    start, end = utc(start_utc), utc(end_utc)
    duration = (end - start).total_seconds()
    if duration <= 0:
        raise ValueError("integration window must have positive duration")
    f, c = trace.samples, trace.capture
    times = (f.timestamp - start).dt.total_seconds().to_numpy(dtype=float)
    counter = c.interpretation == "energy_counter"
    values = f["energy_kwh" if counter else "power_kw"].to_numpy(dtype=float)
    if counter and not all(np.any(np.isclose(times, t, atol=1e-9, rtol=0)) for t in (0, duration)):
        return {
            "status": "insufficient_evidence",
            "reason": "counter boundary readings missing",
            "coverage": 0.0,
            "energy_kwh": None,
            "uncertainty_kwh": None,
        }
    energy, coverage, peak = 0.0, 0.0, 0.0
    intervals = c.interpretation == "interval_average"
    count = len(times) if intervals else len(times) - 1
    for i in range(count):
        left = times[i]
        right = left + float(f.duration_s.iloc[i]) if intervals else times[i + 1]
        a, b = max(0.0, left), min(duration, right)
        if b <= a:
            continue
        if right - left > c.max_gap_s + 1e-9 or not np.isfinite(values[i]):
            continue
        if intervals:
            power = values[i]
            increment = power * (b - a) / 3600
            endpoint_peak = abs(power)
        elif not np.isfinite(values[i + 1]):
            continue
        elif counter:
            increment = (values[i + 1] - values[i]) * (b - a) / (right - left)
            endpoint_peak = abs(increment) * 3600 / (b - a)
        else:
            pa, pb = np.interp([a, b], [left, right], values[i : i + 2])
            increment = float((pa + pb) / 2 * (b - a) / 3600)
            endpoint_peak = max(abs(pa), abs(pb))
        energy += float(increment)
        coverage += b - a
        peak = max(peak, float(endpoint_peak))
    complete = abs(coverage - duration) <= max(1e-8, duration * 1e-9)
    uncertainty = (
        abs(energy) * c.relative_uncertainty
        + c.absolute_uncertainty_kw * duration / 3600
        + 2 * c.clock_uncertainty_s * peak / 3600
    )
    return {
        "status": "assessed" if complete else "insufficient_evidence",
        "reason": "" if complete else "missing samples, excessive gap or incomplete window",
        "coverage": min(1.0, coverage / duration),
        "energy_kwh": energy if complete else None,
        "uncertainty_kwh": uncertainty if complete else None,
    }


def validate_campaign(
    run: MeasurementRun,
    traces: list[MeterTrace],
    predictions: list[EnergyPrediction],
    *,
    calibration: BoundaryCalibration | None = None,
) -> pd.DataFrame:
    """Paired residuals at the SAME physical boundary and exact UTC window.

    Parent/child channels remain separate. Predictions must already include
    explicitly assumed or measured non-GPU consumption and conversion losses;
    the validator never fits away a missing electrical boundary conversion.
    """
    by_id = {t.capture.point_id: t for t in traces}
    points = {p.id: p for p in run.points}
    windows = {w.id: w for w in run.windows}
    predicted = {(p.window_id, p.point_id): p for p in predictions}
    if len(by_id) != len(traces) or len(predicted) != len(predictions):
        raise ValueError("duplicate trace or prediction identity")
    if not set(by_id) <= set(points):
        raise ValueError("trace has unknown measurement point")
    for identity, observation in by_id.items():
        point = points[identity]
        if (observation.capture.boundary, observation.capture.scope_id) != (
            point.boundary,
            point.scope_id,
        ):
            raise ValueError("meter scope/boundary changed relative to manifest")
    for p in predictions:
        if p.point_id not in points or p.window_id not in windows:
            raise ValueError("prediction references unknown window/point")
        point = points[p.point_id]
        if (p.boundary, p.scope_id) != (point.boundary, point.scope_id):
            raise ValueError("prediction measurement boundary/scope mismatch")
        if (p.configuration_hash, p.quality_hash) != (run.configuration_hash, run.quality_hash):
            raise ValueError("prediction configuration/quality mismatch")
    if calibration is not None:
        if calibration.run_identity != run.identity or calibration.point_id not in points:
            raise ValueError("calibration configuration/workload/quality/topology mismatch")
        point = points[calibration.point_id]
        if (calibration.boundary, calibration.scope_id) != (point.boundary, point.scope_id):
            raise ValueError("calibration boundary mismatch")
        capture = by_id.get(calibration.point_id)
        if capture is None or calibration.capture_identity != (
            capture.capture.device_hash,
            capture.capture.firmware_hash,
            capture.capture.control_hash,
        ):
            raise ValueError("calibration device/firmware/control identity mismatch")
        for w in run.windows:
            if w.role == "validation" and any(
                utc(w.start_utc) < utc(end) and utc(w.end_utc) > utc(start)
                for start, end in calibration.training_windows
            ):
                raise ValueError("validation window overlaps calibration evidence")
    rows = []
    for window in run.windows:
        for point in run.points:
            row: dict[str, Any] = {
                "window_id": window.id,
                "point_id": point.id,
                "boundary": point.boundary,
                "scope_id": point.scope_id,
                "role": window.role,
                "completed_tasks": window.completed_tasks,
                "evidence_kind": point.evidence_kind,
                "status": "insufficient_evidence",
                "coverage": 0.0,
                "calibration_applied": False,
            }
            trace, pred = by_id.get(point.id), predicted.get((window.id, point.id))
            if trace is None or pred is None:
                row["reason"] = "missing measured channel or prediction"
            elif trace.capture.clock_uncertainty_s > run.max_clock_uncertainty_s:
                row["reason"] = "clock uncertainty exceeds paired-run requirement"
            else:
                row.update(integrate_meter(trace, window.start_utc, window.end_utc))
                estimate = pred.energy_kwh
                if calibration and window.role == "validation" and point.id == calibration.point_id:
                    estimate *= calibration.gain
                    row["calibration_applied"] = True
                row["predicted_kwh"] = estimate
                row["model_reference"] = pred.model_reference
                if row["status"] == "assessed":
                    measured = row["energy_kwh"]
                    row.update(
                        residual_kwh=estimate - measured,
                        relative_error=(estimate - measured) / abs(measured)
                        if measured != 0
                        else None,
                        measured_j_per_task=measured * 3.6e6 / window.completed_tasks,
                        predicted_j_per_task=estimate * 3.6e6 / window.completed_tasks,
                    )
            rows.append(row)
    report = pd.DataFrame(rows)
    report.attrs["run_digest"] = hashlib.sha256(
        json.dumps(asdict(run), sort_keys=True).encode()
    ).hexdigest()
    report.attrs["capture_identity"] = {
        key: (t.capture.device_hash, t.capture.firmware_hash, t.capture.control_hash)
        for key, t in by_id.items()
    }
    return report


def calibrate_boundary(
    run: MeasurementRun, report: pd.DataFrame, point_id: str
) -> BoundaryCalibration:
    """One positive multiplicative energy gain, trained only on declared windows.

    It is an auditable boundary correction, not a recovered PSU efficiency,
    component model or SDEA score. A different operating configuration needs
    new calibration evidence and independent validation windows.
    """
    point = next((p for p in run.points if p.id == point_id), None)
    if point is None:
        raise ValueError("unknown calibration point")
    digest_run = hashlib.sha256(json.dumps(asdict(run), sort_keys=True).encode()).hexdigest()
    if report.attrs.get("run_digest") != digest_run:
        raise ValueError("calibration report belongs to a different or unknown manifest")
    windows = [w for w in run.windows if w.role == "calibration"]
    selected = report[(report.point_id == point_id) & (report.role == "calibration")]
    if not windows or set(selected.window_id) != {w.id for w in windows}:
        raise ValueError("complete calibration windows required")
    if not (selected.status == "assessed").all() or selected.calibration_applied.any():
        raise ValueError("calibration needs original complete evidence")
    predicted, measured = float(selected.predicted_kwh.sum()), float(selected.energy_kwh.sum())
    if predicted <= 0 or measured <= 0:
        raise ValueError("gain calibration requires positive predicted and measured energy")
    digest = hashlib.sha256(
        (json.dumps(asdict(run), sort_keys=True) + selected.to_json(orient="records")).encode()
    ).hexdigest()
    return BoundaryCalibration(
        point_id,
        point.boundary,
        point.scope_id,
        measured / predicted,
        run.identity,
        tuple((w.start_utc, w.end_utc) for w in windows),
        digest,
        run.id,
        tuple(report.attrs["capture_identity"][point_id]),
    )


def nonoverlapping_total(
    run: MeasurementRun, report: pd.DataFrame, window_id: str, point_ids: tuple[str, ...]
) -> float:
    """Sum disjoint declared channels; reject nested or duplicate boundaries."""
    points = {p.id: p for p in run.points}
    if not point_ids or len(set(point_ids)) != len(point_ids) or not set(point_ids) <= set(points):
        raise ValueError("unique known point IDs required")
    for identity in point_ids:
        parent = points[identity].parent_id
        while parent is not None:
            if parent in point_ids:
                raise ValueError("nested meters overlap: parent already includes child energy")
            parent = points[parent].parent_id
    selected = report[(report.window_id == window_id) & report.point_id.isin(point_ids)]
    if len(selected) != len(point_ids) or not (selected.status == "assessed").all():
        raise ValueError("complete compatible measured channels required")
    return float(selected.energy_kwh.sum())


def assess_response(
    criteria: ResponseCriteria, trace: MeterTrace, *, reserve: ReserveObservation | None = None
) -> dict[str, Any]:
    """Offline step-response acceptance, with explicit capture limitations.

    Delay is command-to-10%, rise is 10-to-90%, settling is last entry into the
    declared target band, and recovery is last entry into the baseline band.
    Time estimates carry one acquisition gap plus twice clock uncertainty.
    A good energy trace alone cannot establish fast response or certification.
    """
    c, f = trace.capture, trace.samples
    result: dict[str, Any] = {
        "event_id": criteria.event_id,
        "point_id": criteria.point_id,
        "status": "insufficient_evidence",
        "metrics": {},
        "checks": {},
    }
    reasons = []
    if c.point_id != criteria.point_id:
        reasons.append("measurement point mismatch")
    if (c.device_hash, c.firmware_hash, c.control_hash) != (
        criteria.device_hash,
        criteria.firmware_hash,
        criteria.control_hash,
    ):
        reasons.append("device/firmware/control configuration changed")
    if c.interpretation != "point_power":
        reasons.append("transient response needs original point-power capture")
    if c.bandwidth_hz is None or c.bandwidth_hz < criteria.min_bandwidth_hz:
        reasons.append("insufficient or unknown acquisition bandwidth")
    if c.clock_uncertainty_s > criteria.max_clock_uncertainty_s:
        reasons.append("clock uncertainty exceeds response requirement")
    command = utc(criteria.command_utc)
    start = command - pd.Timedelta(seconds=criteria.baseline_s)
    end = command + pd.Timedelta(seconds=criteria.activation_s + criteria.recovery_window_s)
    # Include boundary brackets, and evaluate completeness before computing peaks.
    times = (f.timestamp - command).dt.total_seconds().to_numpy(dtype=float)
    selected = (times >= -criteria.baseline_s) & (
        times <= criteria.activation_s + criteria.recovery_window_s
    )
    selected_t = times[selected]
    if len(selected_t) < 3 or "power_kw" not in f:
        reasons.append("insufficient response observations")
    else:
        overlap = (times[:-1] < criteria.activation_s + criteria.recovery_window_s) & (
            times[1:] > -criteria.baseline_s
        )
        gaps = np.diff(times)[overlap]
        if np.any(gaps > min(c.max_gap_s, criteria.max_sample_interval_s) + 1e-9):
            reasons.append("sampling interval cannot resolve required response")
        evidence = integrate_meter(trace, start.isoformat(), end.isoformat())
        if evidence["status"] != "assessed":
            reasons.append(str(evidence["reason"]))
    if reasons:
        result["reasons"] = reasons
        return result
    values = f.power_kw.to_numpy(dtype=float)
    t = np.unique(
        np.concatenate(
            (
                selected_t,
                [
                    -criteria.baseline_s,
                    0.0,
                    criteria.activation_s,
                    criteria.activation_s + criteria.recovery_window_s,
                ],
            )
        )
    )
    p = np.interp(t, times, values)
    base = t < 0
    baseline = float(np.median(p[base]))
    if (
        float(np.ptp(p[base]))
        > abs(criteria.target_delta_kw) * criteria.tracking_tolerance_fraction
    ):
        result["reasons"] = ["pre-event baseline is not stationary within declared tracking band"]
        return result
    y = (p - baseline) / criteria.target_delta_kw
    active = (t >= 0) & (t < criteria.activation_s)
    ta, ya = t[active], y[active]
    timing_u = float(np.max(gaps) + 2 * c.clock_uncertainty_s)
    tolerance = criteria.tracking_tolerance_fraction

    def crossing(level: float) -> float | None:
        candidates = np.flatnonzero(ya >= level)
        if not len(candidates):
            return None
        i = int(candidates[0])
        if i == 0:
            return float(ta[i])
        return float(ta[i - 1] + (ta[i] - ta[i - 1]) * (level - ya[i - 1]) / (ya[i] - ya[i - 1]))

    onset, ninety = crossing(0.1), crossing(0.9)
    outside = np.flatnonzero(np.abs(ya - 1) > tolerance)
    settling = (
        float(ta[int(outside[-1]) + 1])
        if len(outside) and int(outside[-1]) + 1 < len(ta)
        else (None if len(outside) else 0.0)
    )
    post = t >= criteria.activation_s
    tr, yr = t[post] - criteria.activation_s, y[post]
    outside_post = np.flatnonzero(np.abs(yr) > tolerance)
    recovery = (
        float(tr[int(outside_post[-1]) + 1])
        if len(outside_post) and int(outside_post[-1]) + 1 < len(tr)
        else (None if len(outside_post) else 0.0)
    )
    hold = (t >= criteria.max_settling_s) & (t < criteria.activation_s)
    if np.count_nonzero(hold) < 2:
        result["reasons"] = ["insufficient observations in sustained-response window"]
        return result
    energy_result = integrate_meter(
        trace,
        command.isoformat(),
        (command + pd.Timedelta(seconds=criteria.activation_s)).isoformat(),
    )
    direction = 1 if criteria.target_delta_kw > 0 else -1
    energy = direction * (
        float(energy_result["energy_kwh"]) - baseline * criteria.activation_s / 3600
    )
    metrics: dict[str, Any] = {
        "baseline_kw": baseline,
        "command_delay_s": onset,
        "request_to_command_s": (command - utc(criteria.request_utc)).total_seconds(),
        "rise_s": ninety - onset if onset is not None and ninety is not None else None,
        "settling_s": settling,
        "recovery_s": recovery,
        "timing_uncertainty_s": timing_u,
        "overshoot_fraction": max(0.0, float(np.max(ya)) - 1),
        "minimum_sustained_fraction": float(np.min(y[hold])),
        "delivered_energy_kwh": energy,
        "saturation_observed": bool(f.loc[selected, "saturated"].any())
        if "saturated" in f
        else None,
    }
    checks: dict[str, str] = {}
    for name, limit in (
        ("command_delay_s", criteria.max_delay_s),
        ("rise_s", criteria.max_rise_s),
        ("settling_s", criteria.max_settling_s),
        ("recovery_s", criteria.max_recovery_s),
    ):
        value = metrics[name]
        checks[name] = (
            "fail"
            if value is None or value - timing_u > limit
            else "pass"
            if value + timing_u <= limit
            else "insufficient_evidence"
        )
    power_u = (
        2
        * (c.absolute_uncertainty_kw + float(np.max(np.abs(p))) * c.relative_uncertainty)
        / abs(criteria.target_delta_kw)
    )
    overshoot = metrics["overshoot_fraction"]
    checks["overshoot"] = (
        "fail"
        if overshoot - power_u > criteria.max_overshoot_fraction
        else "pass"
        if overshoot + power_u <= criteria.max_overshoot_fraction
        else "insufficient_evidence"
    )
    deviation = float(np.max(np.abs(y[hold] - 1)))
    checks["sustained_tracking"] = (
        "fail"
        if deviation - power_u > tolerance
        else "pass"
        if deviation + power_u <= tolerance
        else "insufficient_evidence"
    )
    if criteria.min_delivered_energy_kwh is not None:
        uncertainty = (
            float(energy_result["uncertainty_kwh"])
            + (c.absolute_uncertainty_kw + abs(baseline) * c.relative_uncertainty)
            * criteria.activation_s
            / 3600
        )
        checks["energy"] = (
            "fail"
            if energy + uncertainty < criteria.min_delivered_energy_kwh
            else "pass"
            if energy - uncertainty >= criteria.min_delivered_energy_kwh
            else "insufficient_evidence"
        )
    if criteria.min_remaining_reserve_kwh is not None:
        expected = command + pd.Timedelta(seconds=criteria.activation_s)
        if reserve is None or abs((utc(reserve.timestamp_utc) - expected).total_seconds()) > (
            criteria.max_sample_interval_s + c.clock_uncertainty_s
        ):
            checks["remaining_reserve"] = "insufficient_evidence"
        else:
            metrics["remaining_reserve_kwh"] = reserve.usable_kwh
            checks["remaining_reserve"] = (
                "fail"
                if reserve.usable_kwh + reserve.uncertainty_kwh < criteria.min_remaining_reserve_kwh
                else "pass"
                if reserve.usable_kwh - reserve.uncertainty_kwh
                >= criteria.min_remaining_reserve_kwh
                else "insufficient_evidence"
            )
    result.update(
        metrics=metrics,
        checks=checks,
        reasons=[],
        status="fail"
        if "fail" in checks.values()
        else "insufficient_evidence"
        if "insufficient_evidence" in checks.values()
        else "pass",
    )
    return result
