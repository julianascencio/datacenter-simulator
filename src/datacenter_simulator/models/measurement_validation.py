"""Paired-meter evidence contracts and explicitly supplied acceptance criteria.

These records do not prescribe a standard or certify equipment. Timestamps are
UTC, power is kW and energy is kWh; signed power is positive into the boundary.
"""

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd

from datacenter_simulator.models.devices import finite, fraction
from datacenter_simulator.models.telemetry import text_id


def utc(value: str) -> pd.Timestamp:
    result = pd.Timestamp(value)
    if pd.isna(result) or result.tzinfo is None:
        raise ValueError("measurement timestamps must be timezone aware")
    return result.tz_convert("UTC")


@dataclass(frozen=True)
class MeasurementPoint:
    id: str
    boundary: Literal["gpu_board", "server_dc", "server_ac", "subsystem", "facility"]
    scope_id: str
    source: str
    parent_id: str | None = None
    evidence_kind: Literal["measured", "imported", "synthetic"] = "synthetic"

    def __post_init__(self) -> None:
        for value in (self.id, self.scope_id, self.source):
            text_id(value)
        if self.boundary not in {"gpu_board", "server_dc", "server_ac", "subsystem", "facility"}:
            raise ValueError("unknown electrical measurement boundary")
        if self.evidence_kind not in {"measured", "imported", "synthetic"}:
            raise ValueError("unknown evidence kind")
        if self.parent_id is not None:
            text_id(self.parent_id)


@dataclass(frozen=True)
class CaptureSpec:
    point_id: str
    interpretation: Literal["point_power", "interval_average", "energy_counter"]
    max_gap_s: float
    clock_uncertainty_s: float
    device_hash: str
    firmware_hash: str
    control_hash: str
    bandwidth_hz: float | None = None
    relative_uncertainty: float = 0.0
    absolute_uncertainty_kw: float = 0.0
    boundary: str = field(kw_only=True)
    scope_id: str = field(kw_only=True)

    def __post_init__(self) -> None:
        for value in (self.point_id, self.device_hash, self.firmware_hash, self.control_hash):
            text_id(value)
        text_id(self.boundary)
        text_id(self.scope_id)
        if self.interpretation not in {"point_power", "interval_average", "energy_counter"}:
            raise ValueError("unknown sample interpretation")
        finite("max_gap_s", self.max_gap_s, strict=True)
        finite("clock_uncertainty_s", self.clock_uncertainty_s)
        finite("absolute_uncertainty_kw", self.absolute_uncertainty_kw)
        fraction("relative_uncertainty", self.relative_uncertainty)
        if self.bandwidth_hz is not None:
            finite("bandwidth_hz", self.bandwidth_hz, strict=True)


@dataclass(frozen=True)
class MeasurementWindow:
    id: str
    start_utc: str
    end_utc: str
    role: Literal["calibration", "validation"]
    completed_tasks: float

    def __post_init__(self) -> None:
        text_id(self.id)
        if utc(self.end_utc) <= utc(self.start_utc):
            raise ValueError("measurement window must have positive duration")
        if self.role not in {"calibration", "validation"}:
            raise ValueError("window must be calibration or validation")
        finite("completed_tasks", self.completed_tasks, strict=True)


@dataclass(frozen=True)
class MeasurementRun:
    id: str
    workload_hash: str
    configuration_hash: str
    quality_hash: str
    topology_hash: str
    points: tuple[MeasurementPoint, ...]
    windows: tuple[MeasurementWindow, ...]
    operating_conditions: str
    max_clock_uncertainty_s: float = 0.1

    def __post_init__(self) -> None:
        for value in (
            self.id,
            self.workload_hash,
            self.configuration_hash,
            self.quality_hash,
            self.topology_hash,
            self.operating_conditions,
        ):
            text_id(value)
        finite("max_clock_uncertainty_s", self.max_clock_uncertainty_s)
        points = {p.id: p for p in self.points}
        if not points or len(points) != len(self.points):
            raise ValueError("measurement points must be nonempty and uniquely identified")
        if len({(p.boundary, p.scope_id) for p in self.points}) != len(self.points):
            raise ValueError("duplicate boundary/scope; declare one authoritative meter")
        for point in self.points:
            seen = {point.id}
            parent = point.parent_id
            while parent is not None:
                if parent not in points or parent in seen:
                    raise ValueError("measurement containment must be acyclic with known parents")
                seen.add(parent)
                parent = points[parent].parent_id
        if not self.windows or len({w.id for w in self.windows}) != len(self.windows):
            raise ValueError("windows must be nonempty and uniquely identified")
        ordered = sorted(self.windows, key=lambda w: utc(w.start_utc))
        if any(
            utc(a.end_utc) > utc(b.start_utc) for a, b in zip(ordered, ordered[1:], strict=False)
        ):
            raise ValueError("calibration and validation windows must not overlap")

    @property
    def identity(self) -> tuple[str, str, str, str]:
        return (self.workload_hash, self.configuration_hash, self.quality_hash, self.topology_hash)


@dataclass(frozen=True)
class EnergyPrediction:
    window_id: str
    point_id: str
    boundary: str
    scope_id: str
    energy_kwh: float
    model_reference: str
    configuration_hash: str
    quality_hash: str

    def __post_init__(self) -> None:
        for value in (
            self.window_id,
            self.point_id,
            self.boundary,
            self.scope_id,
            self.model_reference,
            self.configuration_hash,
            self.quality_hash,
        ):
            text_id(value)
        if not pd.notna(self.energy_kwh) or abs(self.energy_kwh) == float("inf"):
            raise ValueError("prediction must be finite")


@dataclass(frozen=True)
class BoundaryCalibration:
    point_id: str
    boundary: str
    scope_id: str
    gain: float
    run_identity: tuple[str, str, str, str]
    training_windows: tuple[tuple[str, str], ...]
    evidence_digest: str
    source_run: str
    capture_identity: tuple[str, str, str]
    model_reference: str

    def __post_init__(self) -> None:
        finite("gain", self.gain, strict=True)
        text_id(self.model_reference)
        if not self.training_windows or not self.evidence_digest or not self.source_run:
            raise ValueError("calibration requires training windows and evidence provenance")


@dataclass(frozen=True)
class ResponseCriteria:
    event_id: str
    point_id: str
    request_utc: str
    command_utc: str
    target_delta_kw: float
    baseline_s: float
    activation_s: float
    recovery_window_s: float
    max_delay_s: float
    max_rise_s: float
    max_settling_s: float
    max_recovery_s: float
    max_overshoot_fraction: float
    tracking_tolerance_fraction: float
    max_sample_interval_s: float
    min_bandwidth_hz: float
    max_clock_uncertainty_s: float
    device_hash: str
    firmware_hash: str
    control_hash: str
    min_delivered_energy_kwh: float | None = None
    min_remaining_reserve_kwh: float | None = None

    def __post_init__(self) -> None:
        for value in (
            self.event_id,
            self.point_id,
            self.device_hash,
            self.firmware_hash,
            self.control_hash,
        ):
            text_id(value)
        if utc(self.request_utc) > utc(self.command_utc):
            raise ValueError("request must precede or equal command")
        if not pd.notna(self.target_delta_kw) or not 0 < abs(self.target_delta_kw) < float("inf"):
            raise ValueError("response target must be finite and nonzero")
        for name in (
            "baseline_s",
            "activation_s",
            "recovery_window_s",
            "max_sample_interval_s",
            "min_bandwidth_hz",
        ):
            finite(name, getattr(self, name), strict=True)
        for name in (
            "max_delay_s",
            "max_rise_s",
            "max_settling_s",
            "max_recovery_s",
            "max_clock_uncertainty_s",
            "max_overshoot_fraction",
        ):
            finite(name, getattr(self, name))
        fraction("tracking_tolerance_fraction", self.tracking_tolerance_fraction, positive=True)
        if self.tracking_tolerance_fraction >= 1 or self.max_settling_s >= self.activation_s:
            raise ValueError("tracking tolerance must be below one and allow a sustained window")
        for name in ("min_delivered_energy_kwh", "min_remaining_reserve_kwh"):
            if getattr(self, name) is not None:
                finite(name, getattr(self, name))


@dataclass(frozen=True)
class ReserveObservation:
    timestamp_utc: str
    usable_kwh: float
    source: str
    uncertainty_kwh: float = 0

    def __post_init__(self) -> None:
        utc(self.timestamp_utc)
        text_id(self.source)
        finite("usable_kwh", self.usable_kwh)
        finite("uncertainty_kwh", self.uncertainty_kwh)
