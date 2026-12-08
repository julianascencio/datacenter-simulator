"""Causal cohort-to-meter buffering with finite inventory and interval integrals."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import exp, expm1, log

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.buffering import BufferLayer, Cohort, SamplingSpec
from datacenter_simulator.models.devices import finite


@dataclass
class CohortAggregate:
    profile: pd.DataFrame
    cohorts: pd.DataFrame
    summary: dict[str, float]


def pulse_trace(
    *, period_steps: int, on_steps: int, cycles: int, peak_kw: float, idle_kw: float = 0
) -> tuple[float, ...]:
    """Explicit synthetic interval-held pulse; complete periods preserve energy."""
    if any(type(value) is not int for value in (period_steps, on_steps, cycles)):
        raise ValueError("pulse lengths and cycles must be integers")
    if not 0 < on_steps <= period_steps or cycles < 1 or period_steps * cycles < 2:
        raise ValueError("invalid pulse duty, period or cycle count")
    finite("idle_kw", idle_kw)
    finite("peak_kw", peak_kw, idle_kw)
    return tuple([peak_kw] * on_steps + [idle_kw] * (period_steps - on_steps)) * cycles


def aggregate_cohorts(cohorts: Sequence[Cohort], *, dt_seconds: float) -> CohortAggregate:
    """Roll complete periodic copies without changing energy or useful work."""
    finite("dt_seconds", dt_seconds, strict=True)
    if not cohorts or len({cohort.name for cohort in cohorts}) != len(cohorts):
        raise ValueError("cohorts must be nonempty with unique names")
    length = len(cohorts[0].trace_kw)
    if any(len(cohort.trace_kw) != length for cohort in cohorts):
        raise ValueError("cohort traces must cover the same complete periodic window")
    frame = pd.DataFrame({"time_s": np.arange(length) * dt_seconds})
    load = np.zeros(length)
    rows = []
    for cohort in cohorts:
        offsets = (
            cohort.independent_offsets_steps
            if cohort.timing == "independent"
            else (0,) * cohort.count
        )
        aggregate = (
            sum(
                (
                    np.roll(np.asarray(cohort.trace_kw), offset + cohort.phase_offset_steps)
                    for offset in offsets
                ),
                np.zeros(length),
            )
            * cohort.weight
        )
        frame[f"cohort_{cohort.name}_kw"] = aggregate
        load += aggregate
        rows.append(
            {
                "cohort": cohort.name,
                "timing": cohort.timing,
                "count": cohort.count,
                "weight": cohort.weight,
                "energy_kwh": float(aggregate.sum() * dt_seconds / 3600),
                "useful_work_units": cohort.work_units_per_trace * cohort.count * cohort.weight,
            }
        )
    frame["load_kw"] = load
    details = pd.DataFrame(rows)
    return CohortAggregate(
        frame,
        details,
        {
            "energy_kwh": float(load.sum() * dt_seconds / 3600),
            "peak_kw": float(np.max(load)),
            "useful_work_units": float(details.useful_work_units.sum()),
        },
    )


@dataclass
class BufferReplayResult:
    timeseries: pd.DataFrame
    layers: pd.DataFrame
    summary: dict[str, float | str]


@dataclass
class _Actuation:
    state_end_kw: float
    start_kw: float
    end_kw: float
    mean_kw: float
    loss_kw: float
    energy_kwh: float
    unmet_kwh: float
    peak_discharge_kw: float
    peak_charge_kw: float
    reasons: tuple[str, ...]


def _instantaneous(power: float, energy: float, battery: Battery) -> float:
    if power > 0 and energy <= battery.minimum_soc * battery.capacity_kwh + 1e-12:
        return 0.0
    if power < 0 and energy >= battery.maximum_soc * battery.capacity_kwh - 1e-12:
        return 0.0
    return power


def _actuate(
    request: float,
    previous: float,
    energy: float,
    dt: float,
    layer: BufferLayer,
    charge_limit: float,
    discharge_limit: float,
) -> _Actuation:
    """Exact held-command first-order integration, split at zero and SOC hits."""
    battery, tau = layer.battery, layer.actuator_tau_s
    target = float(np.clip(request, -charge_limit, discharge_limit))
    initial = float(np.clip(previous, -charge_limit, discharge_limit))
    reasons: list[str] = []
    if request > discharge_limit + 1e-9:
        reasons.append("discharge_power")
    if request < -charge_limit - 1e-9:
        reasons.append("charge_power")
    if abs(initial - previous) > 1e-9:
        reasons.append("instantaneous_power_derating")

    def power(t: float) -> float:
        return target if tau == 0 else target + (initial - target) * exp(-t / tau)

    def integral(t: float) -> float:
        return target * t - (0 if tau == 0 else (initial - target) * tau * expm1(-t / tau))

    cuts = [0.0, dt]
    if tau > 0 and initial * target < 0:
        zero = tau * log((initial - target) / -target)
        if 0 < zero < dt:
            cuts.insert(1, zero)
    start_power = _instantaneous(power(0), energy, battery)
    delivered = losses = unmet = peak_discharge = peak_charge = 0.0
    floor = battery.capacity_kwh * battery.minimum_soc
    ceiling = battery.capacity_kwh * battery.maximum_soc
    for begin, end in zip(cuts[:-1], cuts[1:], strict=True):
        requested_integral = integral(end) - integral(begin)
        positive = requested_integral >= 0
        factor = 1 / battery.discharge_efficiency if positive else battery.charge_efficiency
        available = max(0.0, energy - floor if positive else ceiling - energy)
        need = abs(requested_integral) * factor / 3600
        stop = end
        if need > available + 1e-12:
            stop = (
                begin
                if available <= 1e-12
                else float(
                    brentq(
                        lambda t, begin=begin, factor=factor, available=available: (
                            abs(integral(t) - integral(begin)) * factor / 3600 - available
                        ),
                        begin,
                        end,
                        xtol=1e-12,
                    )
                )
            )
            reasons.append("minimum_soc" if positive else "maximum_soc")
        amount = integral(stop) - integral(begin)
        loss = amount * (factor - 1)
        energy -= (amount + loss) / 3600
        energy = min(ceiling, max(floor, energy))
        delivered += amount
        losses += loss
        unmet += abs(request * (stop - begin) - amount) + abs(request) * (end - stop)
        if stop > begin:
            peak_discharge = max(peak_discharge, power(begin), power(stop))
            peak_charge = max(peak_charge, -power(begin), -power(stop))
    if abs(integral(dt) / dt - target) > 1e-9:
        reasons.append("actuator_response")
    final = power(dt)
    return _Actuation(
        final,
        start_power,
        _instantaneous(final, energy, battery),
        delivered / dt,
        losses / dt,
        energy,
        unmet / 3600,
        peak_discharge,
        peak_charge,
        tuple(dict.fromkeys(reasons)),
    )


def _resolution(spec: SamplingSpec, dt: float) -> str:
    acquisition = spec.acquisition_interval_s or dt
    reasons = []
    if spec.semantics != "interval_start_hold":
        reasons.append(f"{spec.semantics} samples need a held-waveform approximation")
    if dt < acquisition - 1e-12:
        reasons.append("reporting interval is finer than the acquisition interval")
    if spec.shortest_event_s is not None:
        if max(dt, acquisition) * spec.minimum_samples_per_event > spec.shortest_event_s + 1e-12:
            reasons.append("too few acquired samples for the declared shortest event")
    if spec.required_bandwidth_hz is not None:
        if spec.bandwidth_hz is None or spec.bandwidth_hz < spec.required_bandwidth_hz:
            reasons.append("declared acquisition bandwidth is insufficient or unknown")
    if reasons and spec.require_resolved:
        raise ValueError("unresolved event/ramp claim: " + "; ".join(reasons))
    return (
        "unresolved: " + "; ".join(reasons)
        if reasons
        else "resolved declared held model; physical subinterval peaks unverified"
    )


def replay_buffers(
    profile: pd.DataFrame,
    layers: Sequence[BufferLayer],
    *,
    input_boundary: str,
    sampling: SamplingSpec | None = None,
    power_limits: Mapping[str, pd.DataFrame] | None = None,
) -> BufferReplayResult:
    """Causal sampled controllers; exact finite-energy actuator integrals.

    Rows are complete intervals starting at time_s=0, including the last row.
    Controllers see the downstream *start* power, never its future interval mean.
    Delays must be integer multiples of the reporting interval; no rounding or
    anticipatory feed-forward is introduced. Prehistory holds the initial load
    measurement and zero storage command. Positive storage power discharges.

    Optional per-layer power_limits frames contain time_s, max_charge_kw and
    max_discharge_kw, at the same storage boundary. They cap the existing Battery
    ratings and can consume an externally qualified current/module/age envelope.
    Signed upstream residuals include export; grid acceptance is a separate check.
    """
    if not input_boundary or not {"time_s", "load_kw"}.issubset(profile) or len(profile) < 2:
        raise ValueError("need a named input boundary and >=2 rows of time_s/load_kw")
    values = profile[["time_s", "load_kw"]].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values[:, 1] < 0).any():
        raise ValueError("input demand must be finite and nonnegative")
    times, demand = values[:, 0], values[:, 1]
    dt = float(times[1] - times[0])
    if times[0] != 0 or dt <= 0 or not np.allclose(np.diff(times), dt, atol=1e-9, rtol=1e-9):
        raise ValueError("time_s must start at zero with uniform positive intervals")
    sampling = SamplingSpec() if sampling is None else sampling
    resolution = _resolution(sampling, dt)
    if len({layer.name for layer in layers}) != len(layers):
        raise ValueError("layer names must be unique")
    if len({layer.storage_id for layer in layers}) != len(layers):
        raise ValueError("one physical storage inventory cannot be credited at multiple layers")
    limits = {} if power_limits is None else dict(power_limits)
    if set(limits) - {layer.name for layer in layers}:
        raise ValueError("power envelope refers to an unknown layer")
    states, references, energies, initial_energies = [], [], [], []
    histories: list[list[float]] = []
    commands: list[list[float]] = []
    delays: list[tuple[int, int]] = []
    envelopes = []
    boundary = input_boundary
    visited_boundaries = {input_boundary}
    for layer in layers:
        if layer.measurement_boundary != boundary:
            raise ValueError(
                "layer measurement boundary must match the preceding upstream boundary"
            )
        if layer.upstream_boundary in visited_boundaries:
            raise ValueError("the physical buffering chain cannot revisit an earlier boundary")
        boundary = layer.upstream_boundary
        visited_boundaries.add(boundary)
        counts = []
        for delay in (layer.measurement_delay_s, layer.command_delay_s):
            count = round(delay / dt)
            if not np.isclose(count * dt, delay, atol=1e-9, rtol=1e-9):
                raise ValueError("delay must be an integer number of reporting intervals")
            counts.append(count)
        delays.append((counts[0], counts[1]))
        energy = (
            layer.battery.capacity_kwh * layer.battery.initial_soc
            if layer.initial_energy_kwh is None
            else layer.initial_energy_kwh
        )
        energies.append(energy)
        initial_energies.append(energy)
        states.append(0.0)
        histories.append([])
        commands.append([])
        references.append(0.0)
        envelope = np.tile(
            [layer.battery.max_charge_kw, layer.battery.max_discharge_kw], (len(times), 1)
        )
        if layer.name in limits:
            frame = limits[layer.name]
            required = ["time_s", "max_charge_kw", "max_discharge_kw"]
            if not set(required).issubset(frame) or len(frame) != len(times):
                raise ValueError(
                    "power envelope needs matching rows, time_s and charge/discharge limits"
                )
            limits_array = frame[required].to_numpy(dtype=float)
            if not np.isfinite(limits_array).all() or (limits_array[:, 1:] < 0).any():
                raise ValueError("power envelope limits must be finite and nonnegative")
            if not np.allclose(limits_array[:, 0], times, rtol=1e-9, atol=1e-9):
                raise ValueError("power envelope timestamps must match the input profile")
            envelope = np.minimum(envelope, limits_array[:, 1:])
        envelopes.append(envelope)
    rows, layer_rows = [], []
    for k, (time, load) in enumerate(zip(times, demand, strict=True)):
        upstream_start = upstream_end = upstream_mean = float(load)
        total_loss = total_auxiliary = 0.0
        for j, layer in enumerate(layers):
            downstream_start, downstream_mean = upstream_start, upstream_mean
            histories[j].append(downstream_start)
            measured = histories[j][max(0, k - delays[j][0])]
            reference = measured + layer.auxiliary_kw
            if k:
                delta = layer.grid_ramp_kw_per_s * dt
                reference = float(np.clip(reference, references[j] - delta, references[j] + delta))
            references[j] = reference
            charge_limit, discharge_limit = map(float, envelopes[j][k])
            target_soc = layer.battery.initial_soc if layer.target_soc is None else layer.target_soc
            recovery = 0.0
            if layer.recharge_policy == "target_soc":
                recovery = -min(
                    charge_limit,
                    max(0.0, target_soc * layer.battery.capacity_kwh - energies[j])
                    * 3600
                    / layer.recharge_tau_s,
                )
            request = measured + layer.auxiliary_kw - reference + recovery
            commands[j].append(request)
            command = commands[j][k - delays[j][1]] if k >= delays[j][1] else 0.0
            start_energy = energies[j]
            step = _actuate(
                command, states[j], start_energy, dt, layer, charge_limit, discharge_limit
            )
            states[j], energies[j] = step.state_end_kw, step.energy_kwh
            upstream_start += layer.auxiliary_kw - step.start_kw
            upstream_end += layer.auxiliary_kw - step.end_kw
            upstream_mean += layer.auxiliary_kw - step.mean_kw
            total_auxiliary += layer.auxiliary_kw
            total_loss += step.loss_kw
            layer_rows.append(
                {
                    "time_s": float(time),
                    "layer": layer.name,
                    "storage_id": layer.storage_id,
                    "measurement_boundary": layer.measurement_boundary,
                    "upstream_boundary": layer.upstream_boundary,
                    "downstream_start_kw": downstream_start,
                    "downstream_mean_kw": downstream_mean,
                    "measured_kw": measured,
                    "grid_reference_kw": reference,
                    "recharge_request_kw": recovery,
                    "requested_power_kw": request,
                    "delayed_command_kw": command,
                    "delivered_start_kw": step.start_kw,
                    "delivered_end_kw": step.end_kw,
                    "delivered_power_kw": step.mean_kw,
                    "actuator_state_end_kw": step.state_end_kw,
                    "peak_discharge_kw": step.peak_discharge_kw,
                    "peak_charge_kw": step.peak_charge_kw,
                    "upstream_start_kw": upstream_start,
                    "upstream_end_kw": upstream_end,
                    "upstream_kw": upstream_mean,
                    "storage_loss_kw": step.loss_kw,
                    "auxiliary_kw": layer.auxiliary_kw,
                    "heat_kw": step.loss_kw + layer.auxiliary_kw,
                    "energy_start_kwh": start_energy,
                    "energy_end_kwh": step.energy_kwh,
                    "unmet_support_kwh": step.unmet_kwh,
                    "mean_reference_error_kwh": abs(upstream_mean - reference) * dt / 3600,
                    "max_charge_kw": charge_limit,
                    "max_discharge_kw": discharge_limit,
                    "saturation_reason": ";".join(step.reasons),
                    "energy_balance_error_kwh": step.energy_kwh
                    - start_energy
                    + (step.mean_kw + step.loss_kw) * dt / 3600,
                    "boundary_balance_error_kw": upstream_mean
                    - downstream_mean
                    - layer.auxiliary_kw
                    + step.mean_kw,
                }
            )
        rows.append(
            {
                "time_s": float(time),
                "load_kw": float(load),
                "upstream_start_kw": upstream_start,
                "upstream_end_kw": upstream_end,
                "upstream_kw": upstream_mean,
                "auxiliary_kw": total_auxiliary,
                "storage_loss_kw": total_loss,
                "heat_kw": total_auxiliary + total_loss,
            }
        )
    for layer, energy in zip(layers, energies, strict=True):
        if (
            layer.terminal_soc is not None
            and energy < layer.terminal_soc * layer.battery.capacity_kwh - 1e-9
        ):
            raise ValueError(f"layer {layer.name} does not meet its declared terminal SOC")
    frame, detail = pd.DataFrame(rows), pd.DataFrame(layer_rows)
    hours = dt / 3600
    upstream_energy, load_energy = (
        float(frame.upstream_kw.sum() * hours),
        float(demand.sum() * hours),
    )
    loss_energy = float(frame.storage_loss_kw.sum() * hours)
    auxiliary_energy = float(frame.auxiliary_kw.sum() * hours)
    depletion = sum(initial_energies) - sum(energies)
    return BufferReplayResult(
        frame,
        detail,
        {
            "input_boundary": input_boundary,
            "upstream_boundary": boundary,
            "input_semantics": sampling.semantics,
            "resolution_status": resolution,
            "load_energy_kwh": load_energy,
            "upstream_net_energy_kwh": upstream_energy,
            "storage_loss_kwh": loss_energy,
            "auxiliary_energy_kwh": auxiliary_energy,
            "initial_storage_energy_kwh": sum(initial_energies),
            "terminal_storage_energy_kwh": sum(energies),
            "net_inventory_depletion_kwh": depletion,
            "upstream_peak_start_kw": float(frame.upstream_start_kw.max()),
            "upstream_peak_interval_mean_kw": float(frame.upstream_kw.max()),
            "upstream_minimum_interval_mean_kw": float(frame.upstream_kw.min()),
            "sampled_ramp_kw_per_s": float(np.abs(np.diff(frame.upstream_kw)).max() / dt),
            "energy_balance_error_kwh": upstream_energy
            + depletion
            - load_energy
            - loss_energy
            - auxiliary_energy,
            "unmet_support_kwh": 0.0 if detail.empty else float(detail.unmet_support_kwh.sum()),
            "mean_reference_error_kwh": 0.0
            if detail.empty
            else float(detail.mean_reference_error_kwh.sum()),
        },
    )
