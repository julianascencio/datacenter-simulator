"""Independent battery balances, supplied derates and asset-event accounting."""

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.analysis.battery_envelope import export_battery_envelope_study
from datacenter_simulator.methods.battery_envelope import (
    assess_battery_warranty,
    battery_envelope_step,
    replay_battery_targets,
    replay_envelope_dispatch,
)
from datacenter_simulator.methods.energy import Battery, dispatch
from datacenter_simulator.models.battery_envelope import (
    BatteryEnvelope,
    BatteryLimits,
    BatteryReplacement,
    BatteryState,
    BatteryWarranty,
    LinearBatteryAgeing,
)
from datacenter_simulator.models.performance import Provenance

EVIDENCE = Provenance("Independent synthetic fixture", "100 kWh test battery")


def envelope(*, eta_c=1.0, eta_d=1.0, auxiliary=0.0, minimum_soc=0.0) -> BatteryEnvelope:
    return BatteryEnvelope(
        (25, 45),
        (0.5, 1.0),
        tuple(
            tuple(BatteryLimits(100 * h, power, power, eta_c, eta_d, auxiliary) for h in (0.5, 1.0))
            for power in (20, 10)
        ),
        EVIDENCE,
        "Synthetic test only; no manufacturer applicability",
        0.01,
        minimum_soc=minimum_soc,
        maximum_soc=1,
    )


def trace(values, **columns) -> pd.DataFrame:
    return pd.DataFrame(
        {"target_kw": values, "temperature_c": 25, **columns},
        index=pd.date_range("2026-01-01", periods=len(values), freq="h", tz="UTC"),
    )


def test_constant_map_reproduces_existing_dispatch_and_losses() -> None:
    battery = Battery(100, 20, 20, 0.8, 0.5, 0, 1, 0.5)
    profile = trace([0, 0]).assign(demand_kw=[0, 20], generation_kw=[20, 0], grid_limit_kw=100)
    replay = replay_envelope_dispatch(
        profile, envelope(eta_c=0.8, eta_d=0.5), BatteryState("a", 50)
    )
    energy = 50
    for row, demand, generation in zip(
        replay.timeseries.itertuples(), (0, 20), (20, 0), strict=True
    ):
        original = dispatch(
            demand, generation, 1, battery=battery, energy_kwh=energy, grid_import_limit_kw=100
        )
        energy = original.battery_energy_kwh
        assert row.energy_end_kwh == pytest.approx(energy)
        assert row.charge_kw == pytest.approx(original.charge_kw)
        assert row.discharge_kw == pytest.approx(original.discharge_kw)
        assert row.grid_import_kw == pytest.approx(original.grid_import_kw)
        assert row.conversion_loss_kw == pytest.approx(original.battery_loss_kw)
    np.testing.assert_allclose(replay.timeseries.inventory_balance_error_kwh, 0, atol=1e-10)
    np.testing.assert_allclose(replay.timeseries.bus_balance_error_kw, 0, atol=1e-10)


def test_hot_derating_and_fast_replay_use_the_same_physical_limit() -> None:
    state = BatteryState("a", 80)
    normal = battery_envelope_step(state, envelope(), target_kw=15, temperature_c=25, dt_hours=1)
    hot = battery_envelope_step(state, envelope(), target_kw=15, temperature_c=45, dt_hours=1)
    assert normal.values["unmet_target_kw"] == 0
    assert hot.values["unmet_target_kw"] == 5
    fast = battery_envelope_step(
        state, envelope(), target_kw=15, temperature_c=45, dt_hours=0.1 / 3600
    )
    assert fast.values["unmet_target_kw"] == 5
    assert state.energy_kwh - fast.state.energy_kwh == pytest.approx(10 * 0.1 / 3600)
    # Equal requested MWh do not imply equal power feasibility.
    slow = battery_envelope_step(state, envelope(), target_kw=10, temperature_c=45, dt_hours=1)
    high = battery_envelope_step(state, envelope(), target_kw=20, temperature_c=45, dt_hours=0.5)
    assert slow.values["unmet_target_kw"] == 0
    assert high.values["unmet_target_kw"] == 10


def test_capacity_fade_reconciles_inventory_without_refill_or_double_derate() -> None:
    result = replay_battery_targets(
        trace([0, 0], state_of_health=[0.5, 1]), envelope(), BatteryState("a", 90), dt_hours=1
    )
    assert result.timeseries.capacity_kwh.tolist() == [50, 100]
    assert result.timeseries.energy_end_kwh.tolist() == [50, 50]
    assert result.summary["inventory_removed_kwh"] == 40
    np.testing.assert_allclose(result.timeseries.inventory_balance_error_kwh, 0)
    outage = trace([0] * 6).assign(demand_kw=20, generation_kw=0, grid_limit_kw=0)
    fresh = replay_envelope_dispatch(outage, envelope(), BatteryState("a", 100))
    aged = replay_envelope_dispatch(
        outage.assign(state_of_health=0.5), envelope(), BatteryState("a", 100)
    )
    assert fresh.summary["unserved_kwh"] == 20
    assert aged.summary["unserved_kwh"] == 70
    assert fresh.summary["fully_served_hours"] == 5
    assert aged.summary["fully_served_hours"] == 2


def test_auxiliary_demand_is_supplied_and_counted_in_outage_balance() -> None:
    profile = trace([0]).assign(demand_kw=10, generation_kw=0, grid_limit_kw=0)
    result = replay_envelope_dispatch(profile, envelope(auxiliary=2), BatteryState("a", 11))
    assert result.timeseries.discharge_kw.iloc[0] == 11
    assert result.summary["unserved_kwh"] == 1
    assert result.summary["auxiliary_kwh"] == 2
    assert result.timeseries.bus_balance_error_kw.iloc[0] == 0


def test_idle_calendar_age_and_supplied_warranty_terms_are_separate() -> None:
    ageing = LinearBatteryAgeing(0.01, 0.1, 100, EVIDENCE)
    result = battery_envelope_step(
        BatteryState("a", 30),
        envelope(),
        target_kw=0,
        temperature_c=25,
        dt_hours=8760,
        ageing=ageing,
    )
    assert result.state.state_of_health == pytest.approx(0.99)
    assert result.state.calendar_hours == 8760
    assert result.state.charge_bus_kwh == result.state.discharge_bus_kwh == 0
    assert assess_battery_warranty(result.state, None)["overall"] == "not_assessed"
    terms = BatteryWarranty(source="Synthetic clauses", maximum_calendar_years=0.5)
    assessed = assess_battery_warranty(result.state, terms)
    assert assessed["calendar_age"] == assessed["overall"] == "exceeded"
    assert assessed["discharge_throughput"] == "not_assessed"
    with pytest.raises(ValueError, match="OR"):
        battery_envelope_step(
            BatteryState("a", 30),
            envelope(),
            target_kw=0,
            temperature_c=25,
            dt_hours=1,
            supplied_health=0.9,
            ageing=ageing,
        )


def test_replacement_does_not_refill_free_and_charges_one_declared_asset_once() -> None:
    initial = BatteryState("a", 70, calendar_hours=1000, discharge_bus_kwh=200)
    other = BatteryState("b", 99, calendar_hours=500)
    event = BatteryReplacement("replace-a", "a", 1, 123, commissioning_bus_kwh=20)
    result = replay_battery_targets(
        trace([0, 5, 5]), envelope(eta_c=0.8), initial, dt_hours=1, replacements=(event,)
    )
    assert result.final_state.calendar_hours == 2
    assert result.final_state.charge_bus_kwh == 20
    assert result.final_state.discharge_bus_kwh == 5
    assert result.final_state.energy_kwh == pytest.approx(11)
    assert result.summary["retired_inventory_kwh"] == 70
    assert result.summary["replacement_capital_cost"] == 123
    assert result.summary["commissioning_bus_kwh"] == 20
    assert result.timeseries.service_delivered_kw.iloc[1] == 0
    assert result.timeseries.unmet_target_kw.iloc[1] == 5
    assert other == BatteryState("b", 99, calendar_hours=500)
    empty = replay_battery_targets(
        trace([5, 5]),
        envelope(),
        initial,
        dt_hours=1,
        replacements=(replace(event, step=0, commissioning_bus_kwh=0),),
    )
    assert empty.final_state.energy_kwh == 0
    assert empty.summary["unmet_target_kwh"] == 10
    with pytest.raises(ValueError, match="unique"):
        replay_battery_targets(
            trace([0, 0]), envelope(), initial, dt_hours=1, replacements=(event, event)
        )
    with pytest.raises(ValueError, match="name this asset"):
        replay_battery_targets(
            trace([0, 0]),
            envelope(),
            initial,
            dt_hours=1,
            replacements=(replace(event, asset_id="b"),),
        )


@pytest.mark.parametrize(
    "temperature,health,seconds", [(50, 1, 1), (25, 0.4, 1), (25, 1, 0.001), (float("nan"), 1, 1)]
)
def test_unsupported_map_domain_and_duty_are_rejected(temperature, health, seconds) -> None:
    with pytest.raises(ValueError, match="outside"):
        envelope().lookup(temperature, health, dt_hours=seconds / 3600)


def test_temperature_and_peak_warranty_limits_report_actual_exposure() -> None:
    terms = BatteryWarranty(
        source="Synthetic clauses", maximum_discharge_kw=8, temperature_range_c=(20, 40)
    )
    result = replay_battery_targets(
        trace([10], temperature_c=45), envelope(), BatteryState("a", 80), dt_hours=1, warranty=terms
    )
    assert result.warranty["discharge_power"] == result.warranty["temperature"] == "exceeded"
    assert result.final_state.outside_warranty_temperature_hours == 1
    assert result.final_state.requested_outside_envelope_hours == 0


def test_retention_and_health_evolution_reject_unqualified_derating() -> None:
    with pytest.raises(ValueError, match="exactly once"):
        replace(envelope(), ratings_basis="multiply_by_health_again")
    with pytest.raises(ValueError, match="source"):
        BatteryWarranty(maximum_discharge_kw=1)
    result = battery_envelope_step(
        BatteryState("a", 100),
        envelope(),
        target_kw=0,
        temperature_c=25,
        dt_hours=8760,
        ageing=LinearBatteryAgeing(0.1, 0, 100, EVIDENCE),
    )
    assert result.state.energy_kwh == pytest.approx(90)
    assert result.values["inventory_removed_kwh"] == pytest.approx(10)
    assert result.values["inventory_balance_error_kwh"] == pytest.approx(0)


def test_offline_comparison_exports_limits_and_replays_identically(tmp_path) -> None:
    result = export_battery_envelope_study(tmp_path / "first")
    assert result.loc["hot", "first_shortfall_after_hours"] == 0
    assert result.loc["aged", "unserved_kwh"] > result.loc["nominal", "unserved_kwh"]
    assert result.loc["aged", "inventory_removed_kwh"] == 36
    assert result.warranty_status.eq("not_assessed").all()
    replay = export_battery_envelope_study(
        tmp_path / "second", inputs=tmp_path / "first" / "inputs.json"
    )
    pd.testing.assert_frame_equal(result, replay)
    hourly = pd.read_csv(tmp_path / "first" / "dispatch.csv")
    assert {"capacity_kwh", "discharge_limit_kw", "inventory_removed_kwh"} <= set(hourly.columns)
    assert (tmp_path / "first" / "provenance.json").exists()
