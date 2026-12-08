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
from numpy.typing import NDArray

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
    samples. Interval averages must contribute their complete original intervals;
    clipped averages cannot establish a subwindow integral. No claim is made about
    unresolved peaks between point samples.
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
    energy, absolute_reading_energy, coverage, peak = 0.0, 0.0, 0.0, 0.0
    intervals = c.interpretation == "interval_average"
    count = len(times) if intervals else len(times) - 1
    for i in range(count):
        left = times[i]
        right = left + float(f.duration_s.iloc[i]) if intervals else times[i + 1]
        a, b = max(0.0, left), min(duration, right)
        if b <= a:
            continue
        if intervals and (a > left + 1e-9 or b < right - 1e-9):
            return {
                "status": "insufficient_evidence",
                "reason": "window clips an interval average; complete original intervals required",
                "coverage": min(1.0, coverage / duration),
                "energy_kwh": None,
                "uncertainty_kwh": None,
            }
        if right - left > c.max_gap_s + 1e-9 or not np.isfinite(values[i]):
            continue
        if intervals:
            power = values[i]
            increment = power * (b - a) / 3600
            endpoint_peak = abs(power)
            absolute_increment = abs(increment)
        elif not np.isfinite(values[i + 1]):
            continue
        elif counter:
            increment = (values[i + 1] - values[i]) * (b - a) / (right - left)
            endpoint_peak = abs(increment) * 3600 / (b - a)
            absolute_increment = abs(increment)
        else:
            pa, pb = np.interp([a, b], [left, right], values[i : i + 2])
            increment = float((pa + pb) / 2 * (b - a) / 3600)
            endpoint_peak = max(abs(pa), abs(pb))
            # Bound independent original reading errors before interpolation.
            # Interpolating absolute endpoint magnitudes is conservative even
            # when the nominal linear segment crosses zero between readings.
            aa, ab = np.interp([a, b], [left, right], np.abs(values[i : i + 2]))
            absolute_increment = float((aa + ab) / 2 * (b - a) / 3600)
        energy += float(increment)
        absolute_reading_energy += float(absolute_increment)
        coverage += b - a
        peak = max(peak, float(endpoint_peak))
    complete = abs(coverage - duration) <= max(1e-8, duration * 1e-9)
    uncertainty = (
        absolute_reading_energy * c.relative_uncertainty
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
        if any(
            p.point_id == calibration.point_id and p.model_reference != calibration.model_reference
            for p in predictions
        ):
            raise ValueError("calibration model_reference mismatch; fit a new model correction")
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
    if (
        not windows
        or len(selected) != len(windows)
        or set(selected.window_id) != {w.id for w in windows}
    ):
        raise ValueError("complete unique calibration windows required")
    if not ((selected.boundary == point.boundary) & (selected.scope_id == point.scope_id)).all():
        raise ValueError("calibration report boundary/scope mismatch")
    if selected.model_reference.nunique(dropna=False) != 1 or selected.model_reference.isna().any():
        raise ValueError("calibration requires one originating model_reference")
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
        str(selected.model_reference.iloc[0]),
    )


def nonoverlapping_total(
    run: MeasurementRun, report: pd.DataFrame, window_id: str, point_ids: tuple[str, ...]
) -> float:
    """Sum disjoint declared channels from this exact manifest and physical scope."""
    digest = hashlib.sha256(json.dumps(asdict(run), sort_keys=True).encode()).hexdigest()
    if report.attrs.get("run_digest") != digest:
        raise ValueError("total report belongs to a different or unknown manifest")
    window = next((w for w in run.windows if w.id == window_id), None)
    if window is None:
        raise ValueError("unknown total window")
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
    if (
        len(selected) != len(point_ids)
        or selected.point_id.duplicated().any()
        or set(selected.point_id) != set(point_ids)
        or not (selected.status == "assessed").all()
    ):
        raise ValueError("complete unique compatible measured channels required")
    for row in selected.to_dict("records"):
        point = points[str(row["point_id"])]
        if (row["boundary"], row["scope_id"], row["role"]) != (
            point.boundary,
            point.scope_id,
            window.role,
        ):
            raise ValueError("total report boundary/scope/window role mismatch")
    if not np.isfinite(selected.energy_kwh.to_numpy(dtype=float)).all():
        raise ValueError("total requires finite measured energy")
    return float(selected.energy_kwh.sum())


def _first_crossing(
    times: NDArray[np.float64], values: NDArray[np.float64], level: float
) -> float | None:
    """First crossing of a piecewise-linear curve, including both boundaries."""
    candidates = np.flatnonzero(values >= level)
    if not len(candidates):
        return None
    i = int(candidates[0])
    if i == 0:
        return float(times[0])
    return float(
        times[i - 1]
        + (times[i] - times[i - 1]) * (level - values[i - 1]) / (values[i] - values[i - 1])
    )


def _last_band_entry(
    times: NDArray[np.float64],
    lower: NDArray[np.float64],
    upper: NDArray[np.float64],
    band_lower: float,
    band_upper: float,
    *,
    require_all: bool = True,
) -> float | None:
    """Last entry after which every/any envelope value remains inside the band.

    Each of the two band constraints is linear between original capture nodes.
    Solve their roots separately: their maximum can have an interior kink.
    """
    low_violation = band_lower - (lower if require_all else upper)
    high_violation = (upper if require_all else lower) - band_upper
    outside = np.flatnonzero((low_violation > 0) | (high_violation > 0))
    if not len(outside):
        return float(times[0])
    i = int(outside[-1])
    if i == len(times) - 1:
        return None
    entries = [float(times[i])]
    for violation in (low_violation, high_violation):
        if violation[i] > 0:
            entries.append(
                float(
                    times[i]
                    + (times[i + 1] - times[i]) * violation[i] / (violation[i] - violation[i + 1])
                )
            )
    return max(entries)


def _time_bounds(
    earliest: float | None, latest: float | None, horizon: float, uncertainty: float
) -> tuple[float, float | None]:
    """None for the upper bound means right-censored, never JSON Infinity."""
    return (
        max(0.0, (horizon if earliest is None else earliest) - uncertainty),
        None if latest is None else latest + uncertainty,
    )


def _maximum_check(lower: float, upper: float | None, limit: float) -> str:
    if lower > limit:
        return "fail"
    if upper is not None and upper <= limit:
        return "pass"
    return "insufficient_evidence"


def assess_response(
    criteria: ResponseCriteria, trace: MeterTrace, *, reserve: ReserveObservation | None = None
) -> dict[str, Any]:
    """Offline step-response acceptance, with explicit capture limitations.

    Delay is command-to-10%, rise is 10-to-90%, settling is last entry into the
    declared target band, and recovery is last entry into the baseline band.
    Timing bounds propagate the declared sample-amplitude and baseline envelope,
    plus acquisition/clock uncertainty. The continuous linear capture's value at
    activation end is also its left limit. A good energy trace alone cannot
    establish fast response or certification.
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
                    criteria.max_settling_s,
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
    # Interpolate reading-error bounds before normalization. The median baseline
    # is Lipschitz in the largest pre-event reading error; no independent errors
    # or fixed gain/bias correlation is silently assumed to cancel.
    reading_u = np.interp(
        t, times, c.absolute_uncertainty_kw + np.abs(values) * c.relative_uncertainty
    )
    baseline_u = float(np.max(reading_u[base]))
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        y = (p - baseline) / criteria.target_delta_kw
        power_u = (reading_u + baseline_u) / abs(criteria.target_delta_kw)
        lower, upper = y - power_u, y + power_u
    if not all(np.isfinite(v).all() for v in (y, lower, upper)):
        result["reasons"] = ["response normalization exceeds finite numerical range"]
        return result
    # Linear interpolation is continuous. Its end value is the activation's
    # left limit too, so no final segment can hide overshoot or loss of tracking.
    active = (t >= 0) & (t <= criteria.activation_s)
    ta, ya = t[active], y[active]
    la, ua = lower[active], upper[active]
    timing_u = float(np.max(gaps) + 2 * c.clock_uncertainty_s)
    tolerance = criteria.tracking_tolerance_fraction
    onset, ninety = _first_crossing(ta, ya, 0.1), _first_crossing(ta, ya, 0.9)
    onset_earliest, onset_latest = _first_crossing(ta, ua, 0.1), _first_crossing(ta, la, 0.1)
    ninety_earliest, ninety_latest = _first_crossing(ta, ua, 0.9), _first_crossing(ta, la, 0.9)
    settling = _last_band_entry(ta, ya, ya, 1 - tolerance, 1 + tolerance)
    settling_earliest = _last_band_entry(
        ta, la, ua, 1 - tolerance, 1 + tolerance, require_all=False
    )
    settling_latest = _last_band_entry(ta, la, ua, 1 - tolerance, 1 + tolerance)
    post = t >= criteria.activation_s
    tr, yr = t[post] - criteria.activation_s, y[post]
    lr, ur = lower[post], upper[post]
    recovery = _last_band_entry(tr, yr, yr, -tolerance, tolerance)
    recovery_earliest = _last_band_entry(tr, lr, ur, -tolerance, tolerance, require_all=False)
    recovery_latest = _last_band_entry(tr, lr, ur, -tolerance, tolerance)
    timing_bounds = {
        "command_delay_s": _time_bounds(
            onset_earliest, onset_latest, criteria.activation_s, timing_u
        ),
        "rise_s": (
            max(
                0.0,
                (criteria.activation_s if ninety_earliest is None else ninety_earliest)
                - onset_latest
                - 2 * timing_u,
            )
            if onset_latest is not None
            else 0.0,
            max(0.0, ninety_latest - onset_earliest + 2 * timing_u)
            if ninety_latest is not None and onset_earliest is not None
            else None,
        ),
        "settling_s": _time_bounds(
            settling_earliest, settling_latest, criteria.activation_s, timing_u
        ),
        "recovery_s": _time_bounds(
            recovery_earliest, recovery_latest, criteria.recovery_window_s, timing_u
        ),
    }
    hold = (t >= criteria.max_settling_s) & (t <= criteria.activation_s)
    original_hold = (selected_t >= criteria.max_settling_s) & (selected_t <= criteria.activation_s)
    if np.count_nonzero(original_hold) < 2:
        result["reasons"] = ["insufficient original observations in sustained-response window"]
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
    if not np.isfinite(energy):
        result["reasons"] = ["response energy exceeds finite numerical range"]
        return result
    metrics: dict[str, Any] = {
        "baseline_kw": baseline,
        "baseline_uncertainty_kw": baseline_u,
        "command_delay_s": onset,
        "request_to_command_s": (command - utc(criteria.request_utc)).total_seconds(),
        "rise_s": ninety - onset if onset is not None and ninety is not None else None,
        "settling_s": settling,
        "recovery_s": recovery,
        "timing_uncertainty_s": timing_u,
        "timing_bounds_s": {
            name: {"lower": bounds[0], "upper": bounds[1]} for name, bounds in timing_bounds.items()
        },
        "maximum_normalized_power_uncertainty": float(np.max(power_u)),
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
        checks[name] = _maximum_check(*timing_bounds[name], limit)
    checks["overshoot"] = _maximum_check(
        max(0.0, float(np.max(la)) - 1),
        max(0.0, float(np.max(ua)) - 1),
        criteria.max_overshoot_fraction,
    )
    minimum_deviation = max(0.0, float(np.max(lower[hold] - 1)), float(np.max(1 - upper[hold])))
    maximum_deviation = float(np.max(np.maximum(np.abs(lower[hold] - 1), np.abs(upper[hold] - 1))))
    checks["sustained_tracking"] = _maximum_check(minimum_deviation, maximum_deviation, tolerance)
    if criteria.min_delivered_energy_kwh is not None:
        uncertainty = (
            float(energy_result["uncertainty_kwh"]) + baseline_u * criteria.activation_s / 3600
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
