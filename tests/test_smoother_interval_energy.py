"""Independent continuous-time integrals, not endpoint approximation regressions."""

from dataclasses import replace
from math import exp, log

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.methods.power_quality import simulate_power_quality
from datacenter_simulator.methods.power_smoothing import integrate_smoothing_interval
from datacenter_simulator.models.power_quality import EStatcom, WeakGrid


def device(**overrides):
    return replace(
        EStatcom(
            nominal_energy_mj=1e6,
            charge_efficiency=1,
            discharge_efficiency=1,
            recovery_tau_s=1e12,
            voltage_gain_mvar_per_pu=0,
        ),
        **overrides,
    )


@pytest.mark.parametrize("dt", [1.0, 0.1, 0.01])
@pytest.mark.parametrize("up", [True, False])
def test_held_step_integral_and_direction_efficiency(dt, up):
    c = device(charge_efficiency=0.8, discharge_efficiency=0.9)
    times = np.arange(0, 2, dt)
    load = np.where(times < 1, 50.0 if up else 100.0, 100.0 if up else 50.0)
    frame = pd.DataFrame({"time_s": times, "load_mw": load, "load_mvar": 0.0})
    result = simulate_power_quality(frame, WeakGrid(scr=100), c)
    support = (1 if up else -1) * 50 * (1 - exp(-1))
    expected_depletion = support / 0.9 if up else support * 0.8
    assert result.summary["net_storage_depletion_mj"] == pytest.approx(expected_depletion, abs=1e-6)
    assert (result.timeseries.support_p_mw * dt).sum() == pytest.approx(support, abs=1e-6)
    assert result.timeseries.filter_end_mw.iloc[-1] == pytest.approx(
        (100 if up else 50) - (50 if up else -50) * exp(-1)
    )


def test_peak_is_not_interval_average_and_power_saturation_is_integrated():
    c = device(active_limit_mw=20)
    step = integrate_smoothing_interval(100, 50, 500000, 500000, 1, c)
    crossing = log(50 / 20)
    expected = 20 * crossing + 50 * (exp(-crossing) - exp(-1))
    assert step.support_mean_mw == pytest.approx(expected, abs=1e-6)
    assert step.peak_discharge_mw == 20
    assert step.unmet_smoothing_mj == pytest.approx(50 * (1 - exp(-1)) - expected, abs=1e-6)
    assert step.peak_discharge_mw > step.support_mean_mw


@pytest.mark.parametrize("up", [True, False])
def test_soc_saturation_inside_interval_preserves_energy(up):
    c = device(nominal_energy_mj=10, charge_efficiency=0.8, discharge_efficiency=0.9)
    step = integrate_smoothing_interval(100 if up else 50, 50 if up else 100, 5, 5, 1, c)
    assert step.energy_end_mj == pytest.approx(1 if up else 9)
    assert step.support_mean_mw == pytest.approx(4 * 0.9 if up else -4 / 0.8, abs=1e-7)
    assert step.energy_end_mj - 5 + step.support_mean_mw + step.loss_mean_mw == pytest.approx(0)
    assert step.unmet_smoothing_mj > 20


def test_recovery_and_repeated_events_never_reset_inventory():
    c = device(nominal_energy_mj=100, recovery_tau_s=2)
    frame = pd.DataFrame(
        {
            "time_s": np.arange(10.0),
            "load_mw": [50, 100, 50, 100, 50, 50, 50, 50, 50, 50],
            "load_mvar": 0.0,
        }
    )
    f = simulate_power_quality(frame, WeakGrid(scr=100), c).timeseries
    np.testing.assert_allclose(f.energy_start_mj.iloc[1:], f.energy_end_mj.iloc[:-1])
    assert f.energy_end_mj.between(10 - 1e-7, 90 + 1e-7).all()
    assert (f.support_p_mw < 0).any()
    assert f.energy_end_mj.iloc[-1] == pytest.approx(
        50 - (f.support_p_mw + f.converter_loss_mw).sum(), abs=1e-7
    )


def test_zero_storage_and_no_support_keep_load_unchanged():
    frame = pd.DataFrame({"time_s": [0, 1, 2], "load_mw": [50, 100, 50], "load_mvar": 0})
    for compensator in (None, device(nominal_energy_mj=0)):
        f = simulate_power_quality(frame, WeakGrid(scr=100), compensator).timeseries
        np.testing.assert_allclose(f.pcc_p_mw, frame.load_mw)
        assert f.support_p_mw.eq(0).all()


def test_recovery_at_soc_boundary_can_restart_inward_flow():
    c = device(nominal_energy_mj=10, recovery_tau_s=1)
    step = integrate_smoothing_interval(100, 50, 5, 5, 10, c)
    assert 1 < step.energy_end_mj < 5
    assert step.peak_charge_mw > 0
    assert step.energy_end_mj - 5 + 10 * (
        step.support_mean_mw + step.loss_mean_mw
    ) == pytest.approx(0)
