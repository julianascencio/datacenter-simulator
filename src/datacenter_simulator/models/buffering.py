"""Declared workload timing and physical storage boundaries for causal replay."""

from dataclasses import dataclass
from typing import Literal

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.devices import finite, fraction


@dataclass(frozen=True)
class Cohort:
    """Periodic trace copies; phase shifts preserve trace energy and declared work.

    Independent timing means explicit per-copy offsets, not statistical
    independence inferred from one realization. Weight scales both representative
    power and declared useful work; no performance model is inferred.
    """

    name: str
    trace_kw: tuple[float, ...]
    count: int = 1
    weight: float = 1
    phase_offset_steps: int = 0
    timing: Literal["common", "independent"] = "common"
    independent_offsets_steps: tuple[int, ...] = ()
    work_units_per_trace: float = 1

    def __post_init__(self) -> None:
        if not self.name or type(self.count) is not int or self.count < 1:
            raise ValueError("cohort needs a name and a positive integer count")
        if len(self.trace_kw) < 2:
            raise ValueError("cohort trace needs at least two intervals")
        for value in self.trace_kw:
            finite("cohort power", value)
        finite("weight", self.weight, strict=True)
        finite("work_units_per_trace", self.work_units_per_trace)
        if type(self.phase_offset_steps) is not int:
            raise ValueError("phase offset must be an integer number of intervals")
        if self.timing not in {"common", "independent"}:
            raise ValueError("timing must be common or independent")
        if self.timing == "independent":
            if len(self.independent_offsets_steps) != self.count:
                raise ValueError("independent timing needs one explicit offset per copy")
            if any(type(offset) is not int for offset in self.independent_offsets_steps):
                raise ValueError("independent offsets must be integers")
        elif self.independent_offsets_steps:
            raise ValueError("common timing cannot also specify independent offsets")


@dataclass(frozen=True)
class SamplingSpec:
    """Acquisition provenance; finer reporting never recovers missing events.

    The minimum sample count is a user-selected resolution screen, not a
    universal instrument bandwidth criterion. Non-held measurements are replayed
    with an explicit held approximation and cannot certify subinterval peaks.
    """

    semantics: Literal["interval_start_hold", "interval_average", "instantaneous"] = (
        "interval_start_hold"
    )
    acquisition_interval_s: float | None = None
    bandwidth_hz: float | None = None
    shortest_event_s: float | None = None
    required_bandwidth_hz: float | None = None
    minimum_samples_per_event: int = 4
    require_resolved: bool = False

    def __post_init__(self) -> None:
        if self.semantics not in {"interval_start_hold", "interval_average", "instantaneous"}:
            raise ValueError("unrecognized sample semantics")
        for name in (
            "acquisition_interval_s",
            "bandwidth_hz",
            "shortest_event_s",
            "required_bandwidth_hz",
        ):
            value = getattr(self, name)
            if value is not None:
                finite(name, value, strict=True)
        if type(self.minimum_samples_per_event) is not int or self.minimum_samples_per_event < 2:
            raise ValueError("minimum_samples_per_event must be an integer >=2")


@dataclass(frozen=True)
class BufferLayer:
    """One unique battery at a named physical boundary, without hidden shedding.

    Power is kW at that storage interface, positive discharge. Battery losses
    change chemical inventory; auxiliary_kw is additional upstream consumption.
    Boundaries connected by this model are otherwise ideal wires: conversion
    losses already included in a workload must not be added again.
    """

    name: str
    storage_id: str
    measurement_boundary: str
    upstream_boundary: str
    battery: Battery
    grid_ramp_kw_per_s: float
    measurement_delay_s: float = 0
    command_delay_s: float = 0
    actuator_tau_s: float = 0
    auxiliary_kw: float = 0
    recharge_policy: Literal["none", "target_soc"] = "none"
    recharge_tau_s: float = 60
    target_soc: float | None = None
    initial_energy_kwh: float | None = None
    terminal_soc: float | None = None

    def __post_init__(self) -> None:
        if not all((self.name, self.storage_id, self.measurement_boundary, self.upstream_boundary)):
            raise ValueError("buffer and physical boundary identifiers must be nonempty")
        if self.measurement_boundary == self.upstream_boundary:
            raise ValueError("buffer boundaries must be distinct")
        finite("grid_ramp_kw_per_s", self.grid_ramp_kw_per_s, strict=True)
        finite("recharge_tau_s", self.recharge_tau_s, strict=True)
        for name in ("measurement_delay_s", "command_delay_s", "actuator_tau_s", "auxiliary_kw"):
            finite(name, getattr(self, name))
        if self.recharge_policy not in {"none", "target_soc"}:
            raise ValueError("recharge_policy must be none or target_soc")
        for name in ("target_soc", "terminal_soc"):
            value = getattr(self, name)
            if value is not None:
                fraction(name, value)
                if not self.battery.minimum_soc <= value <= self.battery.maximum_soc:
                    raise ValueError(f"{name} must lie within the battery operating window")
        if self.initial_energy_kwh is not None:
            finite("initial_energy_kwh", self.initial_energy_kwh)
            if not (
                self.battery.minimum_soc * self.battery.capacity_kwh
                <= self.initial_energy_kwh
                <= self.battery.maximum_soc * self.battery.capacity_kwh
            ):
                raise ValueError("initial energy is outside the battery operating window")
