"""Independent physical balances, commissioning boundaries and site economics."""

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.analysis.japan_power_siting import (
    evaluate_siting_case,
    export_japan_power_siting_study,
    main,
    siting_sensitivities,
)
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.power_siting import (
    compare_power_sites,
    evaluate_power_site,
    simulate_grid_day,
)
from datacenter_simulator.models.power_siting import PowerSite, SitingEconomics
from datacenter_simulator.use_cases.japan_power_siting import (
    PowerSitingCase,
    load_japan_power_siting_case,
)


def reference_site() -> PowerSite:
    return PowerSite(
        name="Hand calculation",
        connection_ready_month=0,
        construction_ready_month=0,
        grid_import_limit_kw=2,
        pue=1.2,
        electricity_per_kwh=2,
        site_capex=1000,
        annual_site_opex=120,
    )


def test_lossless_storage_respects_grid_and_inventory_at_either_day_boundary() -> None:
    # Each half-day has a 12 kWh surplus or deficit relative to the 2 kW grid.
    battery = Battery(12, 1, 1, 1, 1, 0, 1, 1)
    profile = (1.0,) * 12 + (3.0,) * 12
    for day in (profile, profile[12:] + profile[:12]):
        result = simulate_grid_day(day, pue=1, grid_import_limit_kw=2, battery=battery)
        assert result.summary["grid_import_mwh"] == pytest.approx(0.048)
        assert result.summary["facility_mwh"] == pytest.approx(0.048)
        assert result.summary["unserved_mwh"] == pytest.approx(0)
        assert result.summary["periodic_inventory_error_kwh"] == pytest.approx(0, abs=1e-8)
        assert result.hourly.grid_import_kw.max() <= 2 + 1e-9
        assert result.hourly.charge_kw.max() <= 1 + 1e-9
        assert result.hourly.discharge_kw.max() <= 1 + 1e-9
        assert result.hourly.battery_energy_kwh.between(-1e-8, 12 + 1e-8).all()
        np.testing.assert_allclose(result.hourly.balance_error_kw, 0, atol=1e-8)
        np.testing.assert_allclose(result.hourly.system_balance_error_kwh, 0, atol=1e-8)
        assert not ((result.hourly.charge_kw > 0) & (result.hourly.discharge_kw > 0)).any()


def test_round_trip_losses_are_bought_from_grid_headroom() -> None:
    # Every low hour buys 1 kWh, stores .8, then delivers .4 in the high hour.
    # Imports = 24 kWh; facility = 16.8 kWh; charge/discharge losses = 7.2 kWh.
    battery = Battery(1, 1, 1, 0.8, 0.5, 0, 1, 0)
    result = simulate_grid_day((0.0, 1.4) * 12, pue=1, grid_import_limit_kw=1, battery=battery)
    assert result.summary["grid_import_mwh"] == pytest.approx(0.024)
    assert result.summary["facility_mwh"] == pytest.approx(0.0168)
    assert result.summary["battery_loss_mwh"] == pytest.approx(0.0072)
    assert result.summary["unserved_mwh"] == pytest.approx(0, abs=1e-10)
    assert result.hourly.grid_import_kw.max() <= 1 + 1e-9
    assert result.summary["start_energy_kwh"] == pytest.approx(
        result.summary["end_energy_kwh"], abs=1e-8
    )


def test_large_initial_battery_cannot_cover_a_persistent_energy_shortfall() -> None:
    for initial_soc in (0, 1):
        battery = Battery(1_000_000, 10, 10, 1, 1, 0, 1, initial_soc)
        result = simulate_grid_day((2.0,) * 24, pue=1, grid_import_limit_kw=1, battery=battery)
        assert result.summary["unserved_mwh"] == pytest.approx(0.024)
        assert result.summary["grid_import_mwh"] == pytest.approx(0.024)
        assert result.hourly.discharge_kw.sum() == pytest.approx(0)
        assert result.summary["periodic_inventory_error_kwh"] == pytest.approx(0)


@pytest.mark.parametrize("limitation", ["power", "usable_energy"])
def test_battery_nameplate_and_reserve_limits_prevent_false_feasibility(limitation: str) -> None:
    battery = (
        Battery(100, 10, 0.1, 1, 1, 0, 1, 0)
        if limitation == "power"
        else Battery(12, 10, 10, 1, 1, 0.5, 1, 0.5)
    )
    result = simulate_grid_day(
        (1.0,) * 12 + (3.0,) * 12, pue=1, grid_import_limit_kw=2, battery=battery
    )
    assert result.summary["unserved_mwh"] == pytest.approx(
        0.0108 if limitation == "power" else 0.006
    )


def test_zero_discount_financial_fixture_and_pue_boundary() -> None:
    economics = SitingEconomics(3000, horizon_months=12, discount_rate=0)
    result = evaluate_power_site(reference_site(), (1.0,) * 24, economics)
    # 8.76 IT MWh gives 26,280 contribution. PUE 1.2 buys 10,512 kWh at 2 each.
    assert result.summary["feasible"]
    assert result.summary["annual_it_mwh"] == pytest.approx(8.76)
    assert result.summary["annual_facility_mwh"] == pytest.approx(10.512)
    assert result.monthly.gross_contribution.sum() == pytest.approx(26_280)
    assert result.monthly.electricity_cost.sum() == pytest.approx(21_024)
    assert result.monthly.site_opex.sum() == pytest.approx(120)
    assert result.monthly.loc[0, "capex"] == pytest.approx(1000)
    assert result.monthly.loc[1:, "capex"].sum() == 0
    assert result.summary["npv"] == pytest.approx(4136)
    assert result.summary["first_operating_month"] == 1
    assert result.summary["operating_months"] == 12


def test_month_end_discount_and_latest_readiness_have_no_early_revenue() -> None:
    economics = SitingEconomics(3000, horizon_months=12, discount_rate=0.12)
    site = replace(
        reference_site(),
        connection_ready_month=2,
        construction_ready_month=4,
        fibre_ready_month=6,
    )
    result = evaluate_power_site(site, (1.0,) * 24, economics)
    assert result.summary["ready_month"] == 6
    assert result.summary["first_operating_month"] == 7
    assert result.summary["operating_months"] == 6
    assert result.monthly.loc[:6, "gross_contribution"].sum() == 0
    assert result.monthly.loc[:6, "site_opex"].sum() == 0
    assert result.summary["npv"] == pytest.approx(
        -1000 + sum(428 / 1.12 ** (month / 12) for month in range(7, 13))
    )
    at_horizon = evaluate_power_site(replace(site, fibre_ready_month=12), (1.0,) * 24, economics)
    assert at_horizon.monthly.gross_contribution.sum() == 0
    assert at_horizon.summary["first_operating_month"] is None


def test_upgrade_changes_battery_losses_only_after_its_completion() -> None:
    battery = Battery(1, 1, 1, 0.8, 0.5, 0, 1, 0)
    site = replace(
        reference_site(),
        pue=1,
        grid_import_limit_kw=1,
        battery=battery,
        battery_capex=500,
        upgrade_month=6,
        upgraded_import_limit_kw=2,
    )
    result = evaluate_power_site(
        site, (0.0, 1.4) * 12, SitingEconomics(3000, horizon_months=12, discount_rate=0)
    )
    assert result.summary["feasible"]
    assert result.monthly.loc[0, "capex"] == pytest.approx(1500)
    assert result.monthly.loc[1:6, "grid_import_mwh"].sum() == pytest.approx(0.024 * 365 / 2)
    assert result.monthly.loc[7:12, "grid_import_mwh"].sum() == pytest.approx(0.0168 * 365 / 2)
    assert result.monthly.loc[6, "grid_import_limit_kw"] == 1
    assert result.monthly.loc[7, "grid_import_limit_kw"] == 2


def test_capacity_failure_before_readiness_does_not_disqualify_later_firm_supply() -> None:
    site = replace(
        reference_site(),
        construction_ready_month=6,
        grid_import_limit_kw=0.5,
        upgrade_month=3,
        upgraded_import_limit_kw=2,
    )
    economics = SitingEconomics(3000, horizon_months=12, discount_rate=0)
    result = evaluate_power_site(site, (1.0,) * 24, economics)
    assert result.summary["feasible"]
    assert result.summary["npv"] == pytest.approx(-1000 + 428 * 6)
    attempted_early = evaluate_power_site(
        replace(site, construction_ready_month=0), (1.0,) * 24, economics
    )
    assert not attempted_early.summary["feasible"]
    assert attempted_early.summary["npv"] is None
    assert attempted_early.monthly.gross_contribution.sum() == 0


def test_ranking_trades_earlier_revenue_against_site_premium_and_excludes_shortfall() -> None:
    economics = SitingEconomics(3000, horizon_months=12, discount_rate=0)
    fast = replace(reference_site(), name="Fast")
    slow = replace(reference_site(), name="Slow", connection_ready_month=6, site_capex=0)
    shortfall = replace(reference_site(), name="Shortfall", grid_import_limit_kw=0, site_capex=0)
    ranked = compare_power_sites((slow, shortfall, fast), (1.0,) * 24, economics)
    assert ranked.index[0] == "Fast"
    assert not ranked.loc["Shortfall", "feasible"]
    assert ranked.index[-1] == "Shortfall"
    overpriced = compare_power_sites((replace(fast, site_capex=3000), slow), (1.0,) * 24, economics)
    assert overpriced.index[0] == "Slow"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"pue": 0.9},
        {"electricity_per_kwh": float("inf")},
        {"grid_import_limit_kw": float("nan")},
        {"site_capex": -1},
        {"connection_ready_month": True},
        {"construction_ready_month": 1.5},
        {"fibre_ready_month": -1},
        {"upgrade_month": 6},
        {"upgraded_import_limit_kw": 3},
        {"upgrade_month": 6, "upgraded_import_limit_kw": 1},
    ],
)
def test_site_inputs_reject_invalid_physical_or_timing_assumptions(kwargs) -> None:
    with pytest.raises(ValueError):
        replace(reference_site(), **kwargs)


@pytest.mark.parametrize(
    "profile",
    [(1.0,) * 23, (float("nan"),) + (1.0,) * 23, (-1.0,) + (1.0,) * 23],
)
def test_non_daily_or_invalid_demand_is_rejected(profile) -> None:
    with pytest.raises(ValueError):
        simulate_grid_day(profile, pue=1.2, grid_import_limit_kw=2)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"horizon_months": 0},
        {"horizon_months": 12.5},
        {"discount_rate": float("nan")},
        {"discount_rate": -0.1},
        {"contribution_per_it_mwh": float("inf")},
    ],
)
def test_economic_inputs_reject_nonfinite_and_invalid_horizons(kwargs) -> None:
    with pytest.raises(ValueError):
        replace(SitingEconomics(3000), **kwargs)


def test_japan_fixture_distinguishes_peak_support_from_persistent_energy_shortfall(
    tmp_path,
) -> None:
    case = load_japan_power_siting_case()
    candidates = compare_power_sites(case.sites, case.it_kw, case.economics)
    assert candidates.feasible.sum() == 4
    assert candidates.loc["Metro reinforcement", "first_operating_month"] == 43
    assert candidates.loc["Power-rich firm connection", "first_operating_month"] == 21
    assert candidates.loc["Constrained connection + BESS", "first_operating_month"] == 19
    assert not candidates.loc["Constrained connection without BESS", "feasible"]
    assert not candidates.loc["Energy-short site + BESS", "feasible"]
    assert candidates.loc[
        "Constrained connection without BESS", "initial_unserved_mwh_per_day"
    ] == pytest.approx(80)
    assert candidates.loc[
        "Energy-short site + BESS", "initial_unserved_mwh_per_day"
    ] == pytest.approx(240)
    battery_site = next(site for site in case.sites if site.name == "Constrained connection + BESS")
    dispatch = evaluate_power_site(battery_site, case.it_kw, case.economics).daily_by_phase[
        "initial"
    ]
    assert dispatch.summary["facility_mwh"] == pytest.approx(2160)
    assert dispatch.summary["battery_loss_mwh"] == pytest.approx(80 / 0.95**2 - 80)
    assert dispatch.summary["unserved_mwh"] == pytest.approx(0, abs=1e-8)

    path = tmp_path / "replay.json"
    path.write_text(json.dumps(case.document), encoding="utf-8")
    replay = load_japan_power_siting_case(path)
    pd.testing.assert_frame_equal(
        candidates, compare_power_sites(replay.sites, replay.it_kw, replay.economics)
    )


def small_comparison_case() -> PowerSitingCase:
    source = load_japan_power_siting_case()
    document = {**source.document, "case": {**source.document["case"], "baseline": "Slow"}}
    return replace(
        source,
        document=document,
        sites=(
            replace(reference_site(), name="Slow", connection_ready_month=6, site_capex=0),
            replace(reference_site(), name="Fast"),
        ),
        it_kw=(1.0,) * 24,
        economics=SitingEconomics(3000, horizon_months=12, discount_rate=0),
    )


def test_additional_site_premium_equals_independent_npv_advantage() -> None:
    case = small_comparison_case()
    comparison, _ = evaluate_siting_case(case)
    # Fast: 12 * 428 - 1000 = 4136. Slow: 6 * 428 = 2568.
    assert comparison.loc["Fast", "additional_capex_headroom"] == pytest.approx(1568)
    assert comparison.loc["Fast", "npv_advantage_vs_baseline"] == pytest.approx(1568)
    assert comparison.loc["Fast", "months_earlier_than_baseline"] == 6
    at_limit, _ = evaluate_siting_case(
        replace(case, sites=(case.sites[0], replace(case.sites[1], site_capex=2568)))
    )
    assert at_limit.loc["Fast", "npv"] == pytest.approx(at_limit.loc["Slow", "npv"])
    overpriced, _ = evaluate_siting_case(
        replace(case, sites=(case.sites[0], replace(case.sites[1], site_capex=3000)))
    )
    assert overpriced.loc["Fast", "npv_advantage_vs_baseline"] == pytest.approx(-432)
    assert overpriced.loc["Fast", "additional_capex_headroom"] == 0


def test_infeasible_baseline_has_no_comparison_premium_or_opening_advantage() -> None:
    case = small_comparison_case()
    comparison, _ = evaluate_siting_case(
        replace(case, sites=(replace(case.sites[0], grid_import_limit_kw=0), case.sites[1]))
    )
    assert comparison.index[0] == "Fast"
    assert comparison.loc["Fast", "npv"] == pytest.approx(4136)
    assert comparison.npv_advantage_vs_baseline.isna().all()
    assert comparison.additional_capex_headroom.isna().all()
    assert comparison.months_earlier_than_baseline.isna().all()


def test_sensitivity_stresses_preserve_feasibility_and_one_variable_arithmetic() -> None:
    results = siting_sensitivities(small_comparison_case()).set_index(["variable", "value", "site"])
    assert results.loc[("contribution_multiplier", 0.5, "Fast"), "npv"] == pytest.approx(
        4136 - 26_280 * 0.5
    )
    assert results.loc[("electricity_price_multiplier", 1.25, "Fast"), "npv"] == pytest.approx(
        4136 - 21_024 * 0.25
    )
    # Only alternatives are delayed. The slow baseline continues its six operating months.
    assert results.loc[("alternative_connection_delay_months", 6, "Fast"), "npv"] == pytest.approx(
        6 * 428 - 1000
    )
    assert results.loc[("alternative_connection_delay_months", 6, "Slow"), "npv"] == pytest.approx(
        6 * 428
    )
    assert not results.loc[("alternative_connection_delay_months", 12, "Fast"), "feasible"]
    assert pd.isna(results.loc[("alternative_connection_delay_months", 12, "Fast"), "npv"])


def test_export_cli_replay_preserves_inputs_provenance_and_outputs(tmp_path, capsys) -> None:
    paths = export_japan_power_siting_study(tmp_path / "first")
    assert len(paths) == 7
    assert all(path.is_file() for path in paths.values())
    original = load_japan_power_siting_case()
    exported = json.loads(paths["inputs.json"].read_text(encoding="utf-8"))
    summary = json.loads(paths["summary.json"].read_text(encoding="utf-8"))
    assert exported == original.document
    assert summary["case"]["baseline"] == original.document["case"]["baseline"]
    html = paths["japan-power-siting.html"].read_text(encoding="utf-8")
    for source in original.document["evidence"]:
        assert source["url"] in html
    assert "Plotly.newPlot" in html
    preferred = summary["highest_incremental_site_npv"]
    assert preferred is not None
    assert next(row for row in summary["comparison"] if row["site"] == preferred)["feasible"]

    replay_dir = tmp_path / "replay"
    main(["--inputs", str(paths["inputs.json"]), "--output", str(replay_dir)])
    assert "Report:" in capsys.readouterr().out
    for filename in (
        "comparison.csv",
        "monthly_cashflows.csv",
        "daily_dispatch.csv",
        "sensitivities.csv",
    ):
        pd.testing.assert_frame_equal(
            pd.read_csv(paths[filename]), pd.read_csv(replay_dir / filename)
        )
    assert json.loads((replay_dir / "summary.json").read_text(encoding="utf-8")) == summary


def test_export_all_infeasible_never_names_a_preferred_site(tmp_path) -> None:
    document = load_japan_power_siting_case().document
    for site in document["sites"]:
        site["grid_import_limit_kw"] = 0
        if "upgraded_import_limit_kw" in site:
            site["upgraded_import_limit_kw"] = 0
    inputs = tmp_path / "unpowered.json"
    inputs.write_text(json.dumps(document), encoding="utf-8")
    paths = export_japan_power_siting_study(tmp_path / "result", inputs=inputs)
    summary = json.loads(paths["summary.json"].read_text(encoding="utf-8"))
    assert summary["highest_incremental_site_npv"] is None
    assert all(not row["feasible"] and row["npv"] is None for row in summary["comparison"])
    assert all(row["additional_capex_headroom"] is None for row in summary["comparison"])
    assert "No feasible site" in paths["japan-power-siting.html"].read_text(encoding="utf-8")
    monthly = pd.read_csv(paths["monthly_cashflows.csv"])
    assert monthly.gross_contribution.sum() == 0
