"""Independent service, shared-capability and end-to-end meter accounting checks."""

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.analysis.flexible_connection import (
    export_flexible_connection_study,
    load_flexible_connection_study,
)
from datacenter_simulator.methods.battery_reservations import (
    compile_battery_reservations,
    replay_reserved_activation,
)
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.flexible_connection import (
    connection_import_envelope,
    evaluate_flexible_connection,
)
from datacenter_simulator.methods.optimization import optimize_dispatch
from datacenter_simulator.models.flexible_connection import (
    BatteryCommitment,
    ConnectionEvent,
    FlexibleConnection,
    FlexibleJob,
    WorkMode,
)
from datacenter_simulator.models.performance import Provenance

EVIDENCE = Provenance("independent synthetic test", "specified common bus", boundary="ac_input")


def timeline(n=8):
    return pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")


def commitment(name, power=5, energy=20, **changes):
    values = {
        "id": name,
        "asset_id": "bess",
        "service": "backup",
        "start_slot": 0,
        "end_slot": 8,
        "discharge_kw": power,
        "charge_kw": 0,
        "discharge_bus_kwh": energy,
        "charge_bus_kwh": 0,
        "activation_hours": 4,
        "provenance": EVIDENCE,
    }
    values.update(changes)
    return BatteryCommitment(**values)


def case(*, flexible=True, slow=False):
    profile = pd.DataFrame(
        {
            "base_it_kw": 10.0,
            "facility_auxiliary_kw": 0.0,
            "generation_kw": 0.0,
            "import_price": 0.1,
        },
        index=timeline(),
    )
    modes = (WorkMode("fast", 1, 20, "same-quality", EVIDENCE),)
    if slow:
        modes += (WorkMode("eco", 0.5, 6, "same-quality", EVIDENCE),)
    job = FlexibleJob("job", "gpu", 2, 1, 8, modes, flexible)
    contract = FlexibleConnection(
        50,
        (ConnectionEvent("event", 1, 3, 20, 16, recovery_end_slot=8, recovery_import_limit_kw=45),),
        EVIDENCE,
        activation_payment_per_kwh=0.1,
    )
    battery = Battery(100, 30, 30, 0.95, 0.95, 0.1, 0.95, 0.8)
    return profile, job, contract, battery


@pytest.mark.parametrize("power,energy,reason", [(6, 6, "power"), (6, 60, "inventory")])
def test_joint_reservations_reject_double_allocation(power, energy, reason):
    battery = Battery(
        100, 10 if reason == "power" else 100, 10 if reason == "power" else 100, 1, 1, 0, 1, 0.5
    )
    first = commitment("first", power, energy, activation_hours=1, priority=10)
    second = replace(first, id="second", priority=0)
    ledger = compile_battery_reservations(timeline(), battery, [second, first], asset_id="bess")
    assert ledger.accepted_ids == ("first",)
    assert ledger.services.technically_available.all()
    assert reason in ledger.services.loc["second", "reason"]
    assert ledger.services.delivered_bus_kwh.isna().all()
    assert (ledger.services.delivery_status == "not_activated").all()


def test_exclusive_contingencies_and_bidirectional_reserves_use_one_asset():
    battery = Battery(100, 20, 20, 0.8, 0.5, 0, 1, 0.5)
    discharge = commitment("outage", 10, 20, activation_hours=2, exclusive_group="one-contingency")
    alternative = replace(discharge, id="alternative")
    charge = commitment("downward", 0, 0, charge_kw=5, charge_bus_kwh=10, activation_hours=2)
    ledger = compile_battery_reservations(
        timeline(), battery, [discharge, alternative, charge], asset_id="bess", auxiliary_kw=1
    )
    assert len(ledger.accepted_ids) == 3
    # 20 kWh service + 2 kWh auxiliaries / 50% discharge efficiency; no double reserve.
    assert (ledger.bounds.minimum_energy_kwh == 44).all()
    assert (ledger.bounds.maximum_energy_kwh == 92).all()
    assert (ledger.bounds.discharge_limit_kw == 9).all()
    assert (ledger.bounds.charge_limit_kw == 15).all()


def test_qualified_current_and_reactive_caps_reduce_shared_active_capacity():
    battery = Battery(1000, 100, 100, 1, 1, 0, 1, 0.5)
    first = commitment("first", 60, 60, activation_hours=1, reactive_kvar=60, priority=1)
    second = commitment("second", 20, 20, activation_hours=1)
    ledger = compile_battery_reservations(
        timeline(),
        battery,
        [first, second],
        asset_id="bess",
        converter_capacity_kva=pd.Series(100.0, index=timeline()),
        converter_active_limit_kw=pd.Series(70.0, index=timeline()),
        converter_provenance=EVIDENCE,
    )
    assert ledger.accepted_ids == ("first",)
    assert (ledger.bounds.discharge_limit_kw == 10).all()  # min(sqrt(100²-60²), 70)-60
    with pytest.raises(ValueError, match="provenance"):
        compile_battery_reservations(
            timeline(),
            battery,
            [],
            asset_id="bess",
            converter_capacity_kva=pd.Series(100, index=timeline()),
        )


def test_activation_begins_from_actual_soc_and_protects_other_inventory():
    battery = Battery(100, 20, 20, 1, 1, 0, 1, 0.5)
    outage = commitment("outage", 10, 20, activation_hours=2)
    other = commitment("other", 5, 10, activation_hours=2)
    ledger = compile_battery_reservations(timeline(), battery, [outage, other], asset_id="bess")
    frame, services = replay_reserved_activation(
        ledger, "outage", [10, 10], start_slot=0, initial_energy_kwh=20, dt_hours=1
    )
    assert frame.delivered_kw.to_list() == [10, 0]
    assert frame.energy_end_kwh.to_list() == [10, 10]
    assert services.loc["outage", "delivery_status"] == "shortfall"
    assert services.loc["outage", "delivered_bus_kwh"] == 10
    assert pd.isna(services.loc["other", "delivered_bus_kwh"])
    assert frame.balance_error_kw.abs().max() < 1e-10
    with pytest.raises(ValueError, match="actual pre-event SOC"):
        replay_reserved_activation(
            ledger, "outage", [10], start_slot=0, initial_energy_kwh=5, dt_hours=1
        )


def test_charging_activation_accounts_for_losses_and_external_auxiliary_supply():
    battery = Battery(100, 20, 20, 0.8, 0.5, 0, 1, 0.5)
    charge = commitment("charge", 0, 0, charge_kw=10, charge_bus_kwh=10, activation_hours=1)
    ledger = compile_battery_reservations(
        timeline(), battery, [charge], asset_id="bess", auxiliary_kw=2
    )
    frame, _ = replay_reserved_activation(
        ledger, "charge", [-10], start_slot=0, initial_energy_kwh=50, dt_hours=1
    )
    assert frame.delivered_kw.iloc[0] == -10
    assert frame.energy_end_kwh.iloc[0] == 58
    assert frame.battery_loss_kw.iloc[0] == pytest.approx(2)
    assert frame.auxiliary_external_supply_kw.iloc[0] == 2
    assert frame.balance_error_kw.abs().max() < 1e-10


def test_activation_cannot_consume_inventory_reserved_at_the_next_boundary():
    battery = Battery(100, 40, 40, 1, 1, 0, 1, 0.5)
    active = commitment("active", 20, 20, activation_hours=1)
    future = commitment("future", 10, 20, start_slot=1, activation_hours=2)
    ledger = compile_battery_reservations(timeline(), battery, [active, future], asset_id="bess")
    frame, _ = replay_reserved_activation(
        ledger, "active", [20], start_slot=0, initial_energy_kwh=30, dt_hours=1
    )
    assert frame.delivered_kw.iloc[0] == 10
    assert frame.energy_end_kwh.iloc[0] == 20
    assert frame.unserved_service_kw.iloc[0] == 10

    charge = commitment("charge", 0, 0, charge_kw=20, charge_bus_kwh=20, activation_hours=1)
    future = commitment(
        "future", 0, 0, charge_kw=10, charge_bus_kwh=40, start_slot=1, activation_hours=4
    )
    ledger = compile_battery_reservations(timeline(), battery, [charge, future], asset_id="bess")
    frame, _ = replay_reserved_activation(
        ledger, "charge", [-20], start_slot=0, initial_energy_kwh=50, dt_hours=1
    )
    assert frame.delivered_kw.iloc[0] == -10
    assert frame.energy_end_kwh.iloc[0] == 60
    assert frame.unserved_service_kw.iloc[0] == 10


def test_concurrent_activation_counts_shared_auxiliary_power_once_but_holds_future_energy():
    battery = Battery(1000, 100, 100, 1, 1, 0, 1, 0.5)
    held = commitment("held", 50, 50, end_slot=4, activation_hours=1)
    active = commitment("active", 40, 40, end_slot=4, activation_hours=1)
    ledger = compile_battery_reservations(
        timeline(), battery, [held, active], asset_id="bess", auxiliary_kw=10
    )
    assert len(ledger.accepted_ids) == 2  # 50 + 40 + one shared 10 = 100 kW.
    frame, services = replay_reserved_activation(
        ledger, "active", [40], start_slot=0, initial_energy_kwh=500, dt_hours=1
    )
    row = frame.iloc[0]
    assert row.delivered_kw == 40
    assert row.discharge_kw == 50
    assert row.auxiliary_served_kw == 10
    assert row.energy_end_kwh == 450
    assert row.protected_other_energy_kwh == 60  # held 50 + its FUTURE 10 kWh auxiliaries.
    assert services.loc["active", "delivery_status"] == "delivered"
    assert pd.isna(services.loc["held", "delivered_bus_kwh"])
    assert (
        row.external_bus_supply_kw + row.discharge_kw == row.delivered_kw + row.auxiliary_served_kw
    )
    assert row.inventory_balance_error_kwh == pytest.approx(0)


@pytest.mark.parametrize(
    "target,efficiency,unserved_auxiliary,loss", [(0, 1, 3, 0), (10, 0.5, 4, 1)]
)
def test_low_soc_auxiliary_shortfall_is_explicit_and_never_reported_delivered(
    target, efficiency, unserved_auxiliary, loss
):
    battery = Battery(100, 20, 20, 1, efficiency, 0, 1, 0.5)
    active = commitment("active", 10, 10, activation_hours=1)
    ledger = compile_battery_reservations(
        timeline(), battery, [active], asset_id="bess", auxiliary_kw=5
    )
    frame, services = replay_reserved_activation(
        ledger, "active", [target], start_slot=0, initial_energy_kwh=2, dt_hours=1
    )
    row = frame.iloc[0]
    assert row.delivered_kw == 0
    assert row.unserved_service_kw == target
    assert row.unserved_auxiliary_kw == unserved_auxiliary
    assert row.auxiliary_served_kw == 5 - unserved_auxiliary
    assert row.battery_loss_kw == loss
    assert row.energy_end_kwh == 0
    assert services.loc["active", "delivery_status"] == "shortfall"
    assert services.loc["active", "unserved_auxiliary_kwh"] == unserved_auxiliary
    assert (
        row.external_bus_supply_kw + row.discharge_kw
        == row.delivered_kw + row.auxiliary_served_kw + row.charge_kw + row.curtailed_kw
    )
    assert (
        row.energy_start_kwh + row.external_bus_supply_kw
        == row.energy_end_kwh
        + row.delivered_kw
        + row.auxiliary_served_kw
        + row.battery_loss_kw
        + row.curtailed_kw
    )
    assert row.inventory_balance_error_kwh == pytest.approx(0)


def test_reserve_inventory_is_available_at_start_not_created_during_activation():
    idx = timeline(3)
    battery = Battery(100, 100, 100, 1, 1, 0, 1, 0)
    profiles = pd.DataFrame(
        {
            "demand_kw": [0, 0, 30],
            "generation_kw": 0.0,
            "import_price": [1, 0, 1],
            "grid_limit_kw": 100,
        },
        index=idx,
    )
    obligation = commitment("future", 10, 30, start_slot=1, end_slot=2, activation_hours=1)
    ledger = compile_battery_reservations(idx, battery, [obligation], asset_id="bess")
    result = optimize_dispatch(
        profiles,
        battery,
        storage_bounds=ledger.bounds,
        require_served=True,
        terminal_soc_exact=True,
    )
    assert result.timeseries.battery_energy_kwh.iloc[0] >= 30 - 1e-8
    assert result.timeseries.battery_energy_kwh.iloc[-1] == pytest.approx(0)
    assert result.summary["energy_cost"] >= 30 - 1e-8
    bad = ledger.bounds.copy()
    bad.loc[idx[0], "minimum_energy_kwh"] = 1
    with pytest.raises(ValueError, match="initial inventory"):
        optimize_dispatch(profiles, battery, storage_bounds=bad)
    bad = ledger.bounds.astype(float)
    bad.loc[idx[1], "charge_limit_kw"] = np.inf
    with pytest.raises(ValueError, match="finite"):
        optimize_dispatch(profiles, battery, storage_bounds=bad)


def test_deferred_work_rebounds_with_no_false_energy_saving():
    profile, job, contract, battery = case()
    result = evaluate_flexible_connection(profile, [job], contract, battery, variant="workload")
    assert result.summary["feasible"]
    assert result.jobs.completed_useful_units.sum() == 2
    assert result.jobs.deferred_hours.iloc[0] >= 2
    assert result.jobs.end_slot.iloc[0] <= job.deadline_slot
    assert result.summary["outstanding_useful_units"] == 0
    assert result.summary["electricity_saving"] == pytest.approx(0)
    assert result.summary["rebound_kwh"] == pytest.approx(48)
    assert result.summary["delivered_reduction_kwh"] == pytest.approx(32)
    assert result.timeseries.grid_import_kw.sum() == pytest.approx(144)
    assert (result.timeseries.grid_import_kw <= result.timeseries.grid_limit_kw + 1e-8).all()


def test_reduced_processing_rate_preserves_quality_and_exact_fractional_work():
    profile, job, contract, battery = case(slow=True)
    result = evaluate_flexible_connection(profile, [job], contract, battery, variant="workload")
    row = result.jobs.iloc[0]
    assert row["mode"] == "eco"
    assert row.reduced_processing_rate
    assert row.quality_id == "same-quality"
    assert row.processing_hours * row.rate_units_per_hour == 2
    assert row.incremental_it_kwh == 24
    assert result.summary["grid_import_kwh"] == pytest.approx(96 + 1.2 * 24)
    short_job = replace(job, useful_units=1.5, modes=job.modes[:1])
    firm = evaluate_flexible_connection(profile, [short_job], contract, battery, variant="firm")
    assert firm.summary["grid_import_kwh"] == pytest.approx(96 + 1.2 * 30)
    with pytest.raises(ValueError, match="same quality"):
        replace(job, modes=(job.modes[0], replace(job.modes[1], quality_id="worse")))


def test_bess_meter_energy_equals_work_plus_auxiliaries_and_conversion_losses():
    profile, job, contract, battery = case(flexible=False)
    backup = commitment("backup")
    result = evaluate_flexible_connection(
        profile,
        [job],
        contract,
        battery,
        variant="bess",
        commitments=[backup],
        asset_id="bess",
        battery_auxiliary_kw=0.2,
    )
    assert result.summary["feasible"]
    assert result.jobs.start_slot.iloc[0] == 1
    frame = result.timeseries
    assert frame.battery_energy_kwh.iloc[-1] == pytest.approx(80)
    # The event requires 2*(36.2-20) = 32.4 converter-bus discharge kWh.
    charge = 32.4 / (0.95 * 0.95)
    assert frame.discharge_kw.sum() == pytest.approx(32.4)
    assert frame.charge_kw.sum() == pytest.approx(charge)
    assert frame.grid_import_kw.sum() == pytest.approx(144 + 1.6 + charge - 32.4)
    assert result.summary["electricity_saving"] < 0
    assert result.summary["non_event_extra_import_kwh"] > 32
    assert result.summary["rebound_kwh"] > 0
    assert result.summary["rebound_kwh"] + result.summary[
        "anticipatory_extra_import_kwh"
    ] == pytest.approx(result.summary["non_event_extra_import_kwh"])
    assert frame.battery_energy_kwh.min() >= (20 + 4 * 0.2) / 0.95 + 10 - 1e-8
    assert frame.balance_error_kw.abs().max() < 1e-8
    assert result.ledger.services.delivered_bus_kwh.isna().all()
    assert result.events.technically_available_reduction_kw.iloc[0] > 16
    assert result.events.accepted_reduction_kw.iloc[0] == 16
    assert result.events.delivered_reduction_kwh.iloc[0] == pytest.approx(32)


def test_inflexible_or_long_constrained_service_cannot_claim_savings_or_completed_work():
    profile, job, contract, battery = case(flexible=False)
    result = evaluate_flexible_connection(profile, [job], contract, battery, variant="workload")
    assert not result.summary["feasible"]
    assert result.summary["completed_useful_units"] == 0
    assert result.summary["outstanding_useful_units"] == 2
    assert result.summary["activation_payment"] == 0
    assert result.summary["economic_value"] is None
    assert result.events.delivered_reduction_kwh.isna().all()
    assert not result.events.accepted.any()
    long = replace(contract, events=(ConnectionEvent("long", 0, 8, 5, 0),))
    result = evaluate_flexible_connection(profile, [job], long, battery, variant="combined")
    assert not result.summary["feasible"]  # exact final SOC prevents mining initial inventory
    assert result.timeseries.empty


def test_recovery_cap_can_prevent_otherwise_feasible_recharge_and_completion():
    profile, job, contract, battery = case(flexible=False)
    profile.loc[profile.index[0], "base_it_kw"] = 50 / 1.2
    tight = replace(contract, events=(replace(contract.events[0], recovery_import_limit_kw=12),))
    result = evaluate_flexible_connection(profile, [job], tight, battery, variant="bess")
    assert not result.summary["feasible"]
    normal = evaluate_flexible_connection(profile, [job], contract, battery, variant="bess")
    assert normal.summary["feasible"]
    assert normal.summary["peak_rebound_kw"] > 0


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"minimum_notice_hours": 2}, "insufficient notice"),
        ({"response_hours": 2}, "response deadline"),
        ({"maximum_event_hours": 1}, "duration"),
        ({"maximum_total_event_hours": 1}, "cumulative"),
        ({"maximum_events": 0}, "event-count"),
    ],
)
def test_contract_budgets_fail_explicitly(changes, match):
    profile, job, contract, battery = case()
    result = evaluate_flexible_connection(profile, [job], replace(contract, **changes), battery)
    assert not result.summary["feasible"]
    assert match in result.summary["reason"]
    assert result.summary["activation_payment"] == 0


def test_overlap_uses_union_obligation_and_payment_and_future_notice_is_not_clairvoyance():
    profile, job, contract, battery = case(slow=True)
    same = replace(contract.events[0], id="overlap")
    overlap = replace(
        contract,
        events=(*contract.events, same),
        allow_overlapping_events=True,
        maximum_total_event_hours=2,
    )
    result = evaluate_flexible_connection(profile, [job], overlap, battery, variant="workload")
    assert result.summary["feasible"]
    assert result.summary["contracted_reduction_kwh"] == 32
    assert result.summary["activation_payment"] == pytest.approx(3.2)
    rejected = evaluate_flexible_connection(
        profile, [job], replace(overlap, allow_overlapping_events=False), battery
    )
    assert "overlapping" in rejected.summary["reason"]
    future = replace(contract, events=(replace(contract.events[0], announced_slot=1),))
    rejected = evaluate_flexible_connection(profile, [job], future, battery)
    assert "not announced" in rejected.summary["reason"]
    with pytest.raises(ValueError, match="slot 0"):
        connection_import_envelope(
            contract, pd.Series(40.0, index=timeline()), dt_hours=1, decision_slot=1
        )


def test_repeated_events_have_distinct_windows_and_resource_jobs_cannot_overlap():
    profile, job, contract, battery = case()
    second = replace(job, id="second", release_slot=3, deadline_slot=8)
    events = (contract.events[0], ConnectionEvent("again", 3, 5, 20, 16))
    contract = replace(contract, events=events, maximum_total_event_hours=4)
    result = evaluate_flexible_connection(
        profile, [job, second], contract, battery, variant="combined"
    )
    assert result.summary["feasible"]
    assert result.summary["completed_useful_units"] == 4
    rows = result.jobs.sort_values("start_slot")
    assert rows.end_slot.iloc[0] <= rows.start_slot.iloc[1]
    assert result.summary["contracted_reduction_kwh"] == 64


def test_invalid_profile_and_reservation_inputs_fail_before_optimization():
    profile, job, contract, battery = case()
    profile.loc[profile.index[0], "base_it_kw"] = np.nan
    with pytest.raises(ValueError, match="finite"):
        evaluate_flexible_connection(profile, [job], contract, battery)
    with pytest.raises(ValueError, match="activation duration"):
        compile_battery_reservations(
            timeline(), battery, [commitment("bad", end_slot=1)], asset_id="bess"
        )
    with pytest.raises(ValueError, match="timeline"):
        compile_battery_reservations(timeline(), battery, [], asset_id="bess", dt_hours=0.5)


def test_offline_export_replays_inputs_provenance_and_actual_soc_recovery(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "replay"
    comparison = export_flexible_connection_study(first)
    replay = export_flexible_connection_study(second, inputs=first / "inputs.json")
    pd.testing.assert_frame_equal(comparison, replay)
    records = json.loads((first / "results.json").read_text())
    evidence = json.loads((first / "provenance.json").read_text())
    assert evidence["connection"]["kind"] == "illustrative"
    assert any("issues/343" in source["url"] for source in evidence["sources"])
    assert any("issues/339" in source["url"] for source in evidence["sources"])
    assert "first-mode" in evidence["baseline"]
    failed = next(row for row in records["comparison"] if row["case"] == "inflexible_without_bess")
    assert failed["economic_value"] is None
    assert failed["activation_payment"] == 0
    sensitivity = pd.read_csv(first / "sensitivities.csv")
    assert len(sensitivity) == 16
    assert sensitivity.feasible.any() and (~sensitivity.feasible).any()
    plan = pd.read_csv(first / "combined_dispatch.csv")
    activation = pd.read_csv(first / "backup_activation.csv")
    recovery = pd.read_csv(first / "backup_recovery.csv")
    study = load_flexible_connection_study(first / "inputs.json")
    start = study.document["backup_stress"]["start_slot"]
    assert activation.energy_start_kwh.iloc[0] == pytest.approx(
        plan.battery_energy_kwh.iloc[start - 1]
    )
    assert activation.delivered_kw.sum() == pytest.approx(10)
    stored_loss = 2 * (5 + 0.2) / 0.95
    assert activation.energy_end_kwh.iloc[-1] == pytest.approx(80 - stored_loss)
    assert recovery.charge_kw.sum() == pytest.approx(stored_loss / 0.95)
    assert (recovery.grid_import_kw <= recovery.grid_limit_kw + 1e-8).all()
    assert recovery.battery_energy_kwh.iloc[-1] == pytest.approx(80)
    assert records["backup_stress"]["reserve_restored"]
    assert (
        "critical-service" in records["backup_stress"]["scope"]
        or "critical service" in records["backup_stress"]["scope"]
    )
