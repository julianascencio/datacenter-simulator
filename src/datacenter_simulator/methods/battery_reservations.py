"""One shared battery ledger for power, inventory and charging-headroom commitments."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from math import sqrt

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.generation import validate_timeline
from datacenter_simulator.methods.energy import Battery, dispatch
from datacenter_simulator.models.devices import finite
from datacenter_simulator.models.flexible_connection import BatteryCommitment
from datacenter_simulator.models.performance import Provenance


@dataclass
class ReservationLedger:
    asset_id: str
    battery: Battery
    commitments: tuple[BatteryCommitment, ...]
    accepted_ids: tuple[str, ...]
    bounds: pd.DataFrame
    services: pd.DataFrame
    auxiliary_kw: float
    converter_capacity_kva: pd.Series | None
    converter_active_limit_kw: pd.Series | None
    converter_provenance: Provenance | None
    dt_hours: float


def compile_battery_reservations(
    index: pd.DatetimeIndex,
    battery: Battery,
    commitments: Sequence[BatteryCommitment],
    *,
    asset_id: str,
    dt_hours: float = 1,
    auxiliary_kw: float = 0,
    converter_capacity_kva: pd.Series | None = None,
    converter_active_limit_kw: pd.Series | None = None,
    converter_provenance: Provenance | None = None,
) -> ReservationLedger:
    """Admit whole commitments by priority, retaining rejected obligations.

    Disjoint exclusive_group values are simultaneous; within one named group
    the maximum obligation in each direction/energy dimension is protected.
    This is a conservative envelope of the declared alternative contingencies.
    Initial inventory is checked by the dispatch/activation caller; admission
    alone does not establish that a schedule can reach every required reserve.
    Auxiliary autonomy is protected once for the longest active discharge duty.
    Actual-voltage/current and P/Q capability can be supplied from converter
    models; no grid-forming capability or eligibility is inferred.
    """
    validate_timeline(index)
    if len(index) == 0 or not asset_id.strip():
        raise ValueError("a nonempty timeline and asset id are required")
    finite("auxiliary_kw", auxiliary_kw)
    finite("dt_hours", dt_hours, strict=True)
    if len(index) > 1 and not np.allclose(
        (index[1:] - index[:-1]).total_seconds(), dt_hours * 3600
    ):
        raise ValueError("reservation timeline must match dt_hours")
    if len({item.id for item in commitments}) != len(commitments):
        raise ValueError("commitment IDs must be unique")
    if any(item.asset_id != asset_id or item.end_slot > len(index) for item in commitments):
        raise ValueError("commitments must belong to this asset and fit the timeline")
    if any(
        item.activation_hours > (item.end_slot - item.start_slot) * dt_hours for item in commitments
    ):
        raise ValueError("activation duration must fit its reservation window")
    for supplied in (converter_capacity_kva, converter_active_limit_kw):
        if supplied is not None:
            if (
                not supplied.index.equals(index)
                or not np.isfinite(supplied).all()
                or (supplied < 0).any()
            ):
                raise ValueError(
                    "converter capability needs finite nonnegative values on the exact timeline"
                )
            if converter_provenance is None:
                raise ValueError("converter capacity requires qualified provenance")

    def bounds_for(selected: Sequence[BatteryCommitment]) -> tuple[pd.DataFrame, str]:
        records = []
        for slot in range(len(index)):
            active = [item for item in selected if item.start_slot <= slot < item.end_slot]
            grouped: dict[str, list[BatteryCommitment]] = {}
            for item in active:
                key = "group:" + item.exclusive_group if item.exclusive_group else "item:" + item.id
                grouped.setdefault(key, []).append(item)
            totals = {
                field: sum(
                    max(getattr(item, field) for item in group) for group in grouped.values()
                )
                for field in (
                    "discharge_kw",
                    "charge_kw",
                    "discharge_bus_kwh",
                    "charge_bus_kwh",
                    "reactive_kvar",
                )
            }
            duration = max(
                (item.activation_hours for item in active if item.discharge_kw > 0), default=0
            )
            aux_power = auxiliary_kw if duration else 0
            reserve_d = totals["discharge_kw"] + aux_power
            reserve_c = totals["charge_kw"]
            floor = (
                battery.minimum_soc * battery.capacity_kwh
                + (totals["discharge_bus_kwh"] + auxiliary_kw * duration)
                / battery.discharge_efficiency
            )
            ceiling = (
                battery.maximum_soc * battery.capacity_kwh
                - totals["charge_bus_kwh"] * battery.charge_efficiency
            )
            active_limit = max(battery.max_charge_kw, battery.max_discharge_kw)
            if converter_active_limit_kw is not None:
                active_limit = min(active_limit, float(converter_active_limit_kw.iloc[slot]))
            if totals["reactive_kvar"]:
                if converter_capacity_kva is None:
                    return (
                        pd.DataFrame(),
                        "reactive commitment has no qualified converter MVA capability",
                    )
                rating = float(converter_capacity_kva.iloc[slot])
                if totals["reactive_kvar"] > rating:
                    return pd.DataFrame(), "shared converter reactive capacity exceeded"
                active_limit = min(
                    active_limit, sqrt(max(0, rating**2 - totals["reactive_kvar"] ** 2))
                )
            elif converter_capacity_kva is not None:
                active_limit = min(active_limit, float(converter_capacity_kva.iloc[slot]))
            discharge_left = min(battery.max_discharge_kw, active_limit) - reserve_d
            charge_left = min(battery.max_charge_kw, active_limit) - reserve_c
            if min(discharge_left, charge_left) < -1e-8:
                return (
                    pd.DataFrame(),
                    "simultaneous reserved power exceeds battery/converter capability",
                )
            if floor > ceiling + 1e-8:
                return (
                    pd.DataFrame(),
                    "reserved discharge energy and charge headroom exceed usable inventory",
                )
            records.append(
                {
                    "charge_limit_kw": max(0.0, charge_left),
                    "discharge_limit_kw": max(0.0, discharge_left),
                    "minimum_energy_kwh": floor,
                    "maximum_energy_kwh": ceiling,
                    "reserved_discharge_kw": reserve_d,
                    "reserved_auxiliary_discharge_kw": aux_power,
                    "reserved_charge_kw": reserve_c,
                    "reserved_reactive_kvar": totals["reactive_kvar"],
                }
            )
        return pd.DataFrame(records, index=index), "accepted"

    accepted: list[BatteryCommitment] = []
    rows = []
    for item in sorted(commitments, key=lambda value: (-value.priority, value.id)):
        _, individual_reason = bounds_for((item,))
        _, combined_reason = bounds_for((*accepted, item))
        available = individual_reason == "accepted"
        admitted = combined_reason == "accepted"
        if admitted:
            accepted.append(item)
        rows.append(
            {
                "id": item.id,
                "service": item.service,
                "asset_id": asset_id,
                "contracted_discharge_kw": item.discharge_kw,
                "contracted_charge_kw": item.charge_kw,
                "contracted_discharge_bus_kwh": item.discharge_bus_kwh,
                "contracted_charge_bus_kwh": item.charge_bus_kwh,
                "technically_available": available,
                "accepted": admitted,
                "accepted_discharge_kw": item.discharge_kw if admitted else 0,
                "accepted_charge_kw": item.charge_kw if admitted else 0,
                "delivered_bus_kwh": float("nan"),
                "unserved_service_kwh": float("nan"),
                "unserved_auxiliary_kwh": float("nan"),
                "delivery_status": "not_activated",
                "reason": combined_reason,
            }
        )
    bounds, _ = bounds_for(accepted)
    services = (
        pd.DataFrame(rows).set_index("id") if rows else pd.DataFrame(index=pd.Index([], name="id"))
    )
    return ReservationLedger(
        asset_id,
        battery,
        tuple(commitments),
        tuple(item.id for item in accepted),
        bounds,
        services,
        auxiliary_kw,
        converter_capacity_kva,
        converter_active_limit_kw,
        converter_provenance,
        dt_hours,
    )


def replay_reserved_activation(
    ledger: ReservationLedger,
    commitment_id: str,
    target_kw: Sequence[float],
    *,
    start_slot: int,
    initial_energy_kwh: float,
    dt_hours: float,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Activate one accepted service from actual pre-event inventory.

    Other simultaneous obligations retain their MW/MWh; mutually exclusive
    alternatives in the activated service's group are released by definition.
    Targets and delivered power are converter-bus values; auxiliaries consume
    additional discharge energy/power. Charging auxiliaries are external demand.
    Shared current auxiliary power is counted once. Remaining commitments retain
    their future auxiliary-energy autonomy, even while current auxiliaries run.
    Auxiliary load has priority over useful service; unmet auxiliary demand is
    exported and makes the activation a shortfall even for a zero service target.
    The returned service table separates accepted capacity from actual delivery.
    """
    finite("dt_hours", dt_hours, strict=True)
    finite("initial_energy_kwh", initial_energy_kwh)
    if not np.isclose(dt_hours, ledger.dt_hours):
        raise ValueError("activation interval must match the ledger timeline")
    assert isinstance(ledger.bounds.index, pd.DatetimeIndex)
    if len(ledger.bounds) > 1 and not np.allclose(
        (ledger.bounds.index[1:] - ledger.bounds.index[:-1]).total_seconds(), dt_hours * 3600
    ):
        raise ValueError("activation interval must match the ledger timeline")
    if commitment_id not in ledger.accepted_ids:
        raise ValueError("only an accepted commitment may be activated")
    item = next(value for value in ledger.commitments if value.id == commitment_id)
    target = np.asarray(target_kw, dtype=float)
    if target.ndim != 1 or len(target) == 0 or not np.isfinite(target).all():
        raise ValueError("activation requires finite nonempty target powers")
    if (
        type(start_slot) is not int
        or start_slot < item.start_slot
        or start_slot + len(target) > item.end_slot
    ):
        raise ValueError("activation must fit the committed window")
    if (
        (target > item.discharge_kw + 1e-8).any()
        or (-target > item.charge_kw + 1e-8).any()
        or max(
            np.maximum(target, 0).sum() * dt_hours - item.discharge_bus_kwh,
            np.maximum(-target, 0).sum() * dt_hours - item.charge_bus_kwh,
            len(target) * dt_hours - item.activation_hours,
        )
        > 1e-8
    ):
        raise ValueError("activation exceeds the accepted power, energy or duration")
    held = tuple(
        value
        for value in ledger.commitments
        if value.id in ledger.accepted_ids
        and value.id != item.id
        and not (item.exclusive_group and value.exclusive_group == item.exclusive_group)
    )
    if item.reactive_kvar:
        held += (
            replace(
                item,
                id="active-reactive:" + item.id,
                discharge_kw=0,
                charge_kw=0,
                discharge_bus_kwh=0,
                charge_bus_kwh=0,
                activation_hours=0,
            ),
        )
    remaining = compile_battery_reservations(
        ledger.bounds.index,
        ledger.battery,
        held,
        asset_id=ledger.asset_id,
        dt_hours=ledger.dt_hours,
        auxiliary_kw=ledger.auxiliary_kw,
        converter_capacity_kva=ledger.converter_capacity_kva,
        converter_active_limit_kw=ledger.converter_active_limit_kw,
        converter_provenance=ledger.converter_provenance,
    )
    energy = initial_energy_kwh
    rows = []
    for offset, requested in enumerate(target):
        slot = start_slot + offset
        bounds = remaining.bounds.iloc[slot]
        floor, ceiling = float(bounds.minimum_energy_kwh), float(bounds.maximum_energy_kwh)
        if not floor - 1e-8 <= energy <= ceiling + 1e-8:
            raise ValueError("actual pre-event SOC cannot protect the remaining commitments")
        end_floor, end_ceiling = floor, ceiling
        if slot + 1 < len(remaining.bounds):
            following = remaining.bounds.iloc[slot + 1]
            end_floor = max(end_floor, float(following.minimum_energy_kwh))
            end_ceiling = min(end_ceiling, float(following.maximum_energy_kwh))
        physical = replace(
            ledger.battery,
            max_charge_kw=min(
                float(bounds.charge_limit_kw),
                max(0, end_ceiling - energy) / (ledger.battery.charge_efficiency * dt_hours),
            ),
            max_discharge_kw=min(
                # The actual auxiliary draw below serves this one physical asset;
                # it must not also occupy a held service's power reservation.
                float(bounds.discharge_limit_kw + bounds.reserved_auxiliary_discharge_kw),
                max(0, energy - end_floor) * ledger.battery.discharge_efficiency / dt_hours,
            ),
            minimum_soc=floor / ledger.battery.capacity_kwh,
            maximum_soc=ceiling / ledger.battery.capacity_kwh,
            initial_soc=energy / ledger.battery.capacity_kwh,
        )
        # No cancellation of useful service against another service's reservation.
        result = dispatch(
            max(0.0, float(requested)) + ledger.auxiliary_kw,
            max(0.0, -float(requested)) + (ledger.auxiliary_kw if requested < 0 else 0),
            dt_hours,
            battery=physical,
            energy_kwh=energy,
            grid_import_limit_kw=0,
        )
        if not end_floor - 1e-8 <= result.battery_energy_kwh <= end_ceiling + 1e-8:
            raise ValueError("activation cannot reach the next commitment's inventory boundary")
        delivered = (
            max(0, result.discharge_kw - ledger.auxiliary_kw)
            if requested >= 0
            else -result.charge_kw
        )
        external_auxiliary = ledger.auxiliary_kw if requested < 0 else 0.0
        served_auxiliary = min(ledger.auxiliary_kw, result.discharge_kw + external_auxiliary)
        unserved_auxiliary = max(0.0, ledger.auxiliary_kw - served_auxiliary)
        rows.append(
            {
                "target_kw": float(requested),
                "delivered_kw": delivered,
                "unserved_service_kw": max(0, abs(float(requested)) - abs(delivered)),
                "energy_start_kwh": energy,
                "energy_end_kwh": result.battery_energy_kwh,
                "auxiliary_kw": ledger.auxiliary_kw,
                "auxiliary_served_kw": served_auxiliary,
                "unserved_auxiliary_kw": unserved_auxiliary,
                "auxiliary_external_supply_kw": external_auxiliary,
                "external_bus_supply_kw": result.generation_kw,
                "charge_kw": result.charge_kw,
                "discharge_kw": result.discharge_kw,
                "curtailed_kw": result.curtailed_kw,
                "battery_loss_kw": result.battery_loss_kw,
                "protected_other_energy_kwh": end_floor,
                "protected_other_ceiling_kwh": end_ceiling,
                "balance_error_kw": result.balance_error_kw,
                "inventory_balance_error_kwh": result.battery_energy_kwh
                - energy
                - dt_hours
                * (
                    result.charge_kw * ledger.battery.charge_efficiency
                    - result.discharge_kw / ledger.battery.discharge_efficiency
                ),
            }
        )
        energy = result.battery_energy_kwh
    index = ledger.bounds.index[start_slot : start_slot + len(target)]
    frame = pd.DataFrame(rows, index=index)
    services = ledger.services.copy()
    services.loc[commitment_id, "delivered_bus_kwh"] = float(
        frame.delivered_kw.abs().sum() * dt_hours
    )
    services.loc[commitment_id, "unserved_service_kwh"] = float(
        frame.unserved_service_kw.sum() * dt_hours
    )
    services.loc[commitment_id, "unserved_auxiliary_kwh"] = float(
        frame.unserved_auxiliary_kw.sum() * dt_hours
    )
    services.loc[commitment_id, "delivery_status"] = (
        "delivered"
        if max(frame.unserved_service_kw.max(), frame.unserved_auxiliary_kw.max()) <= 1e-8
        else "shortfall"
    )
    return frame, services
