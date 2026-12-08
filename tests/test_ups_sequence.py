"""Hand-calculated energy, kVA, sequence and interruption boundary checks."""

from dataclasses import replace

import pytest

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.protected_paths import (
    DistributionComponent as C,
)
from datacenter_simulator.methods.protected_paths import (
    DistributionLink as L,
)
from datacenter_simulator.methods.protected_paths import DistributionNetwork, DistributionState
from datacenter_simulator.methods.ups_sequence import (
    UPSConfig,
    UPSInput,
    UPSLoad,
    simulate_ups_sequence,
)


def battery(energy=1):
    return Battery(energy, 100, 100, 1, 1, 0, 1, 1)


def config(**kw):
    return UPSConfig(100, 100, inverter_efficiency=1, rectifier_efficiency=1, **kw)


def test_bridge_energy_accounts_for_inverter_and_battery_losses_and_auxiliaries():
    cfg = UPSConfig(100, 100, inverter_efficiency=0.9, rectifier_efficiency=1, dc_auxiliary_kw=2)
    bat = replace(battery(), discharge_efficiency=0.8)
    loads = [UPSLoad("it", 18), UPSLoad("pump", 9, auxiliary=True)]
    result = simulate_ups_sequence(
        cfg, bat, loads, [UPSInput(0, 0), UPSInput(10, 100, 0)], duration_s=20, step_s=50
    )
    # (27/0.9 + 2) / 0.8 * 10 / 3600 = 0.111111... kWh from inventory.
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 40 * 10 / 3600)
    assert result.summary["protected_unserved_kwh"] == 0
    assert result.timeline.iloc[0].battery_discharge_kw == 32
    assert result.timeline.iloc[0].conversion_loss_kw == pytest.approx(3)
    assert result.timeline.iloc[0].battery_loss_kw == 8


def test_finite_depletion_splits_event_at_hand_calculated_time():
    result = simulate_ups_sequence(
        config(), battery(0.1), [UPSLoad("it", 36)], [UPSInput(0, 0)], duration_s=20, step_s=100
    )
    assert result.timeline.time_s.tolist() == pytest.approx([0, 10])
    assert result.summary["protected_unserved_kwh"] == pytest.approx(0.1)
    assert result.summary["battery_final_kwh"] == 0
    assert result.events.reason.tolist() == ["battery_bridge", "battery_depleted"]


def test_delayed_generator_and_staged_pickup_use_actual_battery_inventory():
    result = simulate_ups_sequence(
        config(),
        battery(),
        [UPSLoad("it", 60)],
        [UPSInput(0, 0), UPSInput(5, 0, 20), UPSInput(10, 0, 60)],
        duration_s=15,
        step_s=100,
    )
    # 60 kW for 5 seconds, then 40 kW for 5 seconds; then fully on generator.
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 500 / 3600)
    assert result.timeline.generator_kw.tolist() == pytest.approx([0, 20, 60])
    failed = simulate_ups_sequence(
        config(), battery(), [UPSLoad("it", 60)], [UPSInput(0, 0)], duration_s=15, step_s=100
    )
    assert failed.summary["battery_final_kwh"] == pytest.approx(0.75)


def test_return_qualification_transfer_and_recharge_share_source_capacity():
    cfg = config(recharge_limit_kw=100, utility_qualification_s=3, retransfer_delay_s=2)
    result = simulate_ups_sequence(
        cfg,
        battery(),
        [UPSLoad("it", 36)],
        [UPSInput(0, 0, 36), UPSInput(5, 50, 36)],
        duration_s=15,
        step_s=100,
        initial_energy_kwh=0.5,
    )
    # Utility return at 5, qualification at 8, transfer completes at 10.
    assert result.timeline.time_s.tolist() == pytest.approx([0, 5, 8, 10])
    assert result.timeline.source.tolist() == ["generator", "generator", "none", "utility"]
    assert result.timeline.iloc[-1].battery_charge_kw == 14
    assert result.timeline.iloc[-1].source_input_kw == 50
    assert result.summary["battery_final_kwh"] == pytest.approx(0.5 - 36 * 2 / 3600 + 14 * 5 / 3600)


def test_repeated_outages_do_not_reset_inventory_and_refinement_preserves_energy():
    inputs = [UPSInput(0, 0), UPSInput(10, 46), UPSInput(15, 0)]
    cfg = config(recharge_limit_kw=10)
    outputs = [
        simulate_ups_sequence(
            cfg, battery(), [UPSLoad("it", 36)], inputs, duration_s=25, step_s=step
        )
        for step in (100, 0.7)
    ]
    for result in outputs:
        assert result.summary["battery_final_kwh"] == pytest.approx(1 - 720 / 3600 + 50 / 3600)
        assert result.summary["protected_unserved_kwh"] == 0
    assert outputs[0].events.time_s.tolist() == pytest.approx(outputs[1].events.time_s.tolist())


def test_transfer_gap_hold_up_is_a_service_tolerance_not_free_electrical_energy():
    cfg = config(battery_transfer_gap_s=3)
    result = simulate_ups_sequence(
        cfg, battery(), [UPSLoad("it", 36, hold_up_s=1)], [UPSInput(0, 0)], duration_s=5, step_s=100
    )
    assert result.timeline.time_s.tolist() == pytest.approx([0, 1, 3])
    assert result.summary["service_interruption_load_seconds"] == 2
    assert result.summary["protected_unserved_kwh"] == pytest.approx(36 * 3 / 3600)
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 36 * 2 / 3600)


def test_bypass_modes_do_not_invent_storage_paths_or_available_bypass():
    loads = [UPSLoad("it", 36)]
    for mode in ("static_bypass", "maintenance_bypass"):
        result = simulate_ups_sequence(
            config(),
            battery(),
            loads,
            [UPSInput(0, 100, mode=mode), UPSInput(5, 0, mode=mode)],
            duration_s=10,
            step_s=100,
        )
        assert result.summary["protected_unserved_kwh"] == pytest.approx(36 * 5 / 3600)
        assert result.summary["battery_final_kwh"] == 1
        assert result.timeline.iloc[-1].reason == "bypass_source_unavailable"
    unavailable = simulate_ups_sequence(
        config(),
        battery(),
        loads,
        [UPSInput(0, 100, inverter_available=False, bypass_available=False)],
        duration_s=1,
    )
    assert unavailable.timeline.iloc[0].reason == "inverter_and_bypass_unavailable"
    fallback = simulate_ups_sequence(
        config(), battery(), loads, [UPSInput(0, 100, inverter_available=False)], duration_s=1
    )
    assert fallback.timeline.iloc[0]["mode"] == "static_bypass"


def test_bypass_switching_gap_and_no_recharge_in_maintenance_bypass():
    cfg = config(recharge_limit_kw=50, bypass_transfer_gap_s=2)
    result = simulate_ups_sequence(
        cfg,
        battery(),
        [UPSLoad("it", 10)],
        [UPSInput(0, 100), UPSInput(1, 100, mode="maintenance_bypass")],
        duration_s=5,
        step_s=100,
        initial_energy_kwh=0.5,
    )
    assert result.timeline.time_s.tolist() == [0, 1, 3]
    assert result.summary["battery_final_kwh"] == pytest.approx(0.5 + 50 / 3600)
    assert result.summary["protected_unserved_kwh"] == pytest.approx(20 / 3600)


def test_shared_kw_kva_envelope_protects_auxiliaries_in_declared_priority():
    cfg = UPSConfig(100, 50, inverter_efficiency=1, rectifier_efficiency=1)
    result = simulate_ups_sequence(
        cfg,
        battery(),
        [UPSLoad("pump", 8, 0.8, priority=-1, auxiliary=True), UPSLoad("it", 50, 0.8)],
        [UPSInput(0, 0)],
        duration_s=1,
    )
    assert result.loads.set_index("load").served_kw.to_dict() == pytest.approx(
        {"pump": 8, "it": 32}
    )
    assert result.timeline.iloc[0].battery_discharge_kw == pytest.approx(40)


def test_downstream_common_path_cannot_be_bypassed_by_stored_energy():
    net = DistributionNetwork(
        (C("ups_output", "source", 100), C("bus", "bus"), C("it", "load")),
        (L("input", "ups_output", "bus"), L("output", "bus", "it")),
    )
    result = simulate_ups_sequence(
        config(),
        battery(),
        [UPSLoad("it", 36)],
        [UPSInput(0, 0, distribution_state=DistributionState(failed=frozenset({"bus"})))],
        duration_s=1,
        network=net,
    )
    assert result.summary["protected_served_kwh"] == 0
    assert result.summary["battery_final_kwh"] == 1
    assert result.paths.iloc[0].blocked_by == ("bus",)


def test_synchronism_input_blocks_utility_return_and_invalid_trajectory_rejected():
    result = simulate_ups_sequence(
        config(),
        battery(),
        [UPSLoad("it", 36)],
        [UPSInput(0, 0, 36), UPSInput(5, 100, 36, synchronization_accepted=False)],
        duration_s=10,
        step_s=100,
    )
    assert result.summary["utility_kwh"] == 0
    with pytest.raises(ValueError, match="strictly increasing"):
        simulate_ups_sequence(
            config(),
            battery(),
            [UPSLoad("it", 1)],
            [UPSInput(0, 100), UPSInput(0, 0)],
            duration_s=1,
        )
