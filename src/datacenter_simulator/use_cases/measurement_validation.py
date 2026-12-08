"""Original synthetic paired-meter campaign; no equipment performance claims."""

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.measurement_validation import MeterTrace
from datacenter_simulator.models.gpu import server_terminal_power
from datacenter_simulator.models.measurement_validation import (
    CaptureSpec,
    EnergyPrediction,
    MeasurementPoint,
    MeasurementRun,
    MeasurementWindow,
    ResponseCriteria,
)


def synthetic_campaign() -> tuple[MeasurementRun, list[MeterTrace], list[EnergyPrediction]]:
    origin = pd.Timestamp("2026-01-01T00:00:00Z")
    index = pd.date_range(origin, periods=20, freq="s")
    board = pd.Series(np.repeat([0.1, 0.12], 10), index=index)
    other = pd.Series(0.05 + 0.01 * np.sin(np.arange(20)), index=index)
    actual_dc = (board + other) / 0.95
    predicted_dc = server_terminal_power(
        board, boundary="gpu_board", other_server_kw=other, internal_efficiency=0.97
    )
    # Held-out facility auxiliaries deliberately change. Calibration must not
    # fit these held-out observations or conceal the model's missing dynamics.
    facility = actual_dc / 0.98 + np.repeat([0.08, 0.12], 10)
    predicted_facility = predicted_dc / 0.98 + 0.08
    points = (
        MeasurementPoint("board", "gpu_board", "gpu0", "synthetic component meter", "server"),
        MeasurementPoint("other", "subsystem", "non-gpu0", "synthetic other components", "server"),
        MeasurementPoint("server", "server_dc", "server0", "synthetic server meter", "facility"),
        MeasurementPoint("facility", "facility", "site0", "synthetic site meter"),
    )
    windows = (
        MeasurementWindow(
            "calibration",
            origin.isoformat(),
            (origin + pd.Timedelta(seconds=10)).isoformat(),
            "calibration",
            100,
        ),
        MeasurementWindow(
            "held-out",
            (origin + pd.Timedelta(seconds=10)).isoformat(),
            (origin + pd.Timedelta(seconds=20)).isoformat(),
            "validation",
            120,
        ),
    )
    run = MeasurementRun(
        "synthetic-paired-run",
        "workload-v1",
        "hardware-v1",
        "quality-v1",
        "topology-v1",
        points,
        windows,
        "Synthetic 25 C; interval-held demand",
    )
    traces, predictions = [], []
    for point, measured, predicted in zip(
        points,
        (board, other, actual_dc, facility),
        (board, other, predicted_dc, predicted_facility),
        strict=True,
    ):
        capture = CaptureSpec(
            point.id,
            "interval_average",
            1,
            0.001,
            "meter-v1",
            "fw-v1",
            "control-v1",
            2,
            0.005,
            boundary=point.boundary,
            scope_id=point.scope_id,
        )
        traces.append(
            MeterTrace(
                capture,
                pd.DataFrame(
                    {"timestamp": index, "duration_s": 1.0, "power_kw": measured.to_numpy()}
                ),
            )
        )
        for i, window in enumerate(windows):
            predictions.append(
                EnergyPrediction(
                    window.id,
                    point.id,
                    point.boundary,
                    point.scope_id,
                    float(predicted.iloc[i * 10 : (i + 1) * 10].sum()) / 3600,
                    "declared 97% internal / 98% supply efficiency; 80 W facility auxiliaries",
                    run.configuration_hash,
                    run.quality_hash,
                )
            )
    return run, traces, predictions


def synthetic_response() -> tuple[ResponseCriteria, MeterTrace]:
    origin = pd.Timestamp("2026-01-01T00:00:01Z")
    t = np.linspace(-1, 2.5, 351)
    power = 5 + np.interp(t, [-1, 0.1, 0.2, 2, 2.1, 2.5], [0, 0, 10, 10, 0, 0])
    capture = CaptureSpec(
        "response-meter",
        "point_power",
        0.02,
        0.001,
        "synthetic-device",
        "fw-v1",
        "control-v1",
        100,
        boundary="facility",
        scope_id="synthetic-site",
    )
    trace = MeterTrace(
        capture,
        pd.DataFrame({"timestamp": origin + pd.to_timedelta(t, unit="s"), "power_kw": power}),
    )
    criteria = ResponseCriteria(
        "synthetic-step",
        capture.point_id,
        (origin - pd.Timedelta(seconds=0.02)).isoformat(),
        origin.isoformat(),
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
        capture.device_hash,
        capture.firmware_hash,
        capture.control_hash,
    )
    return criteria, trace
