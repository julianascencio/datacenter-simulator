"""Independent causal, energy, timing and finite-inventory buffer fixtures."""

from dataclasses import replace
from math import exp, log

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.methods.bess_value import ramp_buffer_requirement
from datacenter_simulator.methods.buffering import aggregate_cohorts, pulse_trace, replay_buffers
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.buffering import BufferLayer, Cohort, SamplingSpec


def trace(values, dt=1):
    return pd.DataFrame({"time_s": np.arange(len(values)) * dt, "load_kw": values})


def layer(**changes):
    battery = Battery(
        1, 100, 100, charge_efficiency=1, discharge_efficiency=1, minimum_soc=0, maximum_soc=1
    )
    return replace(BufferLayer("rack", "battery-rack", "rack_dc", "ups_dc", battery, 1), **changes)


def replay(values, layers=None, **options):
    return replay_buffers(
        trace(values), [layer()] if layers is None else layers, input_boundary="rack_dc", **options
    )


def test_synchronized_and_opposite_cohorts_preserve_energy_and_useful_work():
    pulse = pulse_trace(period_steps=4, on_steps=2, cycles=3, peak_kw=10)
    common = Cohort("workers", pulse, count=2, work_units_per_trace=12)
    synced = aggregate_cohorts([common], dt_seconds=1)
    diverse = aggregate_cohorts(
        [replace(common, timing="independent", independent_offsets_steps=(0, 2))], dt_seconds=1
    )
    assert synced.summary["peak_kw"] == 20
    assert diverse.profile.load_kw.eq(10).all()
    assert synced.summary["energy_kwh"] == pytest.approx(120 / 3600)
    assert synced.summary["energy_kwh"] == diverse.summary["energy_kwh"]
    assert synced.summary["useful_work_units"] == diverse.summary["useful_work_units"] == 24


def test_phase_weight_and_count_have_explicit_linear_meaning():
    cohorts = [Cohort("a", (0, 2, 0, 2), 3, 0.5, 1, work_units_per_trace=4)]
    result = aggregate_cohorts(cohorts, dt_seconds=2)
    np.testing.assert_array_equal(result.profile.load_kw, [3, 0, 3, 0])
    assert result.summary["useful_work_units"] == 6
    assert result.summary["energy_kwh"] == pytest.approx(12 / 3600)


def test_zero_buffers_reproduce_the_complete_input_including_last_interval():
    result = replay([2, 9, 3, 7], [])
    np.testing.assert_array_equal(result.timeseries.upstream_kw, [2, 9, 3, 7])
    np.testing.assert_array_equal(result.timeseries.upstream_start_kw, [2, 9, 3, 7])
    assert result.summary["upstream_net_energy_kwh"] == pytest.approx(21 / 3600)
    assert result.summary["energy_balance_error_kwh"] == pytest.approx(0, abs=1e-12)


def test_ideal_replay_matches_independent_grid_trace_and_existing_ramp_envelope():
    demand = [0, 10, 10, 0, 0]
    result = replay(demand, [layer(grid_ramp_kw_per_s=2)])
    np.testing.assert_allclose(result.timeseries.upstream_kw, [0, 2, 4, 2, 0])
    np.testing.assert_allclose(result.layers.delivered_power_kw, [0, 8, 6, -2, 0])
    index = pd.date_range("2026-01-01", periods=len(demand), freq="s", tz="UTC")
    requirement = ramp_buffer_requirement(
        pd.Series(demand, index=index), grid_ramp_kw_per_s=2, dt_seconds=1
    )
    inventory = np.r_[0.5, result.layers.energy_end_kwh]
    assert np.ptp(inventory) == pytest.approx(requirement["minimum_lossless_energy_swing_kwh"])
    assert result.layers.peak_discharge_kw.max() == requirement["required_discharge_kw"]
    assert result.layers.peak_charge_kw.max() == requirement["required_charge_kw"]
    assert inventory[-1] - inventory[0] == pytest.approx(requirement["terminal_energy_change_kwh"])


@pytest.mark.parametrize("options", [{"measurement_delay_s": 3}, {"command_delay_s": 3}])
def test_delay_longer_than_pulse_preserves_its_initial_upstream_peak(options):
    result = replay([0, 10, 10, 0, 0, 0, 0], [layer(**options)])
    np.testing.assert_allclose(result.timeseries.upstream_start_kw.iloc[1:3], [10, 10])
    np.testing.assert_allclose(result.layers.delivered_power_kw.iloc[1:3], [0, 0])
    assert result.layers.delivered_power_kw.iloc[4] > 0
    assert result.layers.mean_reference_error_kwh.iloc[1] > 0


def test_actuator_integrates_mean_power_instead_of_using_its_endpoint():
    result = replay([0, 10], [layer(actuator_tau_s=2)])
    step = result.layers.iloc[1]
    expected_mean = 9 * (1 - 2 * (1 - exp(-0.5)))
    assert step.delivered_power_kw == pytest.approx(expected_mean)
    assert step.actuator_state_end_kw == pytest.approx(9 * (1 - exp(-0.5)))
    assert step.delivered_start_kw == 0
    assert step.upstream_start_kw == 10
    assert step.energy_end_kwh == pytest.approx(0.5 - expected_mean / 3600)


def test_upstream_controller_never_reads_future_downstream_interval_mean():
    local = layer(actuator_tau_s=1)
    site = layer(
        name="site",
        storage_id="battery-site",
        measurement_boundary="ups_dc",
        upstream_boundary="meter",
    )
    result = replay([0, 10], [local, site])
    row = result.layers.query("layer == 'site'").iloc[1]
    assert row.measured_kw == 10
    assert row.downstream_mean_kw < row.measured_kw
    assert row.requested_power_kw == 9
    assert result.summary["energy_balance_error_kwh"] == pytest.approx(0, abs=1e-12)


def test_soc_hit_inside_interval_caps_integrated_delivery_and_then_stops():
    device = Battery(5 / 3600, 100, 100, 1, 1, 0, 1, 1)
    result = replay([0, 10, 10], [layer(battery=device, grid_ramp_kw_per_s=1e-9)])
    np.testing.assert_allclose(result.layers.delivered_power_kw, [0, 5, 0], atol=1e-8)
    assert result.layers.delivered_start_kw.iloc[1] == pytest.approx(10, abs=1e-8)
    assert result.layers.delivered_end_kw.iloc[1] == 0
    assert result.layers.energy_end_kwh.iloc[1] == 0
    assert "minimum_soc" in result.layers.saturation_reason.iloc[1]


def test_actuator_reversal_splits_directional_losses_at_the_zero_crossing():
    device = replace(layer().battery, charge_efficiency=0.8, discharge_efficiency=0.9)
    result = replay([50, 100, 0], [layer(battery=device, grid_ramp_kw_per_s=10, actuator_tau_s=1)])
    first_discharge = 40 / exp(1)
    old_state = 40 * (1 - exp(-1))
    zero = log((old_state + 50) / 50)
    second_discharge = -50 * zero + (old_state + 50) * (1 - exp(-zero))
    second_net = -50 + (old_state + 50) * (1 - exp(-1))
    second_charge = second_discharge - second_net
    expected = 0.5 - (first_discharge + second_discharge) / 3600 / 0.9 + second_charge * 0.8 / 3600
    assert result.layers.energy_end_kwh.iloc[-1] == pytest.approx(expected)
    assert result.layers.energy_balance_error_kwh.abs().max() < 1e-12


def test_repeated_pulses_exhaust_inventory_and_explicit_recharge_restores_it():
    device = Battery(9 / 3600, 10, 10, 1, 1, 0, 1, 1)
    bare = layer(battery=device)
    isolated = replay([0, 10, 0, 0], [bare])
    repeated = replay([0, 10, 0, 0, 10, 0], [bare])
    recovery = replay(
        [0, 10, 0, 0, 10, 0], [replace(bare, recharge_policy="target_soc", recharge_tau_s=1)]
    )
    assert isolated.summary["unmet_support_kwh"] == pytest.approx(0)
    assert repeated.layers.delivered_power_kw.iloc[4] == 0
    assert repeated.summary["unmet_support_kwh"] == pytest.approx(9 / 3600)
    assert recovery.layers.delivered_power_kw.iloc[4] == 9
    assert recovery.layers.delivered_power_kw.iloc[2] == -9
    assert recovery.summary["upstream_net_energy_kwh"] > repeated.summary["upstream_net_energy_kwh"]


def test_each_layer_losses_and_auxiliary_heat_are_counted_once():
    local = layer(
        battery=replace(layer().battery, charge_efficiency=0.8, discharge_efficiency=0.9),
        auxiliary_kw=2,
    )
    site = layer(
        name="site",
        storage_id="battery-site",
        measurement_boundary="ups_dc",
        upstream_boundary="meter",
        battery=replace(layer().battery, charge_efficiency=0.7, discharge_efficiency=0.85),
        auxiliary_kw=3,
        grid_ramp_kw_per_s=0.5,
    )
    result = replay([0, 10, 10, 0, 0], [local, site])
    f = result.layers
    for row in f.itertuples():
        expected_loss = max(row.delivered_power_kw, 0) * (
            1 / (0.9 if row.layer == "rack" else 0.85) - 1
        ) + max(-row.delivered_power_kw, 0) * (1 - (0.8 if row.layer == "rack" else 0.7))
        assert row.storage_loss_kw == pytest.approx(expected_loss)
    assert f.energy_balance_error_kwh.abs().max() < 1e-12
    assert f.boundary_balance_error_kw.abs().max() < 1e-12
    assert result.summary["auxiliary_energy_kwh"] == pytest.approx(5 * 5 / 3600)
    assert result.summary["storage_loss_kwh"] == pytest.approx(f.storage_loss_kw.sum() / 3600)
    assert result.summary["energy_balance_error_kwh"] == pytest.approx(0, abs=1e-12)


def test_external_per_step_power_envelope_caps_target_at_the_declared_boundary():
    limits = pd.DataFrame(
        {"time_s": [0, 1, 2], "max_charge_kw": [0, 0, 0], "max_discharge_kw": [100, 2, 0]}
    )
    result = replay([0, 10, 10], power_limits={"rack": limits})
    np.testing.assert_allclose(result.layers.delivered_power_kw, [0, 2, 0])
    assert result.layers.saturation_reason.iloc[1] == "discharge_power"
    assert result.layers.energy_end_kwh.iloc[-1] == pytest.approx(0.5 - 2 / 3600)


def test_charge_power_and_full_inventory_limits_do_not_hide_losses_or_free_energy():
    device = replace(layer().battery, max_charge_kw=3, charge_efficiency=0.8)
    result = replay([10, 0], [layer(battery=device)])
    assert result.layers.delivered_power_kw.iloc[1] == -3
    assert result.layers.storage_loss_kw.iloc[1] == pytest.approx(0.6)
    assert result.layers.energy_end_kwh.iloc[1] == pytest.approx(0.5 + 2.4 / 3600)
    full = replay([10, 0], [layer(battery=replace(device, initial_soc=1))])
    assert full.layers.delivered_power_kw.iloc[1] == 0
    assert "maximum_soc" in full.layers.saturation_reason.iloc[1]
    assert full.summary["energy_balance_error_kwh"] == pytest.approx(0, abs=1e-12)


@pytest.mark.parametrize("semantics", ["interval_average", "instantaneous"])
def test_nonheld_samples_keep_their_semantics_and_mark_unknown_subinterval_peaks(semantics):
    result = replay([0, 10, 0], sampling=SamplingSpec(semantics=semantics))
    assert result.summary["input_semantics"] == semantics
    assert "held-waveform approximation" in result.summary["resolution_status"]
    with pytest.raises(ValueError, match="unresolved event/ramp"):
        replay([0, 10, 0], sampling=SamplingSpec(semantics=semantics, require_resolved=True))


def test_upsampling_and_insufficient_bandwidth_cannot_certify_unresolved_events():
    spec = SamplingSpec(
        acquisition_interval_s=10, shortest_event_s=2, bandwidth_hz=1, required_bandwidth_hz=5
    )
    result = replay([0, 10, 0], sampling=spec)
    status = result.summary["resolution_status"]
    assert "finer than the acquisition" in status
    assert "too few acquired samples" in status
    assert "bandwidth is insufficient" in status
    with pytest.raises(ValueError, match="unresolved"):
        replay([0, 10, 0], sampling=replace(spec, require_resolved=True))


def test_duplicate_storage_and_disconnected_physical_boundaries_are_rejected():
    first = layer()
    with pytest.raises(ValueError, match="one physical storage"):
        replay(
            [0, 10],
            [
                first,
                replace(
                    first, name="second", measurement_boundary="ups_dc", upstream_boundary="meter"
                ),
            ],
        )
    with pytest.raises(ValueError, match="preceding upstream"):
        replay([0, 10], [first, replace(first, name="second", storage_id="new")])


def test_delay_resolution_terminal_inventory_and_bad_envelopes_fail_explicitly():
    with pytest.raises(ValueError, match="integer number"):
        replay([0, 10], [layer(measurement_delay_s=0.5)])
    with pytest.raises(ValueError, match="terminal SOC"):
        replay([0, 10], [layer(terminal_soc=0.5)])
    with pytest.raises(ValueError, match="unknown layer"):
        replay([0, 10], power_limits={"unknown": pd.DataFrame()})
    with pytest.raises(ValueError, match="matching rows"):
        replay([0, 10], power_limits={"rack": pd.DataFrame()})


@pytest.mark.parametrize(
    "changes",
    [
        {"count": 0},
        {"weight": float("nan")},
        {"trace_kw": (0, -1)},
        {"phase_offset_steps": 0.5},
        {"timing": "independent"},
        {"timing": "unverified"},
    ],
)
def test_invalid_cohort_declarations_are_rejected(changes):
    with pytest.raises(ValueError):
        replace(Cohort("a", (0, 1)), **changes)
