"""Offline paired-meter import/export and adapter for the existing GPUTrace."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.gpu import GPUTrace
from datacenter_simulator.models.measurement_validation import (
    CaptureSpec,
    EnergyPrediction,
    MeasurementPoint,
    MeasurementRun,
    MeasurementWindow,
    utc,
)


@dataclass
class MeterTrace:
    capture: CaptureSpec
    samples: pd.DataFrame

    def __post_init__(self) -> None:
        frame = self.samples.copy()
        if "timestamp" not in frame or frame.empty:
            raise ValueError("trace requires timestamped observations")
        frame["timestamp"] = pd.to_datetime([utc(str(t)) for t in frame.timestamp], utc=True)
        if frame.timestamp.duplicated().any() or not frame.timestamp.is_monotonic_increasing:
            raise ValueError("meter timestamps must strictly increase")
        column = "energy_kwh" if self.capture.interpretation == "energy_counter" else "power_kw"
        if column not in frame:
            raise ValueError(f"trace requires {column}")
        values = frame[column].to_numpy(dtype=float)
        if np.isinf(values).any():
            raise ValueError("infinite observations are invalid; NaN means unavailable")
        if self.capture.interpretation == "energy_counter":
            if np.any(np.diff(values) < 0):
                raise ValueError("counter reset; split the trace, never integrate through a reset")
        if self.capture.interpretation == "interval_average":
            if "duration_s" not in frame:
                raise ValueError("interval averages require explicit duration_s")
            dt = frame.duration_s.to_numpy(dtype=float)
            if not np.isfinite(dt).all() or np.any(dt <= 0):
                raise ValueError("interval durations must be positive and finite")
            times = (frame.timestamp - frame.timestamp.iloc[0]).dt.total_seconds().to_numpy()
            if np.any(times[:-1] + dt[:-1] > times[1:] + 1e-9):
                raise ValueError("overlapping intervals cannot be integrated")
        elif len(frame) < 2:
            raise ValueError("point/counter traces require at least two observations")
        self.samples = frame


def from_gpu_trace(trace: GPUTrace, capture: CaptureSpec) -> MeterTrace:
    """Reuse GPUTrace counter preference, reset rejection and gap handling.

    Converts validated intervals for ENERGY comparisons. The adapter does not
    turn NVML point samples into evidence of high-bandwidth transient response.
    """
    if capture.interpretation != "interval_average":
        raise ValueError("GPUTrace energy adapter produces interval_average data")
    if capture.boundary != trace.metadata["boundary"]:
        raise ValueError("GPUTrace and capture measurement boundaries differ")
    intervals = trace.intervals(max_gap_s=capture.max_gap_s)
    intervals["timestamp"] = trace.samples.timestamp.iloc[0] + pd.to_timedelta(
        intervals.time_s, unit="s"
    )
    return MeterTrace(capture, intervals)


def write_campaign(
    directory: str | Path,
    run: MeasurementRun,
    traces: list[MeterTrace],
    predictions: list[EnergyPrediction],
) -> Path:
    """Persist replay inputs as UTC CSVs and a versioned JSON manifest."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entries = []
    for i, trace in enumerate(traces):
        name = f"meter-{i:03d}.csv"
        trace.samples.to_csv(directory / name, index=False)
        entries.append({"capture": asdict(trace.capture), "file": name})
    payload = {
        "schema_version": 1,
        "run": asdict(run),
        "traces": entries,
        "predictions": [asdict(p) for p in predictions],
    }
    path = directory / "campaign.json"
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    return path


def read_campaign(
    path: str | Path,
) -> tuple[MeasurementRun, list[MeterTrace], list[EnergyPrediction]]:
    path = Path(path)
    payload: dict[str, Any] = json.loads(path.read_text())
    if payload.get("schema_version") != 1:
        raise ValueError("unsupported campaign schema_version")
    raw = dict(payload["run"])
    raw["points"] = tuple(MeasurementPoint(**p) for p in raw["points"])
    raw["windows"] = tuple(MeasurementWindow(**w) for w in raw["windows"])
    run = MeasurementRun(**raw)
    traces = []
    for item in payload["traces"]:
        file = Path(item["file"])
        if file.name != str(file) or file.is_absolute():
            raise ValueError("meter files must be local basenames")
        traces.append(MeterTrace(CaptureSpec(**item["capture"]), pd.read_csv(path.parent / file)))
    return run, traces, [EnergyPrediction(**p) for p in payload["predictions"]]
