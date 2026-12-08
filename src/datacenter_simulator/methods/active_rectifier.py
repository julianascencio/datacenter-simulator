"""Finite-energy DC load/storage coupled through one constrained active front end."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from datacenter_simulator.methods.converter_capability import solve_pq_delivery
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.power_quality import solve_pcc
from datacenter_simulator.models.active_rectifier import ActiveRectifier
from datacenter_simulator.models.devices import finite, fraction
from datacenter_simulator.models.power_quality import WeakGrid


@dataclass
class ActiveRectifierResult:
    timeseries: pd.DataFrame
    summary: dict[str, float]


def simulate_active_rectifier(
    profile: pd.DataFrame,
    grid: WeakGrid,
    converter: ActiveRectifier,
    *,
    battery: Battery | None = None,
    initial_energy_kwh: float | None = None,
    terminal_soc: float | None = None,
) -> ActiveRectifierResult:
    """Replay interval-held requests with explicit deficits and common ratings.

    Required columns: time_s, dc_load_kw, dc_voltage_v, q_request_mvar.
    Optional storage_request_kw is positive battery discharge at the DC bus;
    negative requests charge. Optional available_fraction scales the qualified
    converter bank ratings. Optional background_p_mw/background_q_mvar describe
    other AC loads at the PCC. AC P is positive injection (export); Q positive
    injection. The battery first covers any converter-induced DC service deficit.

    DC-bus voltage is supplied, not regulated by this model. The AC network must
    remain solvable; a DC battery cannot establish grid-forming/islanding ability.
    Constant per-interval storage power is limited by its full-interval inventory.
    Terminal SOC is an optional acceptance condition, not an implicit free reset.
    """
    required = ["time_s", "dc_load_kw", "dc_voltage_v", "q_request_mvar"]
    if not set(required).issubset(profile.columns) or len(profile) < 2:
        raise ValueError("need >=2 interval-start rows with DC load, voltage and Q request")
    frame = profile.copy()
    defaults = {
        "storage_request_kw": 0.0,
        "available_fraction": 1.0,
        "background_p_mw": 0.0,
        "background_q_mvar": 0.0,
    }
    for column, default in defaults.items():
        if column not in frame:
            frame[column] = default
    values = frame[required + list(defaults)].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("rectifier profile values must be finite")
    times = frame.time_s.to_numpy(dtype=float)
    dt = float(times[1] - times[0])
    if times[0] != 0 or dt <= 0 or not np.allclose(np.diff(times), dt, rtol=1e-9, atol=1e-9):
        raise ValueError("time_s must start at zero with uniform positive intervals")
    if (frame.dc_load_kw < 0).any() or (frame.dc_voltage_v <= 0).any():
        raise ValueError("DC demand must be nonnegative and voltage positive")
    if not frame.available_fraction.between(0, 1).all():
        raise ValueError("available_fraction must lie within 0..1")
    if abs(converter.ac.nominal_ac_kv - grid.nominal_kv) > 1e-9:
        raise ValueError("converter and PCC nominal AC voltage boundaries must agree")
    if battery is None:
        if initial_energy_kwh not in (None, 0) or terminal_soc is not None:
            raise ValueError("storage inventory and terminal SOC require a battery")
        floor = ceiling = energy = 0.0
    else:
        floor = battery.capacity_kwh * battery.minimum_soc
        ceiling = battery.capacity_kwh * battery.maximum_soc
        energy = (
            battery.capacity_kwh * battery.initial_soc
            if initial_energy_kwh is None
            else initial_energy_kwh
        )
        finite("initial_energy_kwh", energy, floor)
        if energy > ceiling:
            raise ValueError("initial energy exceeds maximum SOC")
        if terminal_soc is not None:
            fraction("terminal_soc", terminal_soc)
            if not battery.minimum_soc <= terminal_soc <= battery.maximum_soc:
                raise ValueError("terminal SOC must lie within the battery operating window")
    initial = energy
    hours = dt / 3600
    rows = []
    for raw in values:
        (
            time,
            load,
            voltage,
            requested_q,
            requested_storage,
            available,
            background_p,
            background_q,
        ) = map(float, raw)
        input_availability = available
        start = energy
        discharge_limit = charge_limit = 0.0
        if battery is not None:
            discharge_limit = min(
                battery.max_discharge_kw,
                max(0.0, energy - floor) * battery.discharge_efficiency / hours,
            )
            charge_limit = min(
                battery.max_charge_kw,
                max(0.0, ceiling - energy) / (battery.charge_efficiency * hours),
            )
        storage_target = float(np.clip(requested_storage, -charge_limit, discharge_limit))
        in_range = converter.minimum_dc_v <= voltage <= converter.maximum_dc_v
        if not in_range:
            available = 0.0
            storage_target = discharge_limit = charge_limit = 0.0
        dc_limit_mw = voltage * converter.dc_current_limit_a * available / 1e6
        dc_request_kw = load - storage_target
        ac_request = (
            -dc_request_kw / converter.rectifying_efficiency / 1000
            if dc_request_kw >= 0
            else -dc_request_kw * converter.inverting_efficiency / 1000
        )
        export_limit = min(dc_limit_mw, max(0.0, discharge_limit - load) / 1000)

        def voltage_for(
            p: float,
            q: float,
            background_p: float = background_p,
            background_q: float = background_q,
        ) -> float:
            return abs(solve_pcc(grid, background_p - p, background_q - q).voltage_pu)

        delivery = solve_pq_delivery(
            ac_request,
            requested_q,
            converter.ac,
            voltage_for,
            voltage_guess_pu=grid.source_voltage_pu,
            priority=converter.priority,
            p_bounds_mw=(
                -dc_limit_mw / converter.rectifying_efficiency,
                export_limit * converter.inverting_efficiency,
            ),
            available_fraction=available,
        )
        p, q = delivery.p_mw, delivery.q_mvar
        dc_delivered = (
            -p * 1000 * converter.rectifying_efficiency
            if p <= 0
            else -p * 1000 / converter.inverting_efficiency
        )
        storage_power = float(np.clip(load - dc_delivered, -charge_limit, discharge_limit))
        served = min(load, max(0.0, dc_delivered + storage_power))
        battery_loss = 0.0
        if battery is not None:
            battery_loss = max(storage_power, 0) * (1 / battery.discharge_efficiency - 1) + max(
                -storage_power, 0
            ) * (1 - battery.charge_efficiency)
            energy -= (storage_power + battery_loss) * hours
            if not floor - 1e-7 <= energy <= ceiling + 1e-7:
                raise RuntimeError("storage replay exceeded its inventory envelope")
            energy = min(ceiling, max(floor, energy))
        conversion_loss = -p * 1000 - dc_delivered
        reasons = list(delivery.limiting_constraints)
        if not in_range:
            reasons.append("dc_voltage")
        if abs(dc_delivered) >= dc_limit_mw * 1000 - 1e-7 and abs(ac_request - p) > 1e-8:
            reasons.append("dc_current")
        if abs(storage_target - requested_storage) > 1e-7 or served < load - 1e-7:
            reasons.append("storage_power_or_inventory")
        rows.append(
            {
                "time_s": time,
                "dc_load_kw": load,
                "dc_voltage_v": voltage,
                "available_fraction": input_availability,
                "requested_p_mw": ac_request,
                "requested_q_mvar": requested_q,
                "delivered_p_mw": p,
                "delivered_q_mvar": q,
                "unmet_q_mvar": requested_q - q,
                "voltage_pu": delivery.voltage_pu,
                "ac_current_a": delivery.current_a,
                "converter_mva": abs(complex(p, q)),
                "available_mva": delivery.limit_mva,
                "dc_current_a": abs(dc_delivered) * 1000 / voltage,
                "dc_converter_kw": dc_delivered,
                "served_dc_kw": served,
                "unserved_dc_kw": load - served,
                "storage_request_kw": requested_storage,
                "storage_power_kw": storage_power,
                "storage_loss_kw": battery_loss,
                "energy_start_kwh": start,
                "energy_end_kwh": energy,
                "converter_loss_kw": conversion_loss,
                "dc_balance_error_kw": dc_delivered + storage_power - served,
                "energy_balance_error_kwh": energy - start + (storage_power + battery_loss) * hours,
                "limiting_constraints": ";".join(dict.fromkeys(reasons)),
            }
        )
    result = pd.DataFrame(rows)
    if (
        terminal_soc is not None
        and battery is not None
        and energy < terminal_soc * battery.capacity_kwh - 1e-7
    ):
        raise ValueError("replay does not meet the declared terminal SOC")
    return ActiveRectifierResult(
        result,
        {
            "served_dc_kwh": float(result.served_dc_kw.sum() * hours),
            "unserved_dc_kwh": float(result.unserved_dc_kw.sum() * hours),
            "net_ac_import_kwh": float(-result.delivered_p_mw.sum() * 1000 * hours),
            "converter_loss_kwh": float(result.converter_loss_kw.sum() * hours),
            "storage_loss_kwh": float(result.storage_loss_kw.sum() * hours),
            "initial_energy_kwh": initial,
            "terminal_energy_kwh": energy,
            "unmet_var_mvarh": float(result.unmet_q_mvar.abs().sum() * hours),
            "maximum_ac_current_a": float(result.ac_current_a.max()),
            "max_dc_balance_error_kw": float(result.dc_balance_error_kw.abs().max()),
        },
    )
