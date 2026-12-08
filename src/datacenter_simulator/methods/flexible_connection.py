"""Equivalent-work flexible connections through the existing joint dispatch MILP."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import ceil
from typing import Any, Literal

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.generation import validate_timeline
from datacenter_simulator.methods.battery_reservations import (
    ReservationLedger,
    compile_battery_reservations,
)
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.optimization import DemandOption, optimize_dispatch
from datacenter_simulator.models.devices import finite
from datacenter_simulator.models.flexible_connection import (
    BatteryCommitment,
    FlexibleConnection,
    FlexibleJob,
)
from datacenter_simulator.models.performance import Provenance


@dataclass
class FlexibleConnectionResult:
    timeseries: pd.DataFrame
    jobs: pd.DataFrame
    events: pd.DataFrame
    ledger: ReservationLedger
    summary: dict[str, Any]


def _options(
    jobs: Sequence[FlexibleJob], horizon: int, dt_hours: float, pue: float, flexible: bool
) -> tuple[tuple[DemandOption, ...], dict[str, dict[str, Any]], np.ndarray]:
    if len({job.id for job in jobs}) != len(jobs):
        raise ValueError("job IDs must be unique")
    baseline = np.zeros(horizon)
    available: dict[str, int] = {}
    candidates, metadata = [], {}
    for job in sorted(jobs, key=lambda value: (value.release_slot, value.id)):
        if job.deadline_slot > horizon:
            raise ValueError(f"job deadline exceeds the complete service horizon: {job.id}")
        mode = job.modes[0]
        reference_slots = ceil(job.useful_units / mode.useful_units_per_hour / dt_hours - 1e-12)
        start = max(job.release_slot, available.get(job.resource, 0))
        if start + reference_slots > job.deadline_slot:
            raise ValueError(f"declared earliest-start baseline cannot meet deadline: {job.id}")
        available[job.resource] = start + reference_slots
        for number, mode in enumerate(job.modes if flexible and job.flexible else job.modes[:1]):
            elapsed = job.useful_units / mode.useful_units_per_hour
            slots = ceil(elapsed / dt_hours - 1e-12)
            first = job.release_slot if flexible and job.flexible else start
            last = job.deadline_slot - slots if flexible and job.flexible else start
            if slots < 1:
                raise ValueError("work duration must occupy a nonzero interval")
            weights = np.minimum(1, np.maximum(0, elapsed / dt_hours - np.arange(slots)))
            delta = tuple(float(weight * mode.incremental_it_kw * pue) for weight in weights)
            if number == 0:
                baseline[start : start + reference_slots] += delta
            for candidate_start in range(first, last + 1):
                identifier = f"{job.id}:{number}:{candidate_start}"
                candidates.append(
                    DemandOption(identifier, job.id, job.resource, candidate_start, delta)
                )
                metadata[identifier] = {
                    "job": job.id,
                    "resource": job.resource,
                    "mode": mode.name,
                    "quality_id": mode.quality_id,
                    "required_useful_units": job.useful_units,
                    "completed_useful_units": job.useful_units,
                    "outstanding_useful_units": 0.0,
                    "permanently_unserved_useful_units": 0.0,
                    "start_slot": candidate_start,
                    "end_slot": candidate_start + slots,
                    "release_slot": job.release_slot,
                    "deadline_slot": job.deadline_slot,
                    "baseline_start_slot": start,
                    "deferred_hours": max(0, candidate_start - start) * dt_hours,
                    "rate_units_per_hour": mode.useful_units_per_hour,
                    "processing_hours": elapsed,
                    "incremental_it_kwh": mode.incremental_it_kw * elapsed,
                    "reduced_processing_rate": mode.useful_units_per_hour
                    < job.modes[0].useful_units_per_hour,
                    "source": mode.provenance.source,
                    "evidence_kind": mode.provenance.kind,
                }
    return tuple(candidates), metadata, baseline


def connection_import_envelope(
    contract: FlexibleConnection,
    baseline_grid_kw: pd.Series,
    *,
    dt_hours: float,
    decision_slot: int = 0,
) -> tuple[pd.DataFrame, list[str]]:
    """Apply notices, union event budgets and most-restrictive overlapping terms.

    Overlapping reductions are a single physical connection obligation: take
    their maximum, not the sum, and settle delivered energy only once. Events
    announced after this decision are ineligible for this offline planning run.
    Replanning when they arrive belongs to a later decision, not clairvoyance.
    """
    finite("dt_hours", dt_hours, strict=True)
    if type(decision_slot) is not int or decision_slot != 0:
        raise ValueError(
            "this full-horizon planner decides at slot 0; rebase inputs for a later decision"
        )
    if not isinstance(baseline_grid_kw.index, pd.DatetimeIndex):
        raise ValueError("declared baseline requires a DatetimeIndex")
    validate_timeline(baseline_grid_kw.index)
    if (
        baseline_grid_kw.empty
        or not np.isfinite(baseline_grid_kw).all()
        or (baseline_grid_kw < 0).any()
    ):
        raise ValueError("declared baseline import must be finite, nonnegative and nonempty")
    count = len(baseline_grid_kw)
    limits = np.full(count, contract.firm_import_kw)
    requested = np.zeros(count)
    event_counts = np.zeros(count, dtype=int)
    recovery = np.zeros(count, dtype=bool)
    reasons = []
    if len(contract.events) > contract.maximum_events:
        reasons.append("contract event-count limit exceeded")
    for event in contract.events:
        if event.end_slot > count or (event.recovery_end_slot or event.end_slot) > count:
            raise ValueError("the replay must include every event and its complete recovery window")
        deadline = (
            event.start_slot
            if event.response_deadline_slot is None
            else event.response_deadline_slot
        )
        if event.announced_slot > decision_slot:
            reasons.append(f"{event.id}: not announced at this decision; replan when known")
        if (event.start_slot - event.announced_slot) * dt_hours < contract.minimum_notice_hours:
            reasons.append(f"{event.id}: insufficient notice")
        if (deadline - event.announced_slot) * dt_hours < contract.response_hours:
            reasons.append(f"{event.id}: response deadline cannot be met")
        if (event.end_slot - event.start_slot) * dt_hours > contract.maximum_event_hours:
            reasons.append(f"{event.id}: event duration exceeds contract")
        window = slice(event.start_slot, event.end_slot)
        event_counts[window] += 1
        requested[window] = np.maximum(requested[window], event.requested_reduction_kw)
        limits[window] = np.minimum(limits[window], event.import_limit_kw)
        if event.recovery_end_slot is not None:
            window = slice(event.end_slot, event.recovery_end_slot)
            recovery[window] = True
            assert event.recovery_import_limit_kw is not None
            limits[window] = np.minimum(limits[window], float(event.recovery_import_limit_kw))
    active = event_counts > 0
    if (event_counts > 1).any() and not contract.allow_overlapping_events:
        reasons.append("overlapping events are not permitted")
    if active.sum() * dt_hours > contract.maximum_total_event_hours:
        reasons.append("cumulative active-event hours exceed contract")
    if (requested > baseline_grid_kw.to_numpy() + 1e-8).any():
        reasons.append("contracted reduction exceeds the declared no-export baseline")
    limits[active] = np.minimum(
        limits[active], np.maximum(0, baseline_grid_kw.to_numpy()[active] - requested[active])
    )
    return pd.DataFrame(
        {
            "grid_limit_kw": limits,
            "contracted_reduction_kw": requested,
            "event_active": active,
            "recovery_active": recovery,
        },
        index=baseline_grid_kw.index,
    ), reasons


def evaluate_flexible_connection(
    profiles: pd.DataFrame,
    jobs: Sequence[FlexibleJob],
    contract: FlexibleConnection,
    battery: Battery,
    *,
    variant: Literal["firm", "workload", "bess", "combined"] = "combined",
    commitments: Sequence[BatteryCommitment] = (),
    asset_id: str = "site-bess",
    pue: float = 1.2,
    dt_hours: float = 1,
    battery_auxiliary_kw: float = 0,
    throughput_cost_per_kwh: float = 0.01,
    decision_slot: int = 0,
    converter_capacity_kva: pd.Series | None = None,
    converter_active_limit_kw: pd.Series | None = None,
    converter_provenance: Provenance | None = None,
) -> FlexibleConnectionResult:
    """Compare equal useful work using existing DemandOption/optimize_dispatch.

    Required profiles: base_it_kw, facility_auxiliary_kw, generation_kw and
    import_price. Base IT and incremental job IT are multiplied by PUE once;
    supplied facility auxiliaries and battery auxiliaries are additional.
    'firm' is the earliest-start first-mode, no-BESS baseline. Other variants
    enforce events, reserve commitments, hard served-load and exact terminal
    inventory. Unsolved cases return no savings or programme revenue.
    """
    if variant not in {"firm", "workload", "bess", "combined"}:
        raise ValueError("unknown flexible-connection variant")
    finite("pue", pue, 1)
    finite("battery_auxiliary_kw", battery_auxiliary_kw)
    finite("throughput_cost_per_kwh", throughput_cost_per_kwh)
    finite("dt_hours", dt_hours, strict=True)
    required = {"base_it_kw", "facility_auxiliary_kw", "generation_kw", "import_price"}
    if (
        not isinstance(profiles.index, pd.DatetimeIndex)
        or profiles.empty
        or not required <= set(profiles)
    ):
        raise ValueError("flexibility requires a complete timestamped facility profile")
    validate_timeline(profiles.index)
    if not np.isfinite(profiles[list(required)].to_numpy()).all():
        raise ValueError("facility profile values must be finite")
    if (profiles[["base_it_kw", "facility_auxiliary_kw", "generation_kw"]] < 0).any().any():
        raise ValueError("load and generation must be nonnegative")
    if len(profiles) > 1 and not np.allclose(
        (profiles.index[1:] - profiles.index[:-1]).total_seconds(), dt_hours * 3600
    ):
        raise ValueError("facility timeline must match dt_hours")
    flexible = variant in {"workload", "combined"}
    use_battery = variant in {"bess", "combined"}
    options, metadata, baseline_increment = _options(jobs, len(profiles), dt_hours, pue, flexible)
    demand = profiles.base_it_kw * pue + profiles.facility_auxiliary_kw
    baseline_grid = (demand + baseline_increment - profiles.generation_kw).clip(lower=0)
    envelope, reasons = connection_import_envelope(
        contract, baseline_grid, dt_hours=dt_hours, decision_slot=decision_slot
    )
    if (baseline_grid > contract.firm_import_kw + 1e-8).any():
        reasons.append("declared firm baseline exceeds its import capacity")
    if variant == "firm":
        envelope.loc[:, "grid_limit_kw"] = contract.firm_import_kw
        envelope.loc[:, "contracted_reduction_kw"] = 0
        reasons = [reason for reason in reasons if "firm baseline" in reason]
    ledger = compile_battery_reservations(
        profiles.index,
        battery,
        commitments if use_battery else (),
        asset_id=asset_id,
        dt_hours=dt_hours,
        auxiliary_kw=battery_auxiliary_kw,
        converter_capacity_kva=converter_capacity_kva,
        converter_active_limit_kw=converter_active_limit_kw,
        converter_provenance=converter_provenance,
    )
    if use_battery and len(ledger.accepted_ids) < len(commitments):
        reasons.append("not every contracted battery obligation can be accepted")
    operation = profiles[["generation_kw", "import_price"]].copy()
    operation["demand_kw"] = demand + (battery_auxiliary_kw if use_battery else 0)
    operation["grid_limit_kw"] = envelope.grid_limit_kw
    physical = battery if use_battery else Battery(1, 0, 0, 1, 1, 0, 1, 0)
    plan = None
    if not reasons:
        try:
            plan = optimize_dispatch(
                operation,
                physical,
                dt_hours=dt_hours,
                require_served=True,
                terminal_soc_exact=True,
                demand_options=options,
                required_groups=tuple(job.id for job in jobs),
                throughput_cost_per_kwh=throughput_cost_per_kwh,
                storage_bounds=ledger.bounds if use_battery else None,
            )
        except ValueError as error:
            reasons.append(str(error))
    required_work = sum(job.useful_units for job in jobs)
    if plan is None:
        uncompleted = pd.DataFrame(
            [
                {
                    "job": job.id,
                    "required_useful_units": job.useful_units,
                    "completed_useful_units": 0.0,
                    "outstanding_useful_units": job.useful_units,
                    "permanently_unserved_useful_units": None,
                    "quality_id": job.modes[0].quality_id,
                }
                for job in jobs
            ]
        )
        unscheduled_events = pd.DataFrame(
            [
                {
                    "event": event.id,
                    "contracted_reduction_kw": event.requested_reduction_kw,
                    "technically_available_reduction_kw": None,
                    "accepted": False,
                    "accepted_reduction_kw": 0.0,
                    "delivered_reduction_kwh": None,
                    "status": "not_scheduled",
                    "reason": "; ".join(reasons),
                }
                for event in contract.events
            ]
        )
        return FlexibleConnectionResult(
            pd.DataFrame(),
            uncompleted,
            unscheduled_events,
            ledger,
            {
                "variant": variant,
                "feasible": False,
                "reason": "; ".join(reasons),
                "required_useful_units": required_work,
                "completed_useful_units": 0,
                "outstanding_useful_units": required_work,
                "electricity_saving": None,
                "permanently_unserved_useful_units": None,
                "activation_payment": 0.0,
                "economic_value": None,
            },
        )
    frame = plan.timeseries.join(envelope.drop(columns="grid_limit_kw"))
    frame["grid_limit_kw"] = envelope.grid_limit_kw
    frame["baseline_grid_kw"] = baseline_grid
    frame["meter_reduction_kw"] = baseline_grid - frame.grid_import_kw
    available_discharge = np.zeros(len(frame))
    if use_battery:
        initial = physical.initial_soc * physical.capacity_kwh
        interval_start = np.r_[initial, frame.battery_energy_kwh.to_numpy()[:-1]]
        floors = ledger.bounds.minimum_energy_kwh.to_numpy().copy()
        floors[:-1] = np.maximum(floors[:-1], floors[1:])
        available_discharge = np.minimum(
            ledger.bounds.discharge_limit_kw.to_numpy(),
            np.maximum(0, interval_start - floors) * physical.discharge_efficiency / dt_hours,
        )
    # Conditional one-interval capability at the selected schedule's actual SOC.
    # It is not a second promise that every maximum can be activated simultaneously.
    minimum_import = np.maximum(0, frame.demand_kw - frame.generation_kw - available_discharge)
    frame["available_interval_reduction_kw"] = np.maximum(0, baseline_grid - minimum_import)
    frame["delivered_reduction_kw"] = np.minimum(
        frame.meter_reduction_kw.clip(lower=0), frame.contracted_reduction_kw
    )
    frame["non_event_extra_import_kw"] = np.maximum(0, frame.grid_import_kw - baseline_grid).where(
        ~frame.event_active, 0
    )
    after_first_event = np.arange(len(frame)) >= min(
        (event.end_slot for event in contract.events), default=len(frame)
    )
    frame["rebound_kw"] = frame.non_event_extra_import_kw.where(after_first_event, 0)
    frame["anticipatory_extra_import_kw"] = frame.non_event_extra_import_kw.where(
        ~after_first_event, 0
    )
    frame["recovery_rebound_kw"] = frame.non_event_extra_import_kw.where(frame.recovery_active, 0)
    selected = pd.DataFrame([metadata[identifier] for identifier in plan.selected_options])
    baseline_cost = float((baseline_grid * profiles.import_price).sum() * dt_hours)
    saving = baseline_cost - plan.summary["energy_cost"]
    delivered = float(frame.delivered_reduction_kw.sum() * dt_hours)
    contracted = float(frame.contracted_reduction_kw.sum() * dt_hours)
    payment = delivered * contract.activation_payment_per_kwh
    penalty = max(0, contracted - delivered) * contract.delivery_shortfall_cost_per_kwh
    event_rows = []
    for event in contract.events:
        window = frame.iloc[event.start_slot : event.end_slot]
        event_rows.append(
            {
                "event": event.id,
                "contracted_reduction_kw": event.requested_reduction_kw,
                "technically_available_reduction_kw": float(
                    window.available_interval_reduction_kw.min()
                ),
                "accepted": variant != "firm",
                "accepted_reduction_kw": event.requested_reduction_kw if variant != "firm" else 0,
                "delivered_reduction_kwh": float(
                    np.minimum(
                        window.meter_reduction_kw.clip(lower=0), event.requested_reduction_kw
                    ).sum()
                    * dt_hours
                ),
                "settlement_note": "overlap views are not additive; payment uses interval union",
                "availability_note": (
                    "conditional interval capability at scheduled SOC; "
                    "not an extra simultaneous commitment"
                ),
            }
        )
    return FlexibleConnectionResult(
        frame,
        selected,
        pd.DataFrame(event_rows),
        ledger,
        {
            "variant": variant,
            "feasible": True,
            "battery_present": use_battery,
            "backup_obligations_assessed": use_battery,
            "reason": "all work, meter and storage constraints met",
            "required_useful_units": required_work,
            "completed_useful_units": float(selected.completed_useful_units.sum())
            if not selected.empty
            else 0.0,
            "outstanding_useful_units": 0.0,
            "electricity_saving": saving,
            "permanently_unserved_useful_units": 0.0,
            "activation_payment": payment,
            "delivery_penalty": penalty,
            "throughput_cost": throughput_cost_per_kwh * plan.summary["throughput_kwh"],
            "economic_value": saving
            + payment
            - penalty
            - throughput_cost_per_kwh * plan.summary["throughput_kwh"],
            "delivered_reduction_kwh": delivered,
            "contracted_reduction_kwh": contracted,
            "rebound_kwh": float(frame.rebound_kw.sum() * dt_hours),
            "peak_rebound_kw": float(frame.rebound_kw.max()),
            "non_event_extra_import_kwh": float(frame.non_event_extra_import_kw.sum() * dt_hours),
            "anticipatory_extra_import_kwh": float(
                frame.anticipatory_extra_import_kw.sum() * dt_hours
            ),
            "recovery_rebound_kwh": float(frame.recovery_rebound_kw.sum() * dt_hours),
            "grid_import_kwh": float(frame.grid_import_kw.sum() * dt_hours),
            "baseline_grid_import_kwh": float(baseline_grid.sum() * dt_hours),
            "conversion_loss_kwh": float(frame.battery_loss_kw.sum() * dt_hours),
            "battery_auxiliary_kwh": battery_auxiliary_kw * len(frame) * dt_hours
            if use_battery
            else 0.0,
            "terminal_energy_kwh": float(frame.battery_energy_kwh.iloc[-1]),
            "initial_energy_kwh": physical.capacity_kwh * physical.initial_soc,
        },
    )
