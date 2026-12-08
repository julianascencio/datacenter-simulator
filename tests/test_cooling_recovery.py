"""Independent thermal/energy fixtures; all equipment parameters are synthetic."""

from dataclasses import replace

import pytest

from datacenter_simulator.methods.cooling import ThermalZone
from datacenter_simulator.methods.cooling_recovery import (
    CoolingAuxiliary,
    LumpedThermalBuffer,
    ZoneCoolingCircuit,
    simulate_cooling_recovery,
)
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.protected_paths import (
    DistributionComponent,
    DistributionLink,
    DistributionNetwork,
    DistributionState,
)
from datacenter_simulator.methods.resilience import FailureEvent
from datacenter_simulator.methods.ups_sequence import UPSConfig, UPSInput
from datacenter_simulator.methods.workloads import ComputeDevice, Job, JobPhase
from datacenter_simulator.models.devices import Electrical


def device(name="rack", *, kw=30, **kwargs):
    return ComputeDevice(
        name, Electrical(48, kw, kw), 0, zone=ThermalZone(100, 0), throttle_c=100, **kwargs
    )


def run(devices=None, auxiliaries=None, circuits=None, *, energy=1, **kwargs):
    devices = [device()] if devices is None else devices
    jobs = kwargs.pop(
        "jobs", [Job(f"job-{d.id}", d.id, (JobPhase("compute", 100),)) for d in devices]
    )
    inputs = kwargs.pop("inputs", [UPSInput(0, 0)])
    return simulate_cooling_recovery(
        devices,
        jobs,
        auxiliaries or [],
        circuits or [],
        UPSConfig(200, 200, inverter_efficiency=1, rectifier_efficiency=1),
        Battery(energy, 200, 200, 1, 1, 0, 1, 1),
        inputs,
        duration_s=kwargs.pop("duration_s", 10),
        step_s=kwargs.pop("step_s", 100),
        **kwargs,
    )


def test_adiabatic_30_kw_100_kj_per_kelvin_for_ten_seconds():
    result = run(temperature_limit_c=26)
    # dT = P*t/C = 30*10/100 = 3 K; hit 26 C after 2*100/30 seconds.
    assert result.zones.iloc[-1].temperature_c == pytest.approx(27)
    assert result.zones.iloc[-1].time_to_limit_s == pytest.approx(20 / 3)
    assert result.summary["thermal_limit_exposure_zone_seconds"] == pytest.approx(10 / 3)
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 300 / 3600)
    assert result.summary["unfinished_work_s"] == pytest.approx(90)
    assert result.summary["it_electrically_unserved_kwh"] == 0


def test_protected_cooling_trades_battery_autonomy_for_thermal_survival():
    circuit = ZoneCoolingCircuit("cdu", ("rack",), ("pump",), 30)
    protected = run(
        auxiliaries=[CoolingAuxiliary("pump", 6, True)],
        circuits=[circuit],
        energy=0.1,
        duration_s=15,
        temperature_limit_c=26,
    )
    unprotected = run(
        auxiliaries=[CoolingAuxiliary("pump", 6, False)],
        circuits=[circuit],
        energy=0.1,
        duration_s=15,
        temperature_limit_c=26,
    )
    # 360 kJ lasts 10 s with a 36 kW protected load, 12 s with just 30 kW IT.
    assert protected.electrical.time_s.tolist() == pytest.approx([0, 10])
    assert unprotected.electrical.time_s.tolist() == pytest.approx([0, 12])
    assert protected.summary["it_interruption_load_seconds"] == 5
    assert unprotected.summary["it_interruption_load_seconds"] == 3
    assert protected.summary["protected_auxiliary_kwh"] == pytest.approx(6 * 10 / 3600)
    assert protected.summary["peak_temperature_c"] == pytest.approx(24)
    assert unprotected.summary["peak_temperature_c"] == pytest.approx(27.6)
    assert protected.summary["thermal_limit_exposure_zone_seconds"] == 0
    assert protected.summary["battery_final_kwh"] == unprotected.summary["battery_final_kwh"] == 0


def test_local_cdu_failure_is_not_masked_by_remote_spare_capacity():
    result = run(
        devices=[device("a"), device("b")],
        auxiliaries=[CoolingAuxiliary("pump-a", 2, True), CoolingAuxiliary("pump-b", 2, True)],
        circuits=[
            ZoneCoolingCircuit("cdu-a", ("a",), ("pump-a",), 30),
            ZoneCoolingCircuit("cdu-b", ("b",), ("pump-b",), 100),
        ],
        events=[FailureEvent("pump-a", 0, 10)],
    )
    temperatures = result.zones.set_index("zone").temperature_c
    assert temperatures["a"] == pytest.approx(27)
    assert temperatures["b"] == pytest.approx(24)
    assert result.cooling.set_index("circuit").zone_cooling_kw["cdu-b"] == pytest.approx(30)


def test_electrical_return_precedes_cooling_restart_and_limit_breach():
    result = run(
        auxiliaries=[CoolingAuxiliary("pump", 2, False)],
        circuits=[ZoneCoolingCircuit("cdu", ("rack",), ("pump",), 60, restart_delay_s=5)],
        inputs=[UPSInput(0, 0), UPSInput(5, 100)],
        duration_s=12,
        temperature_limit_c=26,
    )
    assert result.electrical.time_s.tolist() == pytest.approx([0, 5, 10])
    assert result.zones.temperature_c.tolist() == pytest.approx([25.5, 27, 26.4])
    assert result.zones.iloc[-1].time_to_limit_s == pytest.approx(20 / 3)
    assert result.cooling.capacity_start_kw.tolist() == [0, 0, 60]
    assert result.cooling.iloc[-1].restart_ready_s == 10
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 150 / 3600)
    assert result.summary["it_interruption_load_seconds"] == 0
    assert result.summary["thermal_limit_exposure_zone_seconds"] == pytest.approx(12 - 20 / 3)


def test_restart_then_linear_ramp_integrates_exactly_across_step_sizes():
    results = [
        run(
            auxiliaries=[CoolingAuxiliary("pump", 2, True)],
            circuits=[
                ZoneCoolingCircuit(
                    "cdu",
                    ("rack",),
                    ("pump",),
                    30,
                    restart_delay_s=2,
                    ramp_kw_per_s=10,
                    initially_running=False,
                )
            ],
            duration_s=5,
            step_s=step,
        )
        for step in (100, 0.25)
    ]
    # 150 kJ IT minus triangular cooling area 0.5*3*30 = 45 kJ; dT=1.05 K.
    for result in results:
        assert result.zones.iloc[-1].temperature_c == pytest.approx(25.05)
        assert result.summary["battery_final_kwh"] == pytest.approx(1 - 32 * 5 / 3600)
        assert (result.cooling.zone_cooling_kw * result.cooling.duration_s).sum() == pytest.approx(
            45
        )
    assert results[0].electrical.time_s.tolist() == pytest.approx([0, 2])


def test_finite_thermal_buffer_and_real_restoration_do_not_reset_on_grid_return():
    buffer = LumpedThermalBuffer("rack", 100, 10, 11, 10, 30, 30)
    exhausted = run(buffers=[buffer])
    # 300 kJ of IT heat: 100 kJ stored in buffer, 200 kJ in the 100 kJ/K zone.
    assert exhausted.zones.iloc[-1].temperature_c == pytest.approx(26)
    assert exhausted.buffers.iloc[-1].temperature_c == pytest.approx(11)
    assert exhausted.buffers.iloc[-1].stored_heat_kj == pytest.approx(100)
    restored = run(
        auxiliaries=[CoolingAuxiliary("pump", 2, False)],
        circuits=[ZoneCoolingCircuit("cdu", ("rack",), ("pump",), 60)],
        buffers=[buffer],
        inputs=[UPSInput(0, 0), UPSInput(10, 100)],
        duration_s=22,
        step_s=1,
    )
    assert restored.buffers.loc[restored.buffers.time_s == 10, "heat_start_kj"].iloc[
        0
    ] == pytest.approx(100)
    assert restored.buffers.iloc[-1].stored_heat_kj == pytest.approx(0, abs=1e-8)
    assert (restored.buffers.restored_kw * restored.buffers.duration_s).sum() == pytest.approx(100)
    assert restored.buffers.stored_heat_kj.min() >= -1e-8
    assert restored.buffers.stored_heat_kj.max() <= 100 + 1e-8
    assert restored.summary["battery_final_kwh"] == pytest.approx(1 - 300 / 3600)


def test_shared_auxiliary_is_counted_once_and_utility_limit_is_shared():
    result = run(
        devices=[device("a"), device("b")],
        auxiliaries=[CoolingAuxiliary("pump", 6, True)],
        circuits=[
            ZoneCoolingCircuit("cdu-a", ("a",), ("pump",), 30),
            ZoneCoolingCircuit("cdu-b", ("b",), ("pump",), 30),
        ],
    )
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 66 * 10 / 3600)
    assert result.summary["protected_auxiliary_kwh"] == pytest.approx(6 * 10 / 3600)
    direct = run(auxiliaries=[CoolingAuxiliary("pump", 6, False)], inputs=[UPSInput(0, 32)])
    # 6 kW direct pump + 26 kW UPS input = 32 kW utility; 4 kW battery supplies shortfall.
    assert direct.electrical.total_utility_kw.tolist() == pytest.approx([32])
    assert direct.summary["battery_final_kwh"] == pytest.approx(1 - 4 * 10 / 3600)
    assert direct.summary["unprotected_auxiliary_kwh"] == pytest.approx(6 * 10 / 3600)


def test_existing_workload_throttling_and_completion_are_exported():
    cold = replace(device(kw=0), throttle_c=40)
    hot = replace(cold, initial_temperature_c=45)
    job = Job("work", "rack", (JobPhase("compute", 8),), deadline_s=9)
    complete = run(devices=[cold], jobs=[job])
    throttled = run(devices=[hot], jobs=[job])
    assert complete.jobs.iloc[0].completion_s == pytest.approx(8)
    assert complete.summary["unfinished_work_s"] == 0
    assert throttled.summary["unfinished_work_s"] == pytest.approx(3)
    assert throttled.summary["thermal_throttled_work_s"] == pytest.approx(5)
    assert throttled.jobs.iloc[0].deadline_missed
    assert not throttled.jobs.iloc[0].completed


def test_unknown_mapping_and_transfer_phases_are_rejected():
    with pytest.raises(ValueError, match="unknown zone"):
        run(
            auxiliaries=[CoolingAuxiliary("pump", 2, True)],
            circuits=[ZoneCoolingCircuit("cdu", ("remote",), ("pump",), 30)],
        )
    with pytest.raises(ValueError, match="compute-only"):
        run(jobs=[Job("x", "rack", (JobPhase("transfer", 10, "a", "b"),))])


def test_downstream_delivery_losses_have_explicit_boundary_and_energy():
    result = run(it_delivery_efficiency=0.9)
    # IT terminal heat stays 30 kW; upstream demand is 30/0.9 kW.
    assert result.zones.iloc[-1].temperature_c == pytest.approx(27)
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - (30 / 0.9) * 10 / 3600)
    assert result.summary["it_delivery_loss_kwh"] == pytest.approx((30 / 0.9 - 30) * 10 / 3600)
    assert result.zones.iloc[0].it_ups_output_kw == pytest.approx(30 / 0.9)


def test_one_cooling_circuit_capacity_is_not_counted_twice_across_zones():
    result = run(
        devices=[device("a"), device("b")],
        auxiliaries=[CoolingAuxiliary("pump", 2, True)],
        circuits=[ZoneCoolingCircuit("cdu", ("a", "b"), ("pump",), 40)],
    )
    # 60 kW IT less one 40 kW circuit leaves 200 kJ across the two zones.
    assert result.zones.mechanical_cooling_kw.sum() == pytest.approx(40)
    assert ((result.zones.temperature_c - 24) * 100).sum() == pytest.approx(200)


def test_interior_temperature_peak_and_limit_crossings_are_reported():
    result = run(
        auxiliaries=[CoolingAuxiliary("pump", 2, True)],
        circuits=[
            ZoneCoolingCircuit(
                "cdu", ("rack",), ("pump",), 60, ramp_kw_per_s=20, initially_running=False
            )
        ],
        duration_s=3,
        temperature_limit_c=24.2,
    )
    # T(t)=24 + (30*t - 10*t**2)/100: maximum at t=1.5;
    # 24.2 C crossings at t=1 and t=2, despite returning to 24 C at t=3.
    assert result.zones.iloc[-1].temperature_c == pytest.approx(24)
    assert result.summary["peak_temperature_c"] == pytest.approx(24.225)
    assert result.summary["thermal_limit_exposure_zone_seconds"] == pytest.approx(1)
    assert result.zones.iloc[-1].time_to_limit_s == pytest.approx(1)


def test_isolated_pump_branch_leaves_it_powered_but_removes_local_cooling():
    network = DistributionNetwork(
        (
            DistributionComponent("ups_output", "source", 200),
            DistributionComponent("pump-breaker", "breaker", 2),
            DistributionComponent("pump", "load"),
            DistributionComponent("rack", "load"),
        ),
        (
            DistributionLink("feed-pump", "ups_output", "pump-breaker"),
            DistributionLink("pump-terminal", "pump-breaker", "pump"),
            DistributionLink("feed-it", "ups_output", "rack"),
        ),
    )
    result = run(
        auxiliaries=[CoolingAuxiliary("pump", 2, True)],
        circuits=[ZoneCoolingCircuit("cdu", ("rack",), ("pump",), 30)],
        network=network,
        inputs=[
            UPSInput(
                0, 0, distribution_state=DistributionState(isolated=frozenset({"pump-breaker"}))
            )
        ],
    )
    assert result.summary["it_electrically_unserved_kwh"] == 0
    assert result.summary["protected_auxiliary_kwh"] == 0
    assert result.summary["battery_final_kwh"] == pytest.approx(1 - 300 / 3600)
    assert result.zones.iloc[-1].temperature_c == pytest.approx(27)
    assert not result.cooling.iloc[0].powered
