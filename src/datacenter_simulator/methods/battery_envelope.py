"""One bounded battery step reused by target, facility dispatch and outage replays."""

from dataclasses import asdict, dataclass, replace
from typing import Any

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.generation import validate_timeline
from datacenter_simulator.models.battery_envelope import (
    BatteryEnvelope,
    BatteryReplacement,
    BatteryState,
    BatteryWarranty,
    LinearBatteryAgeing,
)
from datacenter_simulator.models.devices import finite


@dataclass(frozen=True)
class BatteryStep:
    state: BatteryState
    values: dict[str, float]


@dataclass
class BatteryEnvelopeResult:
    timeseries: pd.DataFrame
    final_state: BatteryState
    summary: dict[str, float | str]
    warranty: dict[str, str]
    replacement_events: pd.DataFrame
    provenance: dict[str, Any]


def battery_envelope_step(
    state: BatteryState,
    envelope: BatteryEnvelope,
    *,
    target_kw: float,
    temperature_c: float,
    dt_hours: float,
    supplied_health: float | None = None,
    ageing: LinearBatteryAgeing | None = None,
    warranty: BatteryWarranty | None = None,
) -> BatteryStep:
    """Clip a requested converter power; positive discharges, negative charges.

    Auxiliary demand is a separate external-bus load, never free energy. The
    returned ``net_bus_kw`` is discharge minus charge minus auxiliaries.
    Inventory above a changed maximum is explicitly removed from accessible
    storage and reported; it is not assumed to be exported or dissipated heat.
    Inventory below a changed reserve is retained without artificial refill.
    Maps already include health/temperature factors; they are applied once.
    """
    if not np.isfinite(target_kw):
        raise ValueError("target_kw must be finite")
    if supplied_health is not None and ageing is not None:
        raise ValueError("use supplied health OR an ageing model, never both")
    health = state.state_of_health if supplied_health is None else supplied_health
    limits = envelope.lookup(temperature_c, health, dt_hours=dt_hours)
    floor = limits.capacity_kwh * envelope.minimum_soc
    ceiling = limits.capacity_kwh * envelope.maximum_soc
    start = min(state.energy_kwh, ceiling)
    removed = state.energy_kwh - start
    charge = min(
        max(0.0, -target_kw),
        limits.charge_kw,
        max(0.0, ceiling - start) / (limits.charge_efficiency * dt_hours),
    )
    discharge = min(
        max(0.0, target_kw),
        limits.discharge_kw,
        max(0.0, start - floor) * limits.discharge_efficiency / dt_hours,
    )
    end = (
        start
        + (charge * limits.charge_efficiency - discharge / limits.discharge_efficiency) * dt_hours
    )
    if ageing is not None:
        health -= (
            ageing.calendar_loss_per_year * dt_hours / 8760
            + ageing.discharge_loss_per_reference_cycle
            * discharge
            * dt_hours
            / ageing.reference_discharge_kwh
        )
        end_limits = envelope.lookup(temperature_c, health, dt_hours=dt_hours)
        accessible = min(end, end_limits.capacity_kwh * envelope.maximum_soc)
        removed += end - accessible
        end = accessible
    delivered = discharge - charge
    shortfall = max(0.0, abs(target_kw) - abs(delivered))
    outside_temperature = False
    if warranty is not None and warranty.temperature_range_c is not None:
        low, high = warranty.temperature_range_c
        outside_temperature = not low <= temperature_c <= high
    updated = replace(
        state,
        energy_kwh=max(0.0, end),
        state_of_health=health,
        calendar_hours=state.calendar_hours + dt_hours,
        charge_bus_kwh=state.charge_bus_kwh + charge * dt_hours,
        discharge_bus_kwh=state.discharge_bus_kwh + discharge * dt_hours,
        peak_charge_kw=max(state.peak_charge_kw, charge),
        peak_discharge_kw=max(state.peak_discharge_kw, discharge),
        requested_outside_envelope_hours=state.requested_outside_envelope_hours
        + (dt_hours if shortfall > 1e-8 else 0),
        outside_warranty_temperature_hours=state.outside_warranty_temperature_hours
        + (dt_hours if outside_temperature else 0),
    )
    losses = charge * (1 - limits.charge_efficiency) + discharge * (
        1 / limits.discharge_efficiency - 1
    )
    return BatteryStep(
        updated,
        {
            "target_kw": target_kw,
            "temperature_c": temperature_c,
            "health_start": state.state_of_health if supplied_health is None else supplied_health,
            "health_end": health,
            "capacity_kwh": limits.capacity_kwh,
            "charge_limit_kw": limits.charge_kw,
            "discharge_limit_kw": limits.discharge_kw,
            "reserve_kwh": floor,
            "energy_start_kwh": state.energy_kwh,
            "energy_end_kwh": updated.energy_kwh,
            "charge_kw": charge,
            "discharge_kw": discharge,
            "delivered_kw": delivered,
            "net_bus_kw": delivered - limits.auxiliary_kw,
            "auxiliary_kw": limits.auxiliary_kw,
            "conversion_loss_kw": losses,
            "unmet_target_kw": shortfall,
            "inventory_removed_kwh": removed,
            "inventory_balance_error_kwh": updated.energy_kwh
            - state.energy_kwh
            - (charge - discharge - losses) * dt_hours
            + removed,
        },
    )


def assess_battery_warranty(
    state: BatteryState, warranty: BatteryWarranty | None
) -> dict[str, str]:
    """Assess only supplied terms, without turning missing clauses into a pass."""
    warranty = warranty or BatteryWarranty()
    terms = {
        "calendar_age": (state.calendar_hours / 8760, warranty.maximum_calendar_years),
        "discharge_throughput": (state.discharge_bus_kwh, warranty.maximum_discharge_bus_kwh),
        "charge_power": (state.peak_charge_kw, warranty.maximum_charge_kw),
        "discharge_power": (state.peak_discharge_kw, warranty.maximum_discharge_kw),
    }
    result = {
        name: "not_assessed"
        if limit is None
        else "exceeded"
        if value > limit + 1e-9
        else "within_supplied_limit"
        for name, (value, limit) in terms.items()
    }
    result["temperature"] = (
        "not_assessed"
        if warranty.temperature_range_c is None
        else "exceeded"
        if state.outside_warranty_temperature_hours > 0
        else "within_supplied_limit"
    )
    result["overall"] = (
        "exceeded"
        if "exceeded" in result.values()
        else "not_assessed"
        if all(value == "not_assessed" for value in result.values())
        else "within_supplied_terms_only"
    )
    return result


def _validate_replay(profiles: pd.DataFrame, required: set[str], dt_hours: float) -> None:
    finite("dt_hours", dt_hours, strict=True)
    if not isinstance(profiles.index, pd.DatetimeIndex) or profiles.empty:
        raise ValueError("replay needs a nonempty timezone-aware DatetimeIndex")
    validate_timeline(profiles.index)
    if not required <= set(profiles.columns):
        raise ValueError(f"replay requires columns {sorted(required)}")
    if not np.isfinite(profiles[list(required)].to_numpy(dtype=float)).all():
        raise ValueError("replay inputs must be finite")
    if len(profiles) > 1 and not np.allclose(
        (profiles.index[1:] - profiles.index[:-1]).total_seconds(),
        dt_hours * 3600,
        rtol=0,
        atol=1e-8,
    ):
        raise ValueError("replay interval must match dt_hours")


def _result(
    rows: list[dict[str, float]],
    profiles: pd.DataFrame,
    state: BatteryState,
    envelope: BatteryEnvelope,
    warranty: BatteryWarranty | None,
    dt_hours: float,
    events: list[dict[str, Any]],
    ageing: LinearBatteryAgeing | None,
) -> BatteryEnvelopeResult:
    frame = pd.DataFrame(rows, index=profiles.index)
    summary: dict[str, float | str] = {
        "unmet_target_kwh": float(frame.unmet_target_kw.sum() * dt_hours),
        "discharged_kwh": float(frame.discharge_kw.sum() * dt_hours),
        "charged_kwh": float(frame.charge_kw.sum() * dt_hours),
        "auxiliary_kwh": float(frame.auxiliary_kw.sum() * dt_hours),
        "conversion_loss_kwh": float(frame.conversion_loss_kw.sum() * dt_hours),
        "inventory_removed_kwh": float(frame.inventory_removed_kwh.sum()),
        "replacement_capital_cost": sum(float(event["capital_cost"]) for event in events),
        "commissioning_bus_kwh": sum(float(event["commissioning_bus_kwh"]) for event in events),
        "retired_inventory_kwh": sum(float(event["retired_inventory_kwh"]) for event in events),
        "final_energy_kwh": state.energy_kwh,
        "warranty_status": assess_battery_warranty(state, warranty)["overall"],
    }
    return BatteryEnvelopeResult(
        frame,
        state,
        summary,
        assess_battery_warranty(state, warranty),
        pd.DataFrame(events),
        {
            "capability": asdict(envelope),
            "ageing": asdict(ageing) if ageing else None,
            "warranty": asdict(warranty) if warranty else None,
            "temperature": "supplied trajectory; no electrothermal model inferred",
            "inventory_semantics": (
                "retain kWh on capacity growth; report inaccessible kWh on shrinkage"
            ),
        },
    )


def replay_battery_targets(
    profiles: pd.DataFrame,
    envelope: BatteryEnvelope,
    initial_state: BatteryState,
    *,
    dt_hours: float,
    ageing: LinearBatteryAgeing | None = None,
    warranty: BatteryWarranty | None = None,
    replacements: tuple[BatteryReplacement, ...] = (),
) -> BatteryEnvelopeResult:
    """Replay targets at supported seconds-to-hours resolution, offline.

    Required columns: target_kw, temperature_c. Optional state_of_health is an
    externally supplied start-of-interval trajectory. Replacement consumes its
    entire interval and receives only the explicitly supplied external charge;
    that charge/auxiliary energy must be procured by the enclosing site model.
    Retired inventory is recorded separately, never transferred for free.
    """
    _validate_replay(profiles, {"target_kw", "temperature_c"}, dt_hours)
    if "state_of_health" in profiles and (ageing is not None or replacements):
        raise ValueError("supplied health cannot be combined with ageing or replacement resets")
    if len({event.event_id for event in replacements}) != len(replacements) or len(
        {event.step for event in replacements}
    ) != len(replacements):
        raise ValueError("replacement IDs and steps must be unique; cost cannot be charged twice")
    if any(
        event.asset_id != initial_state.asset_id or event.step >= len(profiles)
        for event in replacements
    ):
        raise ValueError("replacement must name this asset and an in-horizon step")
    by_step = {event.step: event for event in replacements}
    state = initial_state
    rows, events = [], []
    for step, (_, row) in enumerate(profiles.iterrows()):
        temperature = float(row.temperature_c)
        target = float(row.target_kw)
        retired = 0.0
        event = by_step.get(step)
        if event is not None:
            retired = state.energy_kwh
            retired_warranty = assess_battery_warranty(state, warranty)
            state = BatteryState(state.asset_id, 0, event.initial_health)
            limits = envelope.lookup(temperature, event.initial_health, dt_hours=dt_hours)
            if event.commissioning_bus_kwh + 1e-9 < limits.auxiliary_kw * dt_hours:
                raise ValueError("commissioning charge must also supply commissioning auxiliaries")
            target = -(event.commissioning_bus_kwh / dt_hours - limits.auxiliary_kw)
        result = battery_envelope_step(
            state,
            envelope,
            target_kw=target,
            temperature_c=temperature,
            dt_hours=dt_hours,
            supplied_health=float(row.state_of_health) if "state_of_health" in row else None,
            ageing=ageing,
            warranty=warranty,
        )
        state = result.state
        values = result.values
        if event is not None:
            if values["unmet_target_kw"] > 1e-8:
                raise ValueError("commissioning energy exceeds the replacement's interval envelope")
            events.append(
                {
                    **asdict(event),
                    "retired_inventory_kwh": retired,
                    "retired_warranty": retired_warranty["overall"],
                    "commissioned_energy_kwh": state.energy_kwh,
                }
            )
            values = {
                **values,
                "target_kw": float(row.target_kw),
                "unmet_target_kw": abs(float(row.target_kw)),
                "commissioning_target_kw": target,
                "service_delivered_kw": 0.0,
            }
        else:
            values = {
                **values,
                "commissioning_target_kw": 0.0,
                "service_delivered_kw": values["delivered_kw"],
            }
        rows.append(values)
    return _result(rows, profiles, state, envelope, warranty, dt_hours, events, ageing)


def replay_envelope_dispatch(
    profiles: pd.DataFrame,
    envelope: BatteryEnvelope,
    initial_state: BatteryState,
    *,
    dt_hours: float = 1,
    ageing: LinearBatteryAgeing | None = None,
    warranty: BatteryWarranty | None = None,
) -> BatteryEnvelopeResult:
    """Generation -> battery -> grid dispatch using the same physical step.

    Required columns: demand_kw, generation_kw, grid_limit_kw, temperature_c.
    Set grid_limit_kw=0 for backup adequacy at actual initial inventory. Ideal
    islanding is assumed; voltage, frequency and transfer are not established.
    All auxiliary demand is charged to the facility bus, including outage cases.
    """
    _validate_replay(
        profiles, {"demand_kw", "generation_kw", "grid_limit_kw", "temperature_c"}, dt_hours
    )
    if (profiles[["demand_kw", "generation_kw", "grid_limit_kw"]] < 0).any().any():
        raise ValueError("demand, generation and grid capacity must be nonnegative")
    if "state_of_health" in profiles and ageing is not None:
        raise ValueError("use supplied health OR an ageing model")
    state = initial_state
    rows = []
    for _, row in profiles.iterrows():
        health = float(row.state_of_health) if "state_of_health" in row else None
        limits = envelope.lookup(
            float(row.temperature_c),
            state.state_of_health if health is None else health,
            dt_hours=dt_hours,
        )
        target = float(row.demand_kw + limits.auxiliary_kw - row.generation_kw)
        step = battery_envelope_step(
            state,
            envelope,
            target_kw=target,
            temperature_c=float(row.temperature_c),
            dt_hours=dt_hours,
            supplied_health=health,
            ageing=ageing,
            warranty=warranty,
        )
        state = step.state
        values = step.values
        residual = target + values["charge_kw"] - values["discharge_kw"]
        imported = min(float(row.grid_limit_kw), max(0.0, residual))
        unserved = max(0.0, residual - imported)
        curtailed = max(0.0, -residual)
        rows.append(
            {
                **values,
                "demand_kw": float(row.demand_kw),
                "generation_kw": float(row.generation_kw),
                "grid_import_kw": imported,
                "unserved_kw": unserved,
                "curtailed_kw": curtailed,
                "bus_balance_error_kw": float(row.generation_kw)
                + values["discharge_kw"]
                + imported
                + unserved
                - float(row.demand_kw)
                - values["auxiliary_kw"]
                - values["charge_kw"]
                - curtailed,
            }
        )
    result = _result(rows, profiles, state, envelope, warranty, dt_hours, [], ageing)
    result.summary["unserved_kwh"] = float(result.timeseries.unserved_kw.sum() * dt_hours)
    result.summary["fully_served_hours"] = float(
        (result.timeseries.unserved_kw <= 1e-8).sum() * dt_hours
    )
    shortfalls = np.flatnonzero(result.timeseries.unserved_kw.to_numpy() > 1e-8)
    result.summary["first_shortfall_after_hours"] = float(
        (int(shortfalls[0]) if len(shortfalls) else len(profiles)) * dt_hours
    )
    result.summary["grid_import_kwh"] = float(result.timeseries.grid_import_kw.sum() * dt_hours)
    return result
