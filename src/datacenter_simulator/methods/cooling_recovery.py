"""Zone-mapped protected cooling, restart and finite thermal-buffer screening.

Reuses ThermalZone, ComputeDevice/Job and the UPSController inventory authority.
This compute-phase replay is not CFD, equipment qualification or a safe-runtime
claim. Cooling parameters, thermal limits and source trajectories are declarations.
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from math import exp
from typing import cast

import pandas as pd
from scipy.optimize import brentq

from datacenter_simulator.methods.cooling import ThermalZone
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.protected_paths import (
    DistributionComponent,
    DistributionLink,
    DistributionNetwork,
    ProtectedDemand,
    allocate_protected_paths,
)
from datacenter_simulator.methods.resilience import FailureEvent
from datacenter_simulator.methods.ups_sequence import (
    UPSConfig,
    UPSController,
    UPSInput,
    UPSLoad,
    validate_ups_inputs,
)
from datacenter_simulator.methods.workloads import ComputeDevice, Job, thermal_throttle_factor
from datacenter_simulator.models.devices import finite, fraction


@dataclass(frozen=True)
class CoolingAuxiliary:
    id: str
    electric_kw: float
    protected: bool
    power_factor: float = 1
    priority: int = -10
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or type(self.protected) is not bool:
            raise ValueError("auxiliary needs an id and explicit protected boolean")
        finite("electric_kw", self.electric_kw, strict=True)
        fraction("power_factor", self.power_factor, positive=True)
        if type(self.priority) is not int:
            raise ValueError("priority must be an integer")
        if any(not x for x in self.dependencies):
            raise ValueError("auxiliary dependencies require nonempty identities")


@dataclass(frozen=True)
class ZoneCoolingCircuit:
    id: str
    zones: tuple[str, ...]
    auxiliaries: tuple[str, ...]
    capacity_kw: float
    restart_delay_s: float = 0
    ramp_kw_per_s: float | None = None
    initially_running: bool = True
    thermal_dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or not self.zones or len(set(self.zones)) != len(self.zones):
            raise ValueError("cooling circuit needs an id and unique served zones")
        if not self.auxiliaries or len(set(self.auxiliaries)) != len(self.auxiliaries):
            raise ValueError("cooling circuit needs explicit unique required auxiliaries")
        finite("capacity_kw", self.capacity_kw, strict=True)
        finite("restart_delay_s", self.restart_delay_s)
        if self.ramp_kw_per_s is not None:
            finite("ramp_kw_per_s", self.ramp_kw_per_s, strict=True)
        if type(self.initially_running) is not bool or any(
            not x for x in self.thermal_dependencies
        ):
            raise ValueError("invalid initial state or thermal dependency")


@dataclass(frozen=True)
class LumpedThermalBuffer:
    zone: str
    capacitance_kj_k: float
    minimum_c: float
    maximum_c: float
    initial_c: float
    max_absorption_kw: float
    max_restoration_kw: float
    required_auxiliaries: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.zone:
            raise ValueError("thermal buffer needs a served zone")
        finite("capacitance_kj_k", self.capacitance_kj_k, strict=True)
        finite("minimum_c", self.minimum_c, -100)
        finite("maximum_c", self.maximum_c, self.minimum_c, strict=True)
        finite("initial_c", self.initial_c, self.minimum_c)
        if self.initial_c > self.maximum_c:
            raise ValueError("initial buffer temperature exceeds upper bound")
        finite("max_absorption_kw", self.max_absorption_kw)
        finite("max_restoration_kw", self.max_restoration_kw)


@dataclass
class CoolingRecoveryResult:
    electrical: pd.DataFrame
    loads: pd.DataFrame
    zones: pd.DataFrame
    cooling: pd.DataFrame
    buffers: pd.DataFrame
    jobs: pd.DataFrame
    summary: dict[str, float]


def _temperature(
    zone: ThermalZone,
    initial: float,
    ambient: float,
    heat: float,
    cooling_start: float,
    cooling_slope: float,
    seconds: float,
) -> float:
    if seconds == 0:
        return initial
    base = zone.advance(initial, ambient, heat, cooling_start, seconds / 3600)
    if zone.conductance_kw_k == 0:
        return base - cooling_slope * seconds * seconds / (2 * zone.capacitance_kj_k)
    a = zone.conductance_kw_k / zone.capacitance_kj_k
    return base - cooling_slope / zone.conductance_kw_k * (seconds - (1 - exp(-a * seconds)) / a)


def _limit_exposure(
    zone: ThermalZone,
    initial: float,
    ambient: float,
    heat: float,
    q0: float,
    slope: float,
    duration: float,
    limit: float,
) -> tuple[float | None, float, float]:
    """Locate monotone subsegments including a possible interior temperature peak."""

    def temp(x: float) -> float:
        return _temperature(zone, initial, ambient, heat, q0, slope, x)

    def derivative(x: float) -> float:
        return (
            heat - q0 - slope * x + zone.conductance_kw_k * (ambient - temp(x))
        ) / zone.capacitance_kj_k

    points = [0.0, duration]
    if derivative(0) * derivative(duration) < 0:
        points.append(float(brentq(derivative, 0, duration)))
    points.sort()
    crossings = []
    for a, b in zip(points[:-1], points[1:], strict=True):
        if (temp(a) - limit) * (temp(b) - limit) < 0:
            crossings.append(float(brentq(lambda x: temp(x) - limit, a, b)))
    divisions = sorted(set(points + crossings))
    above = sum(
        b - a
        for a, b in zip(divisions[:-1], divisions[1:], strict=True)
        if temp((a + b) / 2) >= limit
    )
    candidates = crossings + [x for x in points if temp(x) >= limit]
    first = min(candidates) if candidates else None
    return first, above, max(temp(x) for x in points)


def _cooling_request(
    device: ComputeDevice,
    temperature: float,
    heat: float,
    ambient: float,
    setpoint: float,
    dt: float,
) -> float:
    zone = device.zone
    if zone.conductance_kw_k == 0:
        return max(0.0, heat + (temperature - setpoint) * zone.capacitance_kj_k / dt)
    decay = exp(-zone.conductance_kw_k * dt / zone.capacitance_kj_k)
    target_equilibrium = (setpoint - temperature * decay) / (1 - decay)
    return max(0.0, heat + zone.conductance_kw_k * (ambient - target_equilibrium))


def _utilization_at_power(device: ComputeDevice, power: float) -> float:
    if power < device.electrical.idle_kw - 1e-9:
        return 0.0
    if device.electrical.curve is not None:
        return device.electrical.curve.utilization_at_power(power)
    span = device.electrical.peak_kw - device.electrical.idle_kw
    return (
        min(1.0, max(0.0, (power - device.electrical.idle_kw) / span))
        ** (1 / device.electrical.power_exponent)
        if span
        else 1.0
    )


def simulate_cooling_recovery(
    devices: list[ComputeDevice],
    jobs: list[Job],
    auxiliaries: list[CoolingAuxiliary],
    circuits: list[ZoneCoolingCircuit],
    config: UPSConfig,
    battery: Battery,
    inputs: list[UPSInput],
    *,
    duration_s: float,
    step_s: float = 0.25,
    ambient_c: float = 30,
    setpoint_c: float = 24,
    temperature_limit_c: float = 40,
    it_delivery_efficiency: float = 1,
    events: list[FailureEvent] | None = None,
    buffers: list[LumpedThermalBuffer] | None = None,
    network: DistributionNetwork | None = None,
    initial_energy_kwh: float | None = None,
) -> CoolingRecoveryResult:
    """Replay compute-only jobs, local cooling and a single protected battery.

    One job/device may contain multiple compute phases; transfer jobs are rejected
    rather than silently bypassing the separate network workload simulator. Thermal
    throttling follows the existing workload rule, held over each integration step.
    Temperatures integrate constant IT heat and linear cooling ramps analytically.
    All auxiliary electric demand includes declared cooling equipment consumption;
    it is not inferred from thermal kW. Unprotected auxiliaries use utility power
    only, ahead of the UPS input, and are explicitly unavailable on utility loss.
    """
    validate_ups_inputs(inputs, duration_s)
    finite("step_s", step_s, strict=True)
    fraction("it_delivery_efficiency", it_delivery_efficiency, positive=True)
    for name, value in (
        ("ambient_c", ambient_c),
        ("setpoint_c", setpoint_c),
        ("temperature_limit_c", temperature_limit_c),
    ):
        finite(name, value, -100)
    events, buffers = events or [], buffers or []
    by_device, by_aux = {x.id: x for x in devices}, {x.id: x for x in auxiliaries}
    ids = [x.id for x in devices] + [x.id for x in auxiliaries] + [x.id for x in circuits]
    if not devices or len(ids) != len(set(ids)):
        raise ValueError("device, auxiliary and circuit ids must be globally unique")
    if len({x.id for x in jobs}) != len(jobs) or len({x.device_id for x in jobs}) != len(jobs):
        raise ValueError("jobs must have unique ids and at most one job per device")
    if any(
        x.device_id not in by_device or any(p.kind != "compute" for p in x.phases) for x in jobs
    ):
        raise ValueError("jobs require known devices and compute-only phases")
    for circuit in circuits:
        if set(circuit.zones) - set(by_device) or set(circuit.auxiliaries) - set(by_aux):
            raise ValueError("cooling circuit references an unknown zone or auxiliary")
    if len({x.zone for x in buffers}) != len(buffers) or any(
        x.zone not in by_device or set(x.required_auxiliaries) - set(by_aux) for x in buffers
    ):
        raise ValueError("buffers require unique known zones and known auxiliaries")
    known = (
        set(ids)
        | {k for a in auxiliaries for k in a.dependencies}
        | {k for c in circuits for k in c.thermal_dependencies}
    )
    if any(e.component not in known for e in events):
        raise ValueError("unknown cooling failure/isolation event component")
    protected_aux = [x for x in auxiliaries if x.protected]
    base_loads = [UPSLoad(x.id, x.electrical.peak_kw / it_delivery_efficiency) for x in devices] + [
        UPSLoad(x.id, x.electric_kw, x.power_factor, x.priority, auxiliary=True)
        for x in protected_aux
    ]
    controller = UPSController(
        config, battery, base_loads, network=network, initial_energy_kwh=initial_energy_kwh
    )
    # Thermal graph: a source per physical circuit, connected only to its declared zones.
    # Zero-capacity placeholders keep adiabatic zones explicit, not artificially cooled.
    thermal_nodes = [DistributionComponent(f"zone:{x.id}", "load") for x in devices]
    thermal_links: list[DistributionLink] = []
    for circuit in circuits:
        thermal_nodes.append(
            DistributionComponent(f"cool:{circuit.id}", "source", circuit.capacity_kw)
        )
        thermal_links.extend(
            DistributionLink(f"{circuit.id}->{z}", f"cool:{circuit.id}", f"zone:{z}")
            for z in circuit.zones
        )
    for device in devices:
        if not any(device.id in c.zones for c in circuits):
            thermal_nodes.append(DistributionComponent(f"adiabatic:{device.id}", "source", 0))
            thermal_links.append(
                DistributionLink(f"zero:{device.id}", f"adiabatic:{device.id}", f"zone:{device.id}")
            )
    thermal_network = DistributionNetwork(tuple(thermal_nodes), tuple(thermal_links))
    temperatures = {x.id: x.initial_temperature_c for x in devices}
    first_limit: dict[str, float | None] = {
        x.id: 0.0 if x.initial_temperature_c >= temperature_limit_c else None for x in devices
    }
    buffer_heat = {b.zone: b.capacitance_kj_k * (b.initial_c - b.minimum_c) for b in buffers}
    powered_since: dict[str, float | None] = dict.fromkeys((c.id for c in circuits), None)
    job_map = {x.device_id: x for x in jobs}
    phase = {x.id: 0 for x in jobs}
    remaining = {x.id: x.phases[0].amount for x in jobs}
    complete: dict[str, float] = {}
    starts: dict[str, float] = {}
    job_energy = dict.fromkeys((x.id for x in jobs), 0.0)
    electrical_rows, load_frames, zone_rows, cooling_rows, buffer_rows = [], [], [], [], []
    boundaries = sorted(
        {duration_s}
        | {v for e in events for v in (e.start_s, e.end_s) if 0 < v < duration_s}
        | {x.release_s for x in jobs if 0 < x.release_s < duration_s}
    )
    input_index = 0
    while controller.time_s < duration_s - 1e-9:
        t = controller.time_s
        while input_index + 1 < len(inputs) and inputs[input_index + 1].time_s <= t + 1e-9:
            input_index += 1
        point = inputs[input_index]
        failed = {e.component for e in events if e.start_s <= t < e.end_s}
        dt = min(step_s, duration_s - t, min(b - t for b in boundaries if b > t + 1e-9))
        if input_index + 1 < len(inputs):
            dt = min(dt, inputs[input_index + 1].time_s - t)
        aux_requests = {
            a.id: 0.0 if a.id in failed or failed.intersection(a.dependencies) else a.electric_kw
            for a in auxiliaries
        }
        direct_left = point.utility_kw if point.utility_acceptable else 0.0
        direct: dict[str, float] = {}
        for aux in sorted(
            (a for a in auxiliaries if not a.protected), key=lambda a: (a.priority, a.id)
        ):
            direct[aux.id] = min(direct_left, aux_requests[aux.id])
            direct_left -= direct[aux.id]
        ups_input = replace(point, utility_kw=max(0.0, point.utility_kw - sum(direct.values())))
        util, throttle, loads = {}, {}, []
        for device in devices:
            job = job_map.get(device.id)
            active = job is not None and job.id not in complete and t >= job.release_s
            factor = thermal_throttle_factor(
                temperatures[device.id], device.throttle_c, device.throttle_slope_per_k
            )
            throttle[device.id] = factor
            requested = job.phases[phase[job.id]].utilization if active and job else 0.0
            util[device.id] = requested * factor
            if device.power_cap_kw is not None:
                util[device.id] = min(
                    util[device.id], _utilization_at_power(device, device.power_cap_kw)
                )
            demand = device.electrical.power_kw(util[device.id]) if device.id not in failed else 0.0
            loads.append(UPSLoad(device.id, demand / it_delivery_efficiency))
            if active and job and util[device.id] > 0:
                dt = min(dt, remaining[job.id] / (util[device.id] / requested))
        loads += [
            UPSLoad(a.id, aux_requests[a.id], a.power_factor, a.priority, auxiliary=True)
            for a in protected_aux
        ]
        # Preview changes neither storage nor timers in the actual controller.
        preview = deepcopy(controller).advance(ups_input, loads, dt)
        dt = preview.duration_s
        preview_served = (
            dict(zip(preview.loads.load, preview.loads.served_kw, strict=True)) | direct
        )
        aux_powered = {
            a.id: aux_requests[a.id] > 0 and preview_served.get(a.id, 0) >= a.electric_kw - 1e-8
            for a in auxiliaries
        }
        for circuit in circuits:
            powered = (
                all(aux_powered[a] for a in circuit.auxiliaries)
                and circuit.id not in failed
                and not failed.intersection(circuit.thermal_dependencies)
            )
            if not powered:
                powered_since[circuit.id] = None
            elif powered_since[circuit.id] is None:
                initial_offset = circuit.restart_delay_s + (
                    circuit.capacity_kw / circuit.ramp_kw_per_s if circuit.ramp_kw_per_s else 0
                )
                powered_since[circuit.id] = (
                    t - initial_offset if t == 0 and circuit.initially_running else t
                )
            since = powered_since[circuit.id]
            if since is not None:
                ready = since + circuit.restart_delay_s
                points = [ready]
                if circuit.ramp_kw_per_s is not None:
                    points.append(ready + circuit.capacity_kw / circuit.ramp_kw_per_s)
                dt = min([dt] + [v - t for v in points if v > t + 1e-9])
        actual = controller.advance(ups_input, loads, dt)
        dt = actual.duration_s
        served = dict(zip(actual.loads.load, actual.loads.served_kw, strict=True))
        electrical_rows.append(
            actual.row
            | {
                "unprotected_auxiliary_kw": sum(direct.values()),
                "total_utility_kw": cast(float, actual.row["utility_kw"]) + sum(direct.values()),
            }
        )
        load_frames.append(actual.loads.assign(protected=True))
        if direct:
            load_frames.append(
                pd.DataFrame(
                    [
                        {
                            "time_s": t,
                            "duration_s": dt,
                            "load": a.id,
                            "demand_kw": aux_requests[a.id],
                            "served_kw": direct[a.id],
                            "unserved_kw": aux_requests[a.id] - direct[a.id],
                            "service_interruption_kw": aux_requests[a.id] - direct[a.id],
                            "auxiliary": True,
                            "protected": False,
                            "hold_up_budget_remaining_s": 0.0,
                        }
                        for a in auxiliaries
                        if not a.protected
                    ]
                )
            )
        it_served = {d.id: served[d.id] * it_delivery_efficiency for d in devices}
        q_start, q_end, capacities = {}, {}, {}
        for circuit in circuits:
            since = powered_since[circuit.id]
            ready = since + circuit.restart_delay_s if since is not None else float("inf")

            def capacity_at(
                seconds: float, ready: float = ready, circuit: ZoneCoolingCircuit = circuit
            ) -> float:
                if seconds < ready - 1e-9:
                    return 0.0
                return (
                    min(circuit.capacity_kw, max(0.0, seconds - ready) * circuit.ramp_kw_per_s)
                    if circuit.ramp_kw_per_s
                    else circuit.capacity_kw
                )

            q_start[circuit.id] = capacity_at(t)
            q_end[circuit.id] = capacity_at(t + dt) if t >= ready - 1e-9 else 0.0
            capacities[f"cool:{circuit.id}"] = (q_start[circuit.id] + q_end[circuit.id]) / 2
        requests = {
            d.id: _cooling_request(
                d, temperatures[d.id], it_served[d.id], ambient_c, setpoint_c, dt
            )
            for d in devices
        }
        allocation = allocate_protected_paths(
            thermal_network,
            [ProtectedDemand(f"zone:{d.id}", requests[d.id]) for d in devices],
            capacity_overrides_kw=capacities,
        )
        mechanical = {
            str(r["load"]).removeprefix("zone:"): float(r["served_kw"])
            for r in allocation.loads.to_dict("records")
        }
        removed_start = dict.fromkeys(by_device, 0.0)
        removed_end = dict.fromkeys(by_device, 0.0)
        used_cooling = dict.fromkeys((c.id for c in circuits), 0.0)
        for path in allocation.paths.to_dict("records"):
            source, load = str(path["source"]), str(path["load"])
            allocated = float(path["allocated_kw"])
            if source.startswith("cool:"):
                cid, zid = source.removeprefix("cool:"), load.removeprefix("zone:")
                share = allocated / capacities[source] if capacities[source] > 0 else 0
                removed_start[zid] += share * q_start[cid]
                removed_end[zid] += share * q_end[cid]
                used_cooling[cid] += allocated
        absorb = dict.fromkeys(by_device, 0.0)
        restore_requests = dict.fromkeys(by_device, 0.0)
        for buffer in buffers:
            enabled = all(aux_powered[x] for x in buffer.required_auxiliaries)
            room = (
                buffer.capacitance_kj_k * (buffer.maximum_c - buffer.minimum_c)
                - buffer_heat[buffer.zone]
            )
            if enabled:
                absorb[buffer.zone] = min(
                    max(0.0, requests[buffer.zone] - mechanical[buffer.zone]),
                    buffer.max_absorption_kw,
                    max(0.0, room) / dt,
                )
                if absorb[buffer.zone] <= 1e-9:
                    restore_requests[buffer.zone] = min(
                        buffer.max_restoration_kw, max(0.0, buffer_heat[buffer.zone]) / dt
                    )
        # Restoration is constant over this segment. Reserve its power from the
        # minimum instantaneous residual ramp capacity, not only average capacity.
        spare = {
            f"cool:{c.id}": max(
                0.0,
                min(q_start[c.id], q_end[c.id])
                * (1 - used_cooling[c.id] / capacities[f"cool:{c.id}"]),
            )
            if capacities[f"cool:{c.id}"] > 0
            else 0.0
            for c in circuits
        }
        restoration = allocate_protected_paths(
            thermal_network,
            [ProtectedDemand(f"zone:{d.id}", restore_requests[d.id]) for d in devices],
            capacity_overrides_kw=spare,
        )
        restore = {
            str(r["load"]).removeprefix("zone:"): float(r["served_kw"])
            for r in restoration.loads.to_dict("records")
        }
        for buffer in buffers:
            before = buffer_heat[buffer.zone]
            buffer_heat[buffer.zone] = min(
                buffer.capacitance_kj_k * (buffer.maximum_c - buffer.minimum_c),
                max(0.0, before + (absorb[buffer.zone] - restore[buffer.zone]) * dt),
            )
            buffer_rows.append(
                {
                    "time_s": t,
                    "duration_s": dt,
                    "zone": buffer.zone,
                    "temperature_c": buffer.minimum_c
                    + buffer_heat[buffer.zone] / buffer.capacitance_kj_k,
                    "heat_start_kj": before,
                    "stored_heat_kj": buffer_heat[buffer.zone],
                    "absorbed_kw": absorb[buffer.zone],
                    "restored_kw": restore[buffer.zone],
                }
            )
        for circuit in circuits:
            extra = float(
                restoration.paths.loc[
                    restoration.paths.source == f"cool:{circuit.id}", "allocated_kw"
                ].sum()
            )
            since = powered_since[circuit.id]
            cooling_rows.append(
                {
                    "time_s": t,
                    "duration_s": dt,
                    "circuit": circuit.id,
                    "zones": circuit.zones,
                    "powered": powered_since[circuit.id] is not None,
                    "restart_ready_s": None if since is None else since + circuit.restart_delay_s,
                    "capacity_start_kw": q_start[circuit.id],
                    "capacity_end_kw": q_end[circuit.id],
                    "zone_cooling_kw": used_cooling[circuit.id],
                    "buffer_restoration_kw": extra,
                }
            )
        for device in devices:
            before = temperatures[device.id]
            q0 = removed_start[device.id] + absorb[device.id]
            slope = (removed_end[device.id] - removed_start[device.id]) / dt
            after = _temperature(
                device.zone, before, ambient_c, it_served[device.id], q0, slope, dt
            )
            first, exposed, peak = _limit_exposure(
                device.zone,
                before,
                ambient_c,
                it_served[device.id],
                q0,
                slope,
                dt,
                temperature_limit_c,
            )
            if first_limit[device.id] is None and first is not None:
                first_limit[device.id] = t + first
            temperatures[device.id] = after
            job = job_map.get(device.id)
            progress = 0.0
            throttled_work = 0.0
            if job and job.id not in complete and t >= job.release_s:
                requested_util = job.phases[phase[job.id]].utilization
                throttled_work = dt * (1 - throttle[device.id])
                effective_util = (
                    min(util[device.id], _utilization_at_power(device, it_served[device.id]))
                    if device.id not in failed
                    else 0
                )
                progress = min(remaining[job.id], dt * effective_util / requested_util)
                if progress > 0:
                    starts.setdefault(job.id, t)
                remaining[job.id] -= progress
                job_energy[job.id] += it_served[device.id] * dt / 3600
                if remaining[job.id] <= 1e-8:
                    phase[job.id] += 1
                    if phase[job.id] == len(job.phases):
                        complete[job.id] = t + dt
                    else:
                        remaining[job.id] = job.phases[phase[job.id]].amount
            zone_rows.append(
                {
                    "time_s": t,
                    "duration_s": dt,
                    "zone": device.id,
                    "temperature_start_c": before,
                    "temperature_c": after,
                    "peak_temperature_c": peak,
                    "it_served_kw": it_served[device.id],
                    "it_ups_output_kw": served[device.id],
                    "it_delivery_loss_kw": served[device.id] - it_served[device.id],
                    "mechanical_cooling_kw": mechanical[device.id],
                    "buffer_absorption_kw": absorb[device.id],
                    "thermal_limit_exposure_s": exposed,
                    "thermal_throttle_factor": throttle[device.id],
                    "completed_work_s": progress,
                    "thermal_throttled_work_s": throttled_work,
                    "time_to_limit_s": first_limit[device.id],
                }
            )
    job_rows = [
        {
            "job": j.id,
            "device_id": j.device_id,
            "completion_s": complete.get(j.id, float("nan")),
            "start_s": starts.get(j.id, float("nan")),
            "completed": j.id in complete,
            "remaining_work_s": 0
            if j.id in complete
            else remaining[j.id] + sum(p.amount for p in j.phases[phase[j.id] + 1 :]),
            "deadline_missed": complete[j.id] > j.deadline_s
            if j.id in complete
            else duration_s >= j.deadline_s,
            "assigned_energy_kwh": job_energy[j.id],
        }
        for j in jobs
    ]
    electrical, load_frame, zones = (
        pd.DataFrame(electrical_rows),
        pd.concat(load_frames, ignore_index=True),
        pd.DataFrame(zone_rows),
    )
    aux_rows = load_frame.loc[load_frame.auxiliary & load_frame.protected]
    it_rows = load_frame.loc[~load_frame.auxiliary]
    return CoolingRecoveryResult(
        electrical,
        load_frame,
        zones,
        pd.DataFrame(cooling_rows),
        pd.DataFrame(buffer_rows),
        pd.DataFrame(job_rows),
        {
            "battery_final_kwh": controller.energy_kwh,
            "protected_auxiliary_kwh": float(
                (aux_rows.served_kw * aux_rows.duration_s).sum() / 3600
            ),
            "unprotected_auxiliary_kwh": float(
                (electrical.unprotected_auxiliary_kw * electrical.duration_s).sum() / 3600
            ),
            "it_electrically_unserved_kwh": float(
                (it_rows.unserved_kw * it_rows.duration_s).sum() / 3600
            ),
            "it_terminal_unserved_kwh": float(
                (it_rows.unserved_kw * it_rows.duration_s).sum() / 3600 * it_delivery_efficiency
            ),
            "it_delivery_loss_kwh": float(
                (zones.it_delivery_loss_kw * zones.duration_s).sum() / 3600
            ),
            "it_interruption_load_seconds": float(
                it_rows.loc[it_rows.service_interruption_kw > 1e-8, "duration_s"].sum()
            ),
            "thermal_limit_exposure_zone_seconds": float(zones.thermal_limit_exposure_s.sum()),
            "peak_temperature_c": float(zones.peak_temperature_c.max()),
            "unfinished_work_s": sum(
                remaining[j.id] + sum(p.amount for p in j.phases[phase[j.id] + 1 :])
                for j in jobs
                if j.id not in complete
            ),
            "thermal_throttled_work_s": float(zones.thermal_throttled_work_s.sum()),
        },
    )
