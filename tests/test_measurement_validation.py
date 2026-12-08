"""Independent arithmetic, held-out evidence and acquisition failure fixtures."""

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.connectors.gpu import GPUTrace
from datacenter_simulator.connectors.measurement_validation import (
    MeterTrace,
    from_gpu_trace,
    read_campaign,
    write_campaign,
)
from datacenter_simulator.methods.measurement_validation import (
    assess_response,
    calibrate_boundary,
    integrate_meter,
    nonoverlapping_total,
    validate_campaign,
)
from datacenter_simulator.models.measurement_validation import (
    CaptureSpec,
    EnergyPrediction,
    MeasurementPoint,
    MeasurementRun,
    MeasurementWindow,
    ReserveObservation,
    ResponseCriteria,
)

ORIGIN = pd.Timestamp("2026-01-01T00:00:00Z")


def stamp(seconds):
    return (ORIGIN + pd.Timedelta(seconds=seconds)).isoformat()


def capture(point="facility", interpretation="point_power", gap=1):
    boundary, scope = {
        "facility": ("facility", "site0"),
        "server": ("server_dc", "server0"),
        "board": ("gpu_board", "gpu0"),
    }[point]
    return CaptureSpec(
        point,
        interpretation,
        gap,
        0,
        "device-v1",
        "fw-v1",
        "control-v1",
        100,
        boundary=boundary,
        scope_id=scope,
    )


def campaign():
    points = (
        MeasurementPoint("board", "gpu_board", "gpu0", "synthetic", "server"),
        MeasurementPoint("server", "server_dc", "server0", "synthetic", "facility"),
        MeasurementPoint("facility", "facility", "site0", "synthetic"),
    )
    windows = (
        MeasurementWindow("train", stamp(0), stamp(10), "calibration", 100),
        MeasurementWindow("held-out", stamp(10), stamp(20), "validation", 80),
    )
    run = MeasurementRun(
        "run1",
        "work",
        "config",
        "quality",
        "topology",
        points,
        windows,
        "synthetic 25 C, fixed workload quality",
    )
    traces, predictions = [], []
    for point, power in zip(points, (0.1, 0.2, 0.25), strict=True):
        times = np.arange(20)
        values = np.full(20, power)
        if point.id == "facility":
            values[10:] = 0.275
        traces.append(
            MeterTrace(
                capture(point.id, "interval_average"),
                pd.DataFrame(
                    {"timestamp": [stamp(t) for t in times], "duration_s": 1.0, "power_kw": values}
                ),
            )
        )
        for w in windows:
            predictions.append(
                EnergyPrediction(
                    w.id,
                    point.id,
                    point.boundary,
                    point.scope_id,
                    power * 0.9 * 10 / 3600,
                    "synthetic model-v1",
                    "config",
                    "quality",
                )
            )
    return run, traces, predictions


def response():
    t = np.linspace(-1, 2.5, 351)
    p = 5 + np.interp(t, [-1, 0.1, 0.2, 2, 2.1, 2.5], [0, 0, 10, 10, 0, 0])
    trace = MeterTrace(
        capture(gap=0.02), pd.DataFrame({"timestamp": [stamp(s) for s in t], "power_kw": p})
    )
    criteria = ResponseCriteria(
        "pulse",
        "facility",
        stamp(-0.02),
        stamp(0),
        10,
        1,
        2,
        0.5,
        0.2,
        0.2,
        0.3,
        0.2,
        0.1,
        0.05,
        0.02,
        50,
        0.002,
        "device-v1",
        "fw-v1",
        "control-v1",
    )
    return criteria, trace


def test_complete_interval_averages_and_point_integrals_have_independent_units():
    trace = MeterTrace(
        capture(interpretation="interval_average", gap=10),
        pd.DataFrame(
            {"timestamp": [stamp(0), stamp(10)], "duration_s": [10, 10], "power_kw": [2, 4]}
        ),
    )
    result = integrate_meter(trace, stamp(0), stamp(20))
    assert result["energy_kwh"] == pytest.approx((2 * 10 + 4 * 10) / 3600)
    assert result["coverage"] == 1
    linear = MeterTrace(
        capture(gap=10), pd.DataFrame({"timestamp": [stamp(0), stamp(10)], "power_kw": [0, 10]})
    )
    assert integrate_meter(linear, stamp(2), stamp(8))["energy_kwh"] == pytest.approx(30 / 3600)


def test_counter_preference_resets_and_boundary_requirements():
    frame = pd.DataFrame(
        {"timestamp": [stamp(0), stamp(10), stamp(20)], "energy_kwh": [5, 5.01, 5.03]}
    )
    trace = MeterTrace(capture(interpretation="energy_counter", gap=10), frame)
    assert integrate_meter(trace, stamp(0), stamp(20))["energy_kwh"] == pytest.approx(0.03)
    assert integrate_meter(trace, stamp(1), stamp(20))["status"] == "insufficient_evidence"
    frame.loc[2, "energy_kwh"] = 0
    with pytest.raises(ValueError, match="counter reset"):
        MeterTrace(trace.capture, frame)


@pytest.mark.parametrize("missing", ["nan", "gap", "clock", "channel"])
def test_bad_evidence_does_not_become_a_successful_zero(missing):
    run, traces, predictions = campaign()
    if missing == "nan":
        traces[-1].samples.loc[5, "power_kw"] = np.nan
    elif missing == "gap":
        traces[-1].samples = traces[-1].samples.drop(5)
    elif missing == "clock":
        traces[-1].capture = replace(traces[-1].capture, clock_uncertainty_s=1)
    else:
        traces.pop()
    report = validate_campaign(run, traces, predictions)
    row = report[(report.point_id == "facility") & (report.window_id == "train")].iloc[0]
    assert row.status == "insufficient_evidence"
    if "energy_kwh" in row:
        assert pd.isna(row.energy_kwh)


def test_calibration_excludes_held_out_data_and_reports_boundary_energy_per_task():
    run, traces, predictions = campaign()
    raw = validate_campaign(run, traces, predictions)
    calibration = calibrate_boundary(run, raw, "facility")
    assert calibration.gain == pytest.approx(1 / 0.9)
    validated = validate_campaign(run, traces, predictions, calibration=calibration)
    held = validated[(validated.point_id == "facility") & (validated.role == "validation")].iloc[0]
    assert held.residual_kwh == pytest.approx((0.25 - 0.275) * 10 / 3600)
    assert held.measured_j_per_task == pytest.approx(275 * 10 / 80)
    assert not validated.loc[validated.role == "calibration", "calibration_applied"].any()
    assert len(calibration.evidence_digest) == 64
    with pytest.raises(ValueError, match="different or unknown"):
        calibrate_boundary(replace(run, id="different"), raw, "facility")


def test_calibration_cannot_cross_identity_or_training_time():
    run, traces, predictions = campaign()
    calibration = calibrate_boundary(run, validate_campaign(run, traces, predictions), "facility")
    with pytest.raises(ValueError, match="configuration"):
        validate_campaign(
            replace(run, topology_hash="new"), traces, predictions, calibration=calibration
        )
    with pytest.raises(ValueError, match="overlaps calibration"):
        validate_campaign(
            replace(run, windows=(replace(run.windows[0], role="validation"),)),
            traces,
            predictions[:0],
            calibration=calibration,
        )
    changed = list(traces)
    changed[-1] = MeterTrace(replace(traces[-1].capture, firmware_hash="new"), traces[-1].samples)
    with pytest.raises(ValueError, match="firmware"):
        validate_campaign(run, changed, predictions, calibration=calibration)


def test_parent_and_child_are_never_summed_and_boundaries_cannot_be_substituted():
    run, traces, predictions = campaign()
    report = validate_campaign(run, traces, predictions)
    with pytest.raises(ValueError, match="nested"):
        nonoverlapping_total(run, report, "train", ("board", "facility"))
    assert nonoverlapping_total(run, report, "train", ("facility",)) == pytest.approx(
        0.25 * 10 / 3600
    )
    predictions[0] = replace(predictions[0], boundary="server_ac")
    with pytest.raises(ValueError, match="boundary/scope"):
        validate_campaign(run, traces, predictions)


def test_manifest_rejects_overlap_cycles_and_unknown_meter_parents():
    run, _, _ = campaign()
    with pytest.raises(ValueError, match="overlap"):
        replace(run, windows=(run.windows[0], replace(run.windows[1], start_utc=stamp(9))))
    for parent in ("absent", "board"):
        with pytest.raises(ValueError, match="acyclic"):
            replace(run, points=(*run.points[:-1], replace(run.points[-1], parent_id=parent)))


def test_meter_scope_change_and_duplicate_prediction_are_rejected():
    run, traces, predictions = campaign()
    with pytest.raises(ValueError, match="duplicate"):
        validate_campaign(run, traces, predictions + predictions[:1])
    traces[-1].capture = replace(traces[-1].capture, scope_id="other-site")
    with pytest.raises(ValueError, match="scope/boundary changed"):
        validate_campaign(run, traces, predictions)


def test_declared_instrument_and_clock_uncertainty_bounds():
    trace = MeterTrace(
        replace(
            capture(gap=10),
            relative_uncertainty=0.01,
            absolute_uncertainty_kw=0.1,
            clock_uncertainty_s=0.02,
        ),
        pd.DataFrame({"timestamp": [stamp(0), stamp(10)], "power_kw": [10, 10]}),
    )
    result = integrate_meter(trace, stamp(0), stamp(10))
    expected = (100 * 0.01 + 0.1 * 10 + 2 * 0.02 * 10) / 3600
    assert result["uncertainty_kwh"] == pytest.approx(expected)


def test_offline_export_and_replay_preserve_independent_results(tmp_path):
    from datacenter_simulator.analysis.measurement_validation import measurement_study

    first = measurement_study(tmp_path / "first")
    second = measurement_study(
        tmp_path / "second", tmp_path / "first/inputs/campaign.json", calibration_point="facility"
    )
    pd.testing.assert_frame_equal(first["raw"], second["raw"])
    assert first["summary"]["response"]["status"] == "pass"
    assert first["summary"]["insufficient_bandwidth_response"]["status"] == "insufficient_evidence"


def test_campaign_round_trip(tmp_path):
    run, traces, predictions = campaign()
    path = write_campaign(tmp_path, run, traces, predictions)
    restored, imported, expected = read_campaign(path)
    assert restored == run
    assert expected == predictions
    pd.testing.assert_frame_equal(
        validate_campaign(run, traces, predictions), validate_campaign(restored, imported, expected)
    )


def test_existing_gpu_trace_adapter_retains_counter_integration():
    frame = pd.DataFrame(
        {
            "timestamp": [stamp(0), stamp(1), stamp(2)],
            "elapsed_s": [0.0, 1.0, 2.0],
            "energy_j": [0.0, 100.0, 250.0],
            "power_w": [999.0, 999.0, 999.0],
        }
    )
    gpu = GPUTrace(
        frame,
        {
            "schema_version": 1,
            "kind": "synthetic",
            "boundary": "gpu_board",
            "source": "fixture",
            "configuration": {"id": "a"},
            "software_versions": {"python": "test"},
        },
    )
    trace = from_gpu_trace(gpu, capture("board", "interval_average"))
    assert integrate_meter(trace, stamp(0), stamp(2))["energy_kwh"] == pytest.approx(250 / 3.6e6)


def test_known_delay_rise_recovery_and_sustained_response():
    criteria, trace = response()
    result = assess_response(criteria, trace)
    assert result["status"] == "pass", result
    assert result["metrics"]["command_delay_s"] == pytest.approx(0.11, abs=0.001)
    assert result["metrics"]["rise_s"] == pytest.approx(0.08, abs=0.001)
    assert result["metrics"]["request_to_command_s"] == pytest.approx(0.02)
    assert result["metrics"]["minimum_sustained_fraction"] == pytest.approx(1)
    assert result["metrics"]["saturation_observed"] is None


@pytest.mark.parametrize(
    "failure", ["bandwidth", "clock", "firmware", "sampling", "gap", "averages"]
)
def test_transient_insufficient_evidence_is_never_pass(failure):
    criteria, trace = response()
    if failure == "bandwidth":
        trace.capture = replace(trace.capture, bandwidth_hz=None)
    elif failure == "clock":
        trace.capture = replace(trace.capture, clock_uncertainty_s=0.1)
    elif failure == "firmware":
        trace.capture = replace(trace.capture, firmware_hash="unvalidated-v2")
    elif failure == "sampling":
        trace.samples = trace.samples.iloc[::10]
    elif failure == "gap":
        trace.samples.loc[112, "power_kw"] = np.nan
    else:
        trace.capture = replace(trace.capture, interpretation="interval_average")
        trace.samples["duration_s"] = 0.01
    result = assess_response(criteria, trace)
    assert result["status"] == "insufficient_evidence"
    assert result["reasons"]


def test_brief_peak_cannot_pass_sustained_requirement():
    criteria, trace = response()
    times = (trace.samples.timestamp - ORIGIN).dt.total_seconds()
    trace.samples.loc[(times > 0.5) & (times < 2), "power_kw"] = 5
    result = assess_response(criteria, trace)
    assert result["status"] == "fail"
    assert result["checks"]["sustained_tracking"] == "fail"


def test_reserve_must_be_observed_at_end_of_activation():
    criteria, trace = response()
    criteria = replace(criteria, min_remaining_reserve_kwh=5)
    assert assess_response(criteria, trace)["status"] == "insufficient_evidence"
    reserve = ReserveObservation(stamp(2), 4, "synthetic meter", 0.1)
    assert assess_response(criteria, trace, reserve=reserve)["status"] == "fail"
    assert (
        assess_response(criteria, trace, reserve=replace(reserve, usable_kwh=6))["status"] == "pass"
    )
    assert (
        assess_response(criteria, trace, reserve=replace(reserve, timestamp_utc=stamp(0)))["status"]
        == "insufficient_evidence"
    )


def test_signed_downward_response_and_uncertain_threshold():
    criteria, trace = response()
    trace.samples.power_kw = 20 - trace.samples.power_kw
    criteria = replace(criteria, target_delta_kw=-10)
    assert assess_response(criteria, trace)["status"] == "pass"
    borderline = replace(criteria, max_delay_s=0.11)
    assert (
        assess_response(borderline, trace)["checks"]["command_delay_s"] == "insufficient_evidence"
    )


@pytest.mark.parametrize("start,end", [(0, 5), (5, 10), (5, 15), (0, 15), (5, 20)])
def test_clipped_interval_averages_cannot_establish_exact_window_energy(start, end):
    # The first ten-second 1 kW average is compatible with 0 kW for five
    # seconds then 2 kW for five seconds, or the reverse. Either half is unknown.
    trace = MeterTrace(
        capture(interpretation="interval_average", gap=10),
        pd.DataFrame(
            {"timestamp": [stamp(0), stamp(10)], "duration_s": [10, 10], "power_kw": [1, 2]}
        ),
    )
    result = integrate_meter(trace, stamp(start), stamp(end))
    assert result["status"] == "insufficient_evidence"
    assert "clips an interval average" in result["reason"]
    assert result["energy_kwh"] is result["uncertainty_kwh"] is None


def test_signed_interval_energy_cannot_cancel_reading_uncertainty():
    trace = MeterTrace(
        replace(capture(interpretation="interval_average", gap=10), relative_uncertainty=0.1),
        pd.DataFrame(
            {"timestamp": [stamp(0), stamp(10)], "duration_s": [10, 10], "power_kw": [10, -10]}
        ),
    )
    result = integrate_meter(trace, stamp(0), stamp(20))
    assert result["energy_kwh"] == 0
    # Each reading can err in the same absolute direction by 1 kW for 10 s.
    assert result["uncertainty_kwh"] == pytest.approx(20 / 3600)


def test_zero_crossing_linear_trace_bounds_original_reading_errors():
    trace = MeterTrace(
        replace(capture(gap=10), relative_uncertainty=0.1),
        pd.DataFrame({"timestamp": [stamp(0), stamp(10)], "power_kw": [10, -10]}),
    )
    result = integrate_meter(trace, stamp(0), stamp(10))
    assert result["energy_kwh"] == 0
    # Original endpoints could both have +1 kW error; their linear error is
    # then +1 kW everywhere. No assumed fixed-gain cancellation is justified.
    assert result["uncertainty_kwh"] == pytest.approx(10 / 3600)


def test_calibration_rejects_changed_model_even_with_same_hardware_and_scope():
    run, traces, predictions = campaign()
    artifact = calibrate_boundary(run, validate_campaign(run, traces, predictions), "facility")
    assert artifact.model_reference == "synthetic model-v1"
    changed = [
        replace(p, model_reference="corrected-model-v2")
        if p.point_id == "facility" and p.window_id == "held-out"
        else p
        for p in predictions
    ]
    with pytest.raises(ValueError, match="model_reference mismatch"):
        validate_campaign(run, traces, changed, calibration=artifact)


def test_calibration_requires_unique_windows_from_one_originating_model():
    run, traces, predictions = campaign()
    training_run = replace(run, windows=tuple(replace(w, role="calibration") for w in run.windows))
    changed = [
        replace(p, model_reference="different-model")
        if p.point_id == "facility" and p.window_id == "held-out"
        else p
        for p in predictions
    ]
    with pytest.raises(ValueError, match="one originating model_reference"):
        calibrate_boundary(
            training_run, validate_campaign(training_run, traces, changed), "facility"
        )
    report = validate_campaign(run, traces, predictions)
    duplicate = pd.concat(
        [report, report.loc[(report.point_id == "facility") & (report.role == "calibration")]]
    )
    duplicate.attrs = report.attrs.copy()
    with pytest.raises(ValueError, match="unique calibration windows"):
        calibrate_boundary(run, duplicate, "facility")


def test_total_rejects_other_manifest_even_when_ids_and_windows_match():
    run, traces, predictions = campaign()
    report = validate_campaign(run, traces, predictions)
    other = replace(
        run,
        points=tuple(
            replace(p, scope_id="different-site") if p.id == "facility" else p for p in run.points
        ),
    )
    with pytest.raises(ValueError, match="different or unknown manifest"):
        nonoverlapping_total(other, report, "train", ("facility",))
    report.attrs.clear()
    with pytest.raises(ValueError, match="different or unknown manifest"):
        nonoverlapping_total(run, report, "train", ("facility",))


@pytest.mark.parametrize("alteration", ["scope", "duplicate", "nan"])
def test_total_requires_exact_unique_finite_selected_channels(alteration):
    run, traces, predictions = campaign()
    # Explicitly declare separate scopes, so parent/child rejection is not the
    # reason these malformed evidence rows fail.
    run = replace(run, points=tuple(replace(p, parent_id=None) for p in run.points))
    report = validate_campaign(run, traces, predictions)
    assert nonoverlapping_total(run, report, "train", ("board", "server")) == pytest.approx(
        3 / 3600
    )
    chosen = (report.window_id == "train") & (report.point_id == "server")
    if alteration == "scope":
        report.loc[chosen, "scope_id"] = "another-server"
    elif alteration == "duplicate":
        original = report.loc[(report.window_id == "train") & (report.point_id == "board")].iloc[0]
        for column in ("point_id", "scope_id", "boundary", "energy_kwh"):
            report.loc[chosen, column] = original[column]
    else:
        report.loc[chosen, "energy_kwh"] = np.nan
    with pytest.raises(ValueError, match="scope|unique|finite"):
        nonoverlapping_total(run, report, "train", ("board", "server"))


def near_threshold_response(*, reaches_target=True):
    criteria, original = response()
    t = np.arange(-100, 251) / 100
    peak = 10 if reaches_target else 1.03
    p = np.interp(t, [-1, 0, 0.1, 0.5, 0.6, 2, 2.1, 2.5], [0, 0, 1.03, 1.03, peak, peak, 0, 0])
    trace = MeterTrace(
        replace(original.capture, absolute_uncertainty_kw=0.04),
        pd.DataFrame({"timestamp": [stamp(s) for s in t], "power_kw": p}),
    )
    return replace(criteria, max_delay_s=0.2, max_rise_s=1, max_settling_s=0.8), trace


def test_amplitude_uncertainty_can_make_apparently_fast_onset_unresolved():
    criteria, trace = near_threshold_response()
    result = assess_response(criteria, trace)
    assert result["status"] == "insufficient_evidence"
    assert result["checks"]["command_delay_s"] == "insufficient_evidence"
    assert result["metrics"]["command_delay_s"] == pytest.approx(1 / 10.3, abs=1e-8)
    bounds = result["metrics"]["timing_bounds_s"]["command_delay_s"]
    # Response-minus-baseline error is bounded by 0.08 kW. Early crossing:
    # 0.92/10.3; latest crossing: 0.5 + (1.08-1.03)/89.7. Add one 10 ms gap.
    assert bounds["lower"] == pytest.approx(0.92 / 10.3 - 0.01, abs=1e-8)
    assert bounds["upper"] == pytest.approx(0.5 + 0.05 / 89.7 + 0.01, abs=1e-8)
    physical = trace.samples.copy()
    times = (physical.timestamp - ORIGIN).dt.total_seconds()
    physical.power_kw += np.where(times < 0, 0.04, -0.04)
    admissible = MeterTrace(replace(trace.capture, absolute_uncertainty_kw=0), physical)
    actual = assess_response(criteria, admissible)
    assert actual["checks"]["command_delay_s"] == "fail"
    assert bounds["lower"] <= actual["metrics"]["command_delay_s"] <= bounds["upper"]


def test_unwitnessed_crossing_uses_null_bound_and_strict_json():
    criteria, trace = near_threshold_response(reaches_target=False)
    result = assess_response(criteria, trace)
    assert result["metrics"]["timing_bounds_s"]["command_delay_s"]["upper"] is None
    assert result["checks"]["command_delay_s"] == "insufficient_evidence"
    assert result["checks"]["sustained_tracking"] == "fail"
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("endpoint_kw", [105, 5])
def test_activation_left_limit_cannot_hide_final_spike_or_lost_tracking(endpoint_kw):
    criteria, original = response()
    t = np.arange(-100, 251) / 100
    p = 5 + np.interp(t, [-1, 0.1, 0.2, 2, 2.1, 2.5], [0, 0, 10, 10, 0, 0])
    p[t == 2] = endpoint_kw
    trace = MeterTrace(
        original.capture, pd.DataFrame({"timestamp": [stamp(s) for s in t], "power_kw": p})
    )
    result = assess_response(criteria, trace)
    assert result["status"] == "fail"
    assert result["checks"]["sustained_tracking"] == "fail"
    if endpoint_kw == 105:
        # Linear interpolation is already 96 kW at 1.999 s while activation is on.
        assert np.interp(1.999, t, p) == pytest.approx(96)
        assert result["metrics"]["overshoot_fraction"] == pytest.approx(9)
        assert result["checks"]["overshoot"] == "fail"
    else:
        assert result["metrics"]["minimum_sustained_fraction"] == 0
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("direction", [1, -1])
def test_linear_step_timing_bounds_include_amplitude_and_both_crossing_errors(direction):
    criteria, trace = response()
    trace.capture = replace(trace.capture, absolute_uncertainty_kw=0.02)
    if direction == -1:
        trace.samples.power_kw = 20 - trace.samples.power_kw
        criteria = replace(criteria, target_delta_kw=-10)
    result = assess_response(criteria, trace)
    assert result["status"] == "pass"
    bounds = result["metrics"]["timing_bounds_s"]
    # 100 kW/s ramp; +/-0.04 kW change uncertainty moves each crossing 0.4 ms.
    # Acquisition contributes 10 ms per crossing, twice for a rise-time difference.
    assert bounds["command_delay_s"]["lower"] == pytest.approx(0.0996, abs=1e-8)
    assert bounds["command_delay_s"]["upper"] == pytest.approx(0.1204, abs=1e-8)
    assert bounds["rise_s"]["lower"] == pytest.approx(0.0592, abs=1e-8)
    assert bounds["rise_s"]["upper"] == pytest.approx(0.1008, abs=1e-8)
    assert bounds["settling_s"]["lower"] == pytest.approx(0.1846, abs=1e-8)
    assert bounds["settling_s"]["upper"] == pytest.approx(0.2054, abs=1e-8)
    assert bounds["recovery_s"]["lower"] == pytest.approx(0.0846, abs=1e-8)
    assert bounds["recovery_s"]["upper"] == pytest.approx(0.1054, abs=1e-8)
