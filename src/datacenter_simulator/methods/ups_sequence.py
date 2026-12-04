"""Deterministic UPS operating sequences with one finite battery inventory.

Source trajectories declare already usable AC input kW, acceptance and synchronism;
they do not prove generator dynamics or waveform-level transfer stability. Loads
are measured at the protected output; storage power is at the internal DC link.
"""

from dataclasses import dataclass, field, replace
from math import acos, sqrt, tan
from typing import Literal

import pandas as pd

from datacenter_simulator.methods.energy import Battery, dispatch
from datacenter_simulator.methods.protected_paths import (
    DistributionComponent,
    DistributionLink,
    DistributionNetwork,
    DistributionState,
    ProtectedDemand,
    allocate_protected_paths,
)
from datacenter_simulator.models.devices import finite, fraction

RequestedUPSMode = Literal["online", "static_bypass", "maintenance_bypass", "unavailable"]


@dataclass(frozen=True)
class UPSLoad:
    id: str
    demand_kw: float
    power_factor: float = 1
    priority: int = 0
    hold_up_s: float = 0
    auxiliary: bool = False

    def __post_init__(self) -> None:
        ProtectedDemand(self.id, self.demand_kw, self.priority)
        fraction("power_factor", self.power_factor, positive=True)
        finite("hold_up_s", self.hold_up_s)
        if type(self.auxiliary) is not bool:
            raise ValueError("auxiliary must be boolean")


@dataclass(frozen=True)
class UPSConfig:
    rated_kw: float
    rated_kva: float
    inverter_efficiency: float = 0.95
    rectifier_efficiency: float = 0.97
    dc_auxiliary_kw: float = 0
    recharge_limit_kw: float = 0
    utility_qualification_s: float = 0
    source_transfer_s: float = 0
    retransfer_delay_s: float = 0
    battery_transfer_gap_s: float = 0
    bypass_transfer_gap_s: float = 0
    initial_utility_qualified: bool = True
    bypass_kw: float | None = None
    bypass_kva: float | None = None
    output_source_id: str = "ups_output"

    def __post_init__(self) -> None:
        for name in ("rated_kw", "rated_kva"):
            finite(name, getattr(self, name), strict=True)
        for name in ("inverter_efficiency", "rectifier_efficiency"):
            fraction(name, getattr(self, name), positive=True)
        for name in (
            "dc_auxiliary_kw",
            "recharge_limit_kw",
            "utility_qualification_s",
            "source_transfer_s",
            "retransfer_delay_s",
            "battery_transfer_gap_s",
            "bypass_transfer_gap_s",
        ):
            finite(name, getattr(self, name))
        for name in ("bypass_kw", "bypass_kva"):
            value = getattr(self, name)
            if value is not None:
                finite(name, value)
        if not self.output_source_id or type(self.initial_utility_qualified) is not bool:
            raise ValueError("UPS needs an output source id and boolean initial qualification")


@dataclass(frozen=True)
class UPSInput:
    """Piecewise constant accepted input/pickup trajectory; limits are AC kW.

    Generator availability/start/ramp/fuel behavior must be supplied by a generator
    model or evidence. The two optional inverter limits accept already calculated
    usable capabilities from an external converter model at the same output boundary.
    """

    time_s: float
    utility_kw: float
    generator_kw: float = 0
    utility_acceptable: bool = True
    synchronization_accepted: bool = True
    inverter_available: bool = True
    bypass_available: bool = True
    mode: RequestedUPSMode = "online"
    usable_inverter_kw: float | None = None
    usable_inverter_kva: float | None = None
    distribution_state: DistributionState = field(default_factory=DistributionState)

    def __post_init__(self) -> None:
        for name in ("time_s", "utility_kw", "generator_kw"):
            finite(name, getattr(self, name))
        for name in (
            "utility_acceptable",
            "synchronization_accepted",
            "inverter_available",
            "bypass_available",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be boolean")
        if self.mode not in {"online", "static_bypass", "maintenance_bypass", "unavailable"}:
            raise ValueError("unknown requested UPS mode")
        for name in ("usable_inverter_kw", "usable_inverter_kva"):
            value = getattr(self, name)
            if value is not None:
                finite(name, value)


@dataclass
class UPSInterval:
    duration_s: float
    row: dict[str, object]
    loads: pd.DataFrame
    paths: pd.DataFrame


@dataclass
class UPSSequenceResult:
    timeline: pd.DataFrame
    loads: pd.DataFrame
    paths: pd.DataFrame
    events: pd.DataFrame
    summary: dict[str, float]


def _limit_apparent_power(
    loads: list[UPSLoad], served: dict[str, float], kva: float
) -> dict[str, float]:
    """Exact aggregate P/Q envelope for declared lagging load power factors."""
    active = reactive = 0.0
    limited = {}
    for load in sorted(loads, key=lambda x: (x.priority, x.id)):
        slope = tan(acos(load.power_factor))
        a, b = 1 + slope * slope, 2 * (active + reactive * slope)
        c = active * active + reactive * reactive - kva * kva
        feasible = max(0.0, (-b + sqrt(max(0.0, b * b - 4 * a * c))) / (2 * a))
        value = min(served[load.id], feasible)
        limited[load.id] = value
        active += value
        reactive += value * slope
    return limited


def ups_output_network(loads: list[UPSLoad], config: UPSConfig) -> DistributionNetwork:
    """Default star; pass a #52 network to represent real downstream shared paths."""
    return DistributionNetwork(
        (
            DistributionComponent(
                config.output_source_id, "source", max(config.rated_kw, config.bypass_kw or 0)
            ),
            *(DistributionComponent(load.id, "load") for load in loads),
        ),
        tuple(
            DistributionLink(
                f"{config.output_source_id}->{load.id}", config.output_source_id, load.id
            )
            for load in loads
        ),
    )


class UPSController:
    """Single inventory authority, reusable by electrical/thermal coupled replays.

    ``advance`` may shorten the requested interval at qualification, transfer,
    energy-bound or ride-through-budget boundaries. Callers must use its returned
    duration. Hold-up is a conservative, non-renewing service tolerance for declared
    transfer gaps, not another energy source: electrically unserved energy remains
    unserved and no tolerance is reset by restoration.
    """

    def __init__(
        self,
        config: UPSConfig,
        battery: Battery,
        loads: list[UPSLoad],
        *,
        network: DistributionNetwork | None = None,
        initial_energy_kwh: float | None = None,
    ) -> None:
        self.config = config
        self.battery = replace(
            battery, max_charge_kw=min(battery.max_charge_kw, config.recharge_limit_kw)
        )
        self.energy_kwh = (
            battery.capacity_kwh * battery.initial_soc
            if initial_energy_kwh is None
            else initial_energy_kwh
        )
        finite("initial_energy_kwh", self.energy_kwh)
        if (
            not battery.minimum_soc * battery.capacity_kwh
            <= self.energy_kwh
            <= battery.maximum_soc * battery.capacity_kwh
        ):
            raise ValueError("initial energy is outside battery bounds")
        self.network = network or ups_output_network(loads, config)
        sources = [x for x in self.network.components if x.kind == "source"]
        if len(sources) != 1 or sources[0].id != config.output_source_id:
            raise ValueError(
                "UPS downstream network must have exactly the declared UPS output source"
            )
        self.source_rating_kw = float(sources[0].capacity_kw or 0)
        ids = {x.id for x in loads}
        if (
            len(ids) != len(loads)
            or not ids
            or ids != {x.id for x in self.network.components if x.kind == "load"}
        ):
            raise ValueError("UPS load identities must uniquely match downstream network loads")
        self.load_ids = ids
        self.hold_remaining = {x.id: x.hold_up_s for x in loads}
        self.time_s = 0.0
        self.utility_since: float | None = None
        self.target_source = "none"
        self.source_ready_s = 0.0
        self.output_gap_until_s = 0.0
        self.previous_kind = ""
        self.previous_ac_available = False

    def advance(self, inputs: UPSInput, loads: list[UPSLoad], requested_dt_s: float) -> UPSInterval:
        finite("requested_dt_s", requested_dt_s, strict=True)
        if inputs.time_s > self.time_s + 1e-8:
            raise ValueError("input trajectory starts after the controller time")
        if len(loads) != len(self.load_ids) or {x.id for x in loads} != self.load_ids:
            raise ValueError("load identities cannot change during a sequence")
        cfg, t = self.config, self.time_s
        healthy = inputs.utility_kw > 0 and inputs.utility_acceptable
        if healthy and self.utility_since is None:
            self.utility_since = (
                t - cfg.utility_qualification_s if t == 0 and cfg.initial_utility_qualified else t
            )
        if not healthy:
            self.utility_since = None
        qualified_at = (
            self.utility_since + cfg.utility_qualification_s
            if self.utility_since is not None
            else None
        )
        qualified = qualified_at is not None and t >= qualified_at - 1e-9
        if qualified and (inputs.synchronization_accepted or self.target_source == "utility"):
            target = "utility"
        elif inputs.generator_kw > 0:
            target = "generator"
        else:
            target = "none"
        if target != self.target_source:
            delay = cfg.source_transfer_s
            if target == "utility" and t > 0:
                delay += cfg.retransfer_delay_s
            self.source_ready_s = t + delay if target != "none" and t > 0 else t
            self.target_source = target
        source = target if t >= self.source_ready_s - 1e-9 else "none"
        source_kw = (
            inputs.utility_kw
            if source == "utility"
            else inputs.generator_kw
            if source == "generator"
            else 0.0
        )
        kind: str = inputs.mode
        if kind == "online":
            kind = (
                "inverter"
                if inputs.inverter_available
                else "static_bypass"
                if inputs.bypass_available
                else "unavailable"
            )
        if kind in {"static_bypass", "maintenance_bypass"} and not inputs.bypass_available:
            kind = "unavailable"
        if (
            self.previous_kind
            and kind != self.previous_kind
            and ("bypass" in kind or "bypass" in self.previous_kind)
        ):
            self.output_gap_until_s = max(self.output_gap_until_s, t + cfg.bypass_transfer_gap_s)
        if (
            kind == "inverter"
            and source_kw == 0
            and (self.previous_ac_available or not self.previous_kind)
        ):
            self.output_gap_until_s = max(self.output_gap_until_s, t + cfg.battery_transfer_gap_s)
        self.previous_kind = kind
        self.previous_ac_available = source_kw > 0
        gap = t < self.output_gap_until_s - 1e-9
        e_min = self.battery.minimum_soc * self.battery.capacity_kwh
        e_max = self.battery.maximum_soc * self.battery.capacity_kwh
        battery_kw = self.battery.max_discharge_kw if self.energy_kwh > e_min + 1e-10 else 0.0
        inverter_kw = min(
            cfg.rated_kw,
            inputs.usable_inverter_kw if inputs.usable_inverter_kw is not None else cfg.rated_kw,
        )
        inverter_kva = min(
            cfg.rated_kva,
            inputs.usable_inverter_kva if inputs.usable_inverter_kva is not None else cfg.rated_kva,
        )
        if kind == "inverter":
            dc_generation = source_kw * cfg.rectifier_efficiency
            available_output = (
                max(0, dc_generation + battery_kw - cfg.dc_auxiliary_kw) * cfg.inverter_efficiency
            )
            output_cap = min(inverter_kw, available_output)
            kva = inverter_kva
        elif kind in {"static_bypass", "maintenance_bypass"}:
            dc_generation = 0.0
            output_cap = min(
                source_kw, cfg.bypass_kw if cfg.bypass_kw is not None else cfg.rated_kw
            )
            kva = cfg.bypass_kva if cfg.bypass_kva is not None else cfg.rated_kva
        else:
            dc_generation = output_cap = kva = 0.0
        if gap:
            output_cap = 0.0
        output_cap = min(output_cap, self.source_rating_kw)
        allocation = allocate_protected_paths(
            self.network,
            [ProtectedDemand(x.id, x.demand_kw, x.priority) for x in loads],
            state=inputs.distribution_state,
            capacity_overrides_kw={cfg.output_source_id: output_cap},
        )
        served = dict(zip(allocation.loads.load, allocation.loads.served_kw, strict=True))
        served = _limit_apparent_power(loads, served, kva)
        allocation = allocate_protected_paths(
            self.network,
            [ProtectedDemand(x.id, served[x.id], x.priority) for x in loads],
            state=inputs.distribution_state,
            capacity_overrides_kw={cfg.output_source_id: output_cap},
        )
        output_kw = sum(served.values())
        dc_demand = (
            output_kw / cfg.inverter_efficiency + cfg.dc_auxiliary_kw if kind == "inverter" else 0.0
        )
        discharge = (
            min(self.battery.max_discharge_kw, max(0.0, dc_demand - dc_generation))
            if self.energy_kwh > e_min + 1e-10
            else 0.0
        )
        charge = (
            min(self.battery.max_charge_kw, max(0.0, dc_generation - dc_demand))
            if self.energy_kwh < e_max - 1e-10
            else 0.0
        )
        boundaries = [t + requested_dt_s, self.source_ready_s, self.output_gap_until_s]
        if qualified_at is not None:
            boundaries.append(qualified_at)
        if discharge > 0:
            boundaries.append(
                t + (self.energy_kwh - e_min) * self.battery.discharge_efficiency * 3600 / discharge
            )
        if charge > 0:
            boundaries.append(
                t + (e_max - self.energy_kwh) * 3600 / (charge * self.battery.charge_efficiency)
            )
        if gap:
            boundaries.extend(
                t + self.hold_remaining[x.id] for x in loads if self.hold_remaining[x.id] > 1e-9
            )
        dt = min(x - t for x in boundaries if x > t + 1e-9)
        before = self.energy_kwh
        battery_loss = conversion_loss = source_draw = aux_served = charge_kw = discharge_kw = 0.0
        if kind == "inverter":
            flow = dispatch(
                dc_demand,
                dc_generation,
                dt / 3600,
                battery=self.battery,
                energy_kwh=self.energy_kwh,
                grid_import_limit_kw=0,
            )
            self.energy_kwh = min(e_max, max(e_min, flow.battery_energy_kwh))
            source_draw = (dc_generation - flow.curtailed_kw) / cfg.rectifier_efficiency
            charge_kw, discharge_kw, battery_loss = (
                flow.charge_kw,
                flow.discharge_kw,
                flow.battery_loss_kw,
            )
            conversion_loss = source_draw * (1 - cfg.rectifier_efficiency) + output_kw * (
                1 / cfg.inverter_efficiency - 1
            )
            aux_served = max(0.0, cfg.dc_auxiliary_kw - flow.unserved_kw)
        elif kind in {"static_bypass", "maintenance_bypass"}:
            source_draw = output_kw
        mode = (
            "unavailable"
            if gap or kind == "unavailable"
            else "battery"
            if kind == "inverter" and discharge_kw > 1e-9
            else "normal_inverter"
            if kind == "inverter"
            else kind
        )
        reason = (
            "transfer_gap"
            if gap
            else "requested_unavailable"
            if inputs.mode == "unavailable"
            else "bypass_unavailable"
            if kind == "unavailable"
            else "battery_bridge"
            if discharge_kw > 1e-9
            else "source_capacity_or_path_limit"
            if output_kw < sum(x.demand_kw for x in loads) - 1e-8
            else "source_accepted"
        )
        if not gap and output_kw < sum(x.demand_kw for x in loads) - 1e-8:
            if kind == "inverter" and source_kw == 0 and before <= e_min + 1e-9:
                reason = "battery_depleted"
                mode = "unavailable"
            elif "bypass" in kind and source_kw == 0:
                reason = "bypass_source_unavailable"
            elif kind == "unavailable" and inputs.mode == "online":
                reason = "inverter_and_bypass_unavailable"
        if not gap and not inputs.inverter_available and kind == "static_bypass" and source_kw > 0:
            reason = "inverter_unavailable_on_bypass"
        load_rows = []
        for load in loads:
            missing = max(0.0, load.demand_kw - served[load.id])
            interruption = 0.0 if gap and self.hold_remaining[load.id] > 1e-9 else missing
            if gap:
                self.hold_remaining[load.id] = max(0.0, self.hold_remaining[load.id] - dt)
            load_rows.append(
                {
                    "time_s": t,
                    "duration_s": dt,
                    "load": load.id,
                    "demand_kw": load.demand_kw,
                    "served_kw": served[load.id],
                    "unserved_kw": missing,
                    "service_interruption_kw": interruption,
                    "auxiliary": load.auxiliary,
                    "hold_up_budget_remaining_s": self.hold_remaining[load.id],
                }
            )
        self.time_s += dt
        row: dict[str, object] = {
            "time_s": t,
            "duration_s": dt,
            "mode": mode,
            "requested_mode": inputs.mode,
            "reason": reason,
            "source": source,
            "target_source": target,
            "utility_qualified": qualified,
            "source_input_kw": source_draw,
            "utility_kw": source_draw if source == "utility" else 0.0,
            "generator_kw": source_draw if source == "generator" else 0.0,
            "protected_served_kw": output_kw,
            "protected_demand_kw": sum(x.demand_kw for x in loads),
            "protected_unserved_kw": sum(x.demand_kw for x in loads) - output_kw,
            "battery_start_kwh": before,
            "battery_energy_kwh": self.energy_kwh,
            "battery_charge_kw": charge_kw,
            "battery_discharge_kw": discharge_kw,
            "battery_loss_kw": battery_loss,
            "conversion_loss_kw": conversion_loss,
            "dc_auxiliary_served_kw": aux_served,
        }
        paths = allocation.paths.assign(time_s=t, duration_s=dt)
        return UPSInterval(dt, row, pd.DataFrame(load_rows), paths)


def validate_ups_inputs(inputs: list[UPSInput], duration_s: float) -> None:
    finite("duration_s", duration_s, strict=True)
    if not inputs or inputs[0].time_s != 0:
        raise ValueError("source trajectory must start at zero")
    if any(b.time_s <= a.time_s for a, b in zip(inputs, inputs[1:], strict=False)):
        raise ValueError("source trajectory times must be strictly increasing")
    if inputs[-1].time_s >= duration_s:
        raise ValueError("all source trajectory points must precede duration_s")


def simulate_ups_sequence(
    config: UPSConfig,
    battery: Battery,
    loads: list[UPSLoad],
    inputs: list[UPSInput],
    *,
    duration_s: float,
    step_s: float = 1,
    network: DistributionNetwork | None = None,
    initial_energy_kwh: float | None = None,
) -> UPSSequenceResult:
    """Replay exact exogenous and internal boundaries with piecewise constant inputs."""
    validate_ups_inputs(inputs, duration_s)
    finite("step_s", step_s, strict=True)
    controller = UPSController(
        config, battery, loads, network=network, initial_energy_kwh=initial_energy_kwh
    )
    rows: list[dict[str, object]] = []
    load_frames, path_frames, events = [], [], []
    index = 0
    previous: tuple[object, ...] = ()
    while controller.time_s < duration_s - 1e-9:
        t = controller.time_s
        while index + 1 < len(inputs) and inputs[index + 1].time_s <= t + 1e-9:
            index += 1
        end = inputs[index + 1].time_s if index + 1 < len(inputs) else duration_s
        result = controller.advance(inputs[index], loads, min(step_s, end - t, duration_s - t))
        rows.append(result.row)
        load_frames.append(result.loads)
        path_frames.append(result.paths)
        current = tuple(result.row[x] for x in ("mode", "source", "reason"))
        if current != previous:
            events.append(
                {"time_s": t, "mode": current[0], "source": current[1], "reason": current[2]}
            )
        previous = current
    timeline, load_frame = pd.DataFrame(rows), pd.concat(load_frames, ignore_index=True)
    return UPSSequenceResult(
        timeline,
        load_frame,
        pd.concat(path_frames, ignore_index=True),
        pd.DataFrame(events),
        {
            "protected_unserved_kwh": float(
                (timeline.protected_unserved_kw * timeline.duration_s).sum() / 3600
            ),
            "protected_served_kwh": float(
                (timeline.protected_served_kw * timeline.duration_s).sum() / 3600
            ),
            "service_interruption_load_seconds": float(
                load_frame.loc[load_frame.service_interruption_kw > 1e-8, "duration_s"].sum()
            ),
            "battery_initial_kwh": float(timeline.battery_start_kwh.iloc[0]),
            "battery_final_kwh": controller.energy_kwh,
            "utility_kwh": float((timeline.utility_kw * timeline.duration_s).sum() / 3600),
            "generator_kwh": float((timeline.generator_kw * timeline.duration_s).sum() / 3600),
        },
    )
