"""Independent RC, LC, RLC, matrix-exponential and switching-energy checks."""

from dataclasses import replace

import numpy as np
import pytest
from scipy.linalg import expm

from datacenter_simulator.methods.dc_fault import simulate_dc_fault
from datacenter_simulator.models.dc_fault import (
    DCFaultCircuit,
    FaultCapacitorBranch,
    FaultControlledSource,
)


def run(circuit, duration=0.004, step=0.0002, max_step=None):
    return simulate_dc_fault(circuit, duration_s=duration, report_step_s=step, max_step_s=max_step)


def test_rc_exact_voltage_current_and_split_dissipation():
    cap = FaultCapacitorBranch("rack", "downstream", 0.01, 100, 0.1)
    result = run(DCFaultCircuit((cap,), (), 0.1, "synthetic RC"))
    f = result.timeseries
    expected_v = 100 * np.exp(-f.time_s.to_numpy() / 0.002)
    np.testing.assert_allclose(f.rack_voltage_v, expected_v, rtol=2e-8, atol=1e-8)
    np.testing.assert_allclose(f.fault_current_a, expected_v / 0.2, rtol=2e-8)
    released = 50 * (1 - np.exp(-2 * 0.004 / 0.002))
    assert result.summary["fault_energy_j"] == pytest.approx(released / 2, rel=1e-8)
    assert result.summary["branch_resistor_energy_j"] == pytest.approx(released / 2, rel=1e-8)
    assert result.summary["peak_fault_current_a"] == pytest.approx(500)
    assert result.summary["energy_balance_error_max_j"] < 1e-6


def test_passive_lc_quarter_period_and_peak_between_reporting_points():
    cap = FaultCapacitorBranch("rack", "local", 0.01, 100, 0, 0.001)
    omega = 1 / np.sqrt(0.001 * 0.01)
    duration = np.pi / (2 * omega)
    result = run(DCFaultCircuit((cap,), (), 0, "synthetic LC"), duration, duration / 3)
    f = result.timeseries
    np.testing.assert_allclose(f.rack_voltage_v, 100 * np.cos(omega * f.time_s), atol=2e-6)
    np.testing.assert_allclose(
        f.rack_current_a, 100 * np.sqrt(10) * np.sin(omega * f.time_s), atol=2e-6
    )
    assert result.summary["peak_branch_current_a"]["rack"] == pytest.approx(
        100 * np.sqrt(10), rel=1e-7
    )
    assert result.summary["final_stored_energy_j"] == pytest.approx(50, abs=1e-6)
    assert result.summary["energy_balance_error_max_j"] < 1e-6


def test_rlc_against_independent_underdamped_solution():
    cap = FaultCapacitorBranch("rack", "local", 0.01, 100, 0.1, 0.001)
    result = run(DCFaultCircuit((cap,), (), 0, "synthetic RLC"), 0.02, 0.0005)
    t = result.timeseries.time_s.to_numpy()
    alpha = 0.1 / (2 * 0.001)
    omega = np.sqrt(1 / (0.001 * 0.01) - alpha**2)
    expected_v = 100 * np.exp(-alpha * t) * (np.cos(omega * t) + alpha / omega * np.sin(omega * t))
    expected_i = 100 / (0.001 * omega) * np.exp(-alpha * t) * np.sin(omega * t)
    np.testing.assert_allclose(result.timeseries.rack_voltage_v, expected_v, atol=2e-6)
    np.testing.assert_allclose(result.timeseries.rack_current_a, expected_i, atol=2e-6)
    assert result.summary["energy_balance_error_max_j"] < 1e-6


def test_common_bus_coupling_matches_independent_matrix_exponential():
    caps = (
        FaultCapacitorBranch("a", "upstream", 0.01, 100, 0.1),
        FaultCapacitorBranch("b", "local", 0.02, 80, 0.2),
    )
    resistance = 0.1
    result = run(DCFaultCircuit(caps, (), resistance, "synthetic coupled RC"))
    g = 1 / resistance + sum(1 / c.resistance_ohm for c in caps)
    matrix = np.zeros((2, 2))
    for i, cap in enumerate(caps):
        for j, other in enumerate(caps):
            matrix[i, j] = 1 / (cap.capacitance_f * cap.resistance_ohm * other.resistance_ohm * g)
        matrix[i, i] -= 1 / (cap.capacitance_f * cap.resistance_ohm)
    for row in result.timeseries.itertuples():
        expected = expm(matrix * row.time_s) @ np.array([100, 80])
        np.testing.assert_allclose([row.a_voltage_v, row.b_voltage_v], expected, atol=1e-6)
        assert row.bus_voltage_v / resistance == pytest.approx(row.a_current_a + row.b_current_a)
    assert result.summary["energy_balance_error_max_j"] < 1e-6


def test_control_delay_uses_actual_bus_voltage_and_bounded_prelimit_current():
    source = FaultControlledSource("pcs", 100, 1, 60, 10, 0.001)
    delayed = run(DCFaultCircuit((), (source,), 1, "synthetic source"), 0.002)
    immediate = run(
        DCFaultCircuit(
            (), (replace(source, current_limit_delay_s=0),), 1, "synthetic immediate source"
        ),
        0.002,
    )
    assert delayed.summary["source_bus_energy_j"] == pytest.approx(
        50 * 50 * 0.001 + 10 * 10 * 0.001
    )
    assert immediate.summary["source_bus_energy_j"] == pytest.approx(10 * 10 * 0.002)
    assert delayed.summary["peak_source_current_a"]["pcs"] == pytest.approx(50)
    assert immediate.summary["peak_source_current_a"]["pcs"] == pytest.approx(10)
    assert delayed.summary["energy_balance_error_max_j"] < 1e-8


def test_source_energy_exhaustion_is_located_inside_interval():
    source = FaultControlledSource("pcs", 100, 1, 10, 10, available_bus_energy_j=0.05)
    result = run(DCFaultCircuit((), (source,), 1, "finite bus-side source"), 0.002, 0.001)
    assert result.summary["source_bus_energy_j"] == pytest.approx(0.05, abs=1e-9)
    event = result.events.query("event == 'energy_exhausted'").iloc[0]
    assert event.time_s == pytest.approx(0.0005, abs=1e-10)
    assert result.timeseries.iloc[-1].pcs_current_a == 0


def test_simultaneous_source_exhaustion_cannot_bypass_either_quota():
    # Two 10 A sources feed a 1 ohm fault: V=20 V, each delivers 200 W.
    # Each 0.1 J inventory must therefore end at 0.5 ms, even if the ODE
    # solver reports only one of the coincident terminal event roots.
    sources = tuple(
        FaultControlledSource(name, 100, 1, 10, 10, available_bus_energy_j=0.1)
        for name in ("a", "b")
    )
    result = run(DCFaultCircuit((), sources, 1, "two finite sources"), 0.002, 0.001)
    depleted = result.events.query("event == 'energy_exhausted'")
    assert set(depleted.component) == {"a", "b"}
    np.testing.assert_allclose(depleted.time_s, 0.0005, atol=1e-10)
    assert result.summary["source_bus_energy_j"] == pytest.approx(0.2, abs=1e-9)
    final = result.timeseries.iloc[-1]
    assert final.a_current_a == final.b_current_a == 0
    assert final.a_delivered_j == pytest.approx(0.1, abs=1e-9)
    assert final.b_delivered_j == pytest.approx(0.1, abs=1e-9)


def test_upstream_isolation_preserves_local_capacitor_and_accounts_for_inductor():
    caps = (
        FaultCapacitorBranch(
            "upstream",
            "before-breaker",
            0.01,
            100,
            0.1,
            0.001,
            disconnect_after_s=0.001,
            absorbing_clamp=True,
        ),
        FaultCapacitorBranch("rack", "after-breaker", 0.02, 80, 0.2),
    )
    result = run(DCFaultCircuit(caps, (), 0.1, "inductive isolation with explicit clamp"), 0.004)
    after = result.timeseries[result.timeseries.time_s > 0.001]
    assert not after.upstream_connected.any()
    assert np.ptp(after.upstream_voltage_v) < 1e-12
    assert after.rack_connected.all()
    assert after.rack_current_a.max() > 0
    assert result.summary["clamp_absorbed_j"] > 0
    event = result.events.iloc[0]
    before = result.timeseries[
        (result.timeseries.time_s == 0.001) & result.timeseries.upstream_connected
    ].iloc[-1]
    assert event.clamp_absorbed_j == pytest.approx(0.5 * 0.001 * before.upstream_current_a**2)
    assert result.summary["energy_balance_error_max_j"] < 2e-6


def test_reverse_blocking_is_explicit_and_never_inferred_from_location():
    caps = (
        FaultCapacitorBranch("high", "local", 0.01, 100, 0.1),
        FaultCapacitorBranch("low", "upstream", 0.01, 0, 0.1),
    )
    plain = run(DCFaultCircuit(caps, (), 1, "bidirectional capacitor branches"), 0.0005)
    blocked = run(
        DCFaultCircuit(
            (caps[0], replace(caps[1], reverse_blocking=True)),
            (),
            1,
            "explicit ideal RC reverse blocking",
        ),
        0.0005,
    )
    assert plain.timeseries.low_current_a.min() < 0
    assert blocked.timeseries.low_current_a.eq(0).all()
    assert blocked.timeseries.low_voltage_v.eq(0).all()


def test_refined_integration_agrees_on_peak_and_energy():
    cap = FaultCapacitorBranch("rack", "local", 0.01, 100, 0.1, 0.001)
    circuit = DCFaultCircuit((cap,), (), 0.05, "synthetic convergence")
    coarse = run(circuit, 0.01, 0.002, 0.002)
    fine = run(circuit, 0.01, 0.0002, 0.0002)
    for key in ("peak_fault_current_a", "fault_energy_j", "branch_resistor_energy_j"):
        assert coarse.summary[key] == pytest.approx(fine.summary[key], rel=2e-7)


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"resistance_ohm": 0}, "bounded current"),
        ({"inductance_h": 0.001, "disconnect_after_s": 0.001}, "absorbing clamp"),
        ({"inductance_h": 0.001, "reverse_blocking": True}, "commutation"),
        ({"capacitance_f": -1}, "capacitance"),
    ],
)
def test_unsupported_or_unbounded_circuits_fail_explicitly(arguments, message):
    kwargs = dict(
        id="c", location="local", capacitance_f=0.01, initial_voltage_v=100, resistance_ohm=0.1
    )
    kwargs.update(arguments)
    with pytest.raises(ValueError, match=message):
        FaultCapacitorBranch(**kwargs)


def test_duplicate_ids_and_bad_timing_are_rejected():
    cap = FaultCapacitorBranch("c", "local", 0.01, 100, 0.1)
    with pytest.raises(ValueError, match="unique"):
        DCFaultCircuit((cap, cap), (), 0.1, "synthetic")
    with pytest.raises(ValueError, match="report_step_s"):
        simulate_dc_fault(
            DCFaultCircuit((cap,), (), 0.1, "synthetic"), duration_s=1, report_step_s=0
        )


@pytest.mark.parametrize("identity", ["bus", "fault"])
def test_component_ids_cannot_overwrite_aggregate_trace_fields(identity):
    cap = FaultCapacitorBranch(identity, "local", 0.01, 100, 0.1)
    with pytest.raises(ValueError, match="reserved"):
        DCFaultCircuit((cap,), (), 0.1, "synthetic")


def test_offline_export_replays_original_circuit(tmp_path):
    from datacenter_simulator.analysis.dc_fault import fault_study

    first = fault_study(tmp_path / "first")
    second = fault_study(tmp_path / "second", tmp_path / "first/delayed_limit-inputs.json")
    assert first["delayed_limit"].summary == second["replay"].summary
    assert (tmp_path / "first/delayed_limit-events.csv").is_file()
