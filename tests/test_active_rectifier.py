"""Independent P/Q geometry, AC/DC boundaries and finite storage checks."""

from dataclasses import replace
from math import sqrt

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.methods.active_rectifier import simulate_active_rectifier
from datacenter_simulator.methods.converter_capability import clip_pq_at_voltage, solve_pq_delivery
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.power_quality import simulate_power_quality, solve_pcc
from datacenter_simulator.models.active_rectifier import ACConverterEnvelope, ActiveRectifier
from datacenter_simulator.models.power_quality import EStatcom, WeakGrid


def converter(**changes):
    return replace(
        ActiveRectifier(
            ACConverterEnvelope(10, 35), 20000, rectifying_efficiency=1, inverting_efficiency=1
        ),
        **changes,
    )


def profile(load=(6000, 6000), q=(0, 0), storage=(0, 0), **extra):
    return pd.DataFrame(
        {
            "time_s": np.arange(len(load)),
            "dc_load_kw": load,
            "dc_voltage_v": 800,
            "q_request_mvar": q,
            "storage_request_kw": storage,
            **extra,
        }
    )


def test_nominal_current_contracts_100_mva_to_80_at_point_eight_pu():
    current = 100000 / (sqrt(3) * 35)
    envelope = ACConverterEnvelope(100, 35, current)
    p = clip_pq_at_voltage(60, 100, envelope, 0.8)
    assert p.limit_mva == pytest.approx(80)
    assert p.p_mw == 60
    assert p.q_mvar == pytest.approx(sqrt(80**2 - 60**2))
    assert p.current_a == pytest.approx(current)
    assert "ac_current" in p.limiting_constraints
    q = clip_pq_at_voltage(60, 100, envelope, 0.8, priority="q")
    assert q.p_mw == 0
    assert q.q_mvar == pytest.approx(80)


@pytest.mark.parametrize("reactive", [-8, 8])
def test_rectifier_shares_full_mva_with_leading_and_lagging_vars(reactive):
    result = simulate_active_rectifier(profile(q=(reactive, reactive)), WeakGrid(), converter())
    f = result.timeseries
    np.testing.assert_allclose(f.delivered_p_mw, -6)
    np.testing.assert_allclose(f.delivered_q_mvar, reactive)
    np.testing.assert_allclose(f.converter_mva, 10)
    assert f.unserved_dc_kw.eq(0).all()
    assert f.dc_balance_error_kw.abs().max() < 1e-9


def test_q_priority_exposes_dc_deficit_and_battery_cover():
    inputs = profile(q=(10, 10))
    bare = simulate_active_rectifier(inputs, WeakGrid(), converter(priority="q"))
    assert bare.timeseries.unserved_dc_kw.eq(6000).all()
    battery = Battery(10, 6000, 6000, minimum_soc=0, maximum_soc=1, initial_soc=0.5)
    backed = simulate_active_rectifier(inputs, WeakGrid(), converter(priority="q"), battery=battery)
    assert backed.timeseries.unserved_dc_kw.eq(0).all()
    assert backed.summary["terminal_energy_kwh"] == pytest.approx(5 - 6000 * 2 / 3600 / 0.96)
    assert backed.timeseries.energy_balance_error_kwh.abs().max() < 1e-9


def test_voltage_and_capacity_are_solved_at_the_same_current_limited_point():
    current = 100000 / (sqrt(3) * 35)
    model = ActiveRectifier(
        ACConverterEnvelope(100, 35, current),
        200000,
        rectifying_efficiency=1,
        inverting_efficiency=1,
    )
    grid = WeakGrid(scr=20, source_voltage_pu=0.8)
    result = simulate_active_rectifier(profile(load=(60000, 60000), q=(100, 100)), grid, model)
    for row in result.timeseries.itertuples():
        actual = abs(solve_pcc(grid, -row.delivered_p_mw, -row.delivered_q_mvar).voltage_pu)
        assert row.voltage_pu == pytest.approx(actual, abs=1e-9)
        assert row.ac_current_a <= current + 1e-5
        assert row.converter_mva <= 100 * actual + 1e-6


def test_dc_current_module_availability_and_voltage_range_are_real_constraints():
    model = converter(dc_current_limit_a=1000)
    f = simulate_active_rectifier(
        profile(load=(1000, 1000), available_fraction=(1, 0.5)), WeakGrid(), model
    ).timeseries
    np.testing.assert_allclose(f.served_dc_kw, [800, 400])
    np.testing.assert_allclose(f.dc_current_a, [1000, 500])
    invalid = profile(load=(1000, 1000)).assign(dc_voltage_v=500)
    f = simulate_active_rectifier(invalid, WeakGrid(), model).timeseries
    assert f.served_dc_kw.eq(0).all()
    assert f.limiting_constraints.str.contains("dc_voltage").all()


def test_import_export_reversal_accounts_for_losses_once():
    model = converter(rectifying_efficiency=0.9, inverting_efficiency=0.8)
    battery = Battery(100, 300, 300, charge_efficiency=0.95, discharge_efficiency=0.9)
    result = simulate_active_rectifier(
        profile(load=(100, 100), storage=(300, -200)), WeakGrid(), model, battery=battery
    )
    f = result.timeseries
    np.testing.assert_allclose(f.delivered_p_mw, [0.16, -1 / 3])
    np.testing.assert_allclose(f.converter_loss_kw, [40, 100 / 3])
    np.testing.assert_allclose(f.storage_power_kw, [300, -200])
    assert result.summary["terminal_energy_kwh"] == pytest.approx(
        50 - (300 / 0.9 - 200 * 0.95) / 3600
    )
    assert result.summary["net_ac_import_kwh"] + 50 - result.summary[
        "terminal_energy_kwh"
    ] == pytest.approx(
        result.summary["served_dc_kwh"]
        + result.summary["converter_loss_kwh"]
        + result.summary["storage_loss_kwh"]
    )


def test_empty_storage_cannot_export_and_terminal_inventory_is_not_reset():
    battery = Battery(10, 6000, 6000, initial_soc=0.1)
    result = simulate_active_rectifier(
        profile(storage=(8000, 8000)), WeakGrid(), converter(), battery=battery
    )
    assert (result.timeseries.delivered_p_mw < 0).all()
    assert result.timeseries.storage_power_kw.eq(0).all()
    with pytest.raises(ValueError, match="terminal SOC"):
        simulate_active_rectifier(
            profile(storage=(8000, 8000)),
            WeakGrid(),
            converter(),
            battery=replace(battery, initial_soc=0.5),
            terminal_soc=0.5,
        )


def test_no_support_regression_is_loss_qualified_rectification():
    model = converter(rectifying_efficiency=0.95)
    f = simulate_active_rectifier(profile(), WeakGrid(), model).timeseries
    np.testing.assert_allclose(f.delivered_p_mw, -6 / 0.95)
    np.testing.assert_allclose(f.served_dc_kw, 6000)
    np.testing.assert_allclose(f.converter_loss_kw, 6000 * (1 / 0.95 - 1))


def test_standalone_current_limit_applies_to_active_peaks_with_both_priorities():
    inputs = pd.DataFrame({"time_s": [0, 1, 2, 3], "load_mw": [60, 120, 120, 60], "load_mvar": 20})
    current = 100000 / (sqrt(3) * 35)
    device = EStatcom(nominal_energy_mj=10000, ac_current_limit_a=current)
    grid = WeakGrid(scr=20, source_voltage_pu=0.8)
    p = simulate_power_quality(inputs, grid, device)
    q = simulate_power_quality(inputs, grid, replace(device, pq_priority="q"))
    for result in (p, q):
        f = result.timeseries
        assert f.converter_peak_current_a.max() <= current + 1e-5
        assert f.energy_balance_error_mj.abs().max() < 1e-7
        assert f.converter_mva.le(100 * f.voltage_pu + 1e-6).all()
        np.testing.assert_allclose(f.requested_q_mvar - f.support_q_mvar, f.unmet_q_mvar)
    assert q.summary["unmet_smoothing_mj"] > p.summary["unmet_smoothing_mj"] + 50
    assert q.timeseries.support_q_mvar.iloc[1] > p.timeseries.support_q_mvar.iloc[1]


def test_explicit_unlimited_current_retains_default_standalone_results():
    inputs = pd.DataFrame({"time_s": [0, 1, 2], "load_mw": [50, 100, 50], "load_mvar": 0})
    device = EStatcom()
    assert device.ac_current_limit_a is None
    original = simulate_power_quality(inputs, WeakGrid(), device)
    explicit = simulate_power_quality(inputs, WeakGrid(), replace(device, ac_current_limit_a=None))
    pd.testing.assert_frame_equal(original.timeseries, explicit.timeseries)


def test_capability_failure_is_not_reported_as_feasible():
    def impossible(p, q):
        raise ValueError("unsolvable circuit")

    with pytest.raises(ValueError, match="did not converge"):
        solve_pq_delivery(1, 1, ACConverterEnvelope(10, 35), impossible)


@pytest.mark.parametrize("priority", ["p", "q"])
def test_standalone_current_limit_uses_actual_peak_voltage_and_no_free_active_energy(priority):
    current = 100000 / (sqrt(3) * 35)
    c = EStatcom(
        ac_current_limit_a=current,
        pq_priority=priority,
        voltage_gain_mvar_per_pu=400,
        nominal_energy_mj=0,
    )
    inputs = pd.DataFrame({"time_s": [0, 1], "load_mw": [60, 60], "load_mvar": [20, 20]})
    result = simulate_power_quality(inputs, WeakGrid(source_voltage_pu=0.8, scr=20), c)
    f = result.timeseries
    assert f.support_p_mw.eq(0).all()
    assert f.converter_peak_current_a.max() <= current + 1e-5
    assert (f.converter_mva <= 100 * f.voltage_pu + 1e-5).all()
    assert f.current_limited.all()


@pytest.mark.parametrize(
    "changes",
    [
        {"dc_current_limit_a": 0},
        {"minimum_dc_v": 1100},
        {"priority": "x"},
        {"inverting_efficiency": 1.2},
    ],
)
def test_invalid_converter_parameters(changes):
    with pytest.raises(ValueError):
        converter(**changes)
