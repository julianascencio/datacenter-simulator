"""Independent physical and financial fixtures for temporary inference capacity."""

import hashlib
import json
import re
import socket
import sys
from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest

from datacenter_simulator.analysis.bridge_capacity import (
    bridge_inputs_from_dict,
    export_bridge_capacity_study,
    main,
)
from datacenter_simulator.methods.bridge_capacity import compare_bridge_strategies
from datacenter_simulator.models.bridge_capacity import (
    BridgeEconomics,
    BridgeSite,
    BridgeStrategy,
    BridgeStudyInputs,
    CampusTranche,
)


def small_site(**changes):
    """Two facility MW support exactly one IT MW through a PUE of two."""
    site = BridgeSite(
        name="bridge",
        facility_power_mw=2,
        pue=2,
        cooling_it_mw=3,
        rack_it_mw=3,
        power_ready_month=0,
        retrofit_ready_month=0,
        network_ready_month=0,
        gpu_ready_month=0,
        permits_ready_month=0,
        lease_start_month=0,
        minimum_lease_months=6,
        monthly_lease_usd=10,
        retrofit_usd=20,
        energy_usd_per_kwh=0.1,
        latency_ms=10,
        region_eligible=True,
    )
    return replace(site, **changes)


def small_case(**changes):
    """A 400-hour study with a two-MW campus available halfway through."""
    economics = BridgeEconomics(
        horizon_months=4,
        demand_it_mw=2,
        hardware_it_mw=2,
        contribution_usd_per_it_kwh=1,
        annual_discount_rate=0,
        max_latency_ms=20,
        replica_it_mw=1,
        hours_per_month=100,
        migration_downtime_months=1,
        migration_usd_per_it_kw=7,
    )
    campus = CampusTranche(
        it_capacity_mw=2,
        pue=1,
        ready_month=2,
        monthly_lease_usd=20,
        energy_usd_per_kwh=0.05,
        upfront_usd=30,
    )
    inputs = BridgeStudyInputs(
        economics=economics,
        campus=campus,
        sites=(small_site(),),
        strategies=(
            BridgeStrategy("wait_for_campus", ()),
            BridgeStrategy("one_bridge", ("bridge",)),
        ),
    )
    return replace(inputs, **changes)


def rows(result, strategy="one_bridge"):
    return result.monthly[result.monthly.strategy == strategy].set_index("month")


def summary(result, strategy="one_bridge"):
    return result.comparison.set_index("strategy").loc[strategy]


def test_closed_form_capacity_energy_migration_and_undiscounted_finance():
    result = compare_bridge_strategies(small_case())
    bridge, wait = rows(result), rows(result, "wait_for_campus")
    assert bridge.bridge_it_mw.tolist() == [1, 1, 0, 0]
    assert bridge.campus_it_mw.tolist() == [0, 0, 1, 2]
    assert bridge.hardware_unavailable_it_mw.tolist() == [0, 0, 1, 0]
    assert wait.served_it_mw.tolist() == [0, 0, 2, 2]
    assert bridge.served_it_mwh.sum() == 500
    assert bridge.unserved_it_mw.sum() * 100 == 300
    assert bridge.bridge_energy_mwh.sum() == 400
    assert bridge.campus_energy_mwh.sum() == 300
    assert bridge.facility_energy_mwh.sum() == 700
    assert bridge.energy_cost_usd.sum() == 55_000
    assert bridge.migration_cost_usd.sum() == 7_000
    assert bridge.terminal_obligation_usd.sum() == 20
    assert bridge.upfront_usd.sum() == 50

    # Wait: $400k contribution - $20k energy - $40 lease - $30 upfront.
    # Bridge: $500k contribution - $55k energy - $100 all leases
    #         - $7k migration - $50 upfront = $437,850.
    assert summary(result, "wait_for_campus").npv_usd == 379_930
    case = summary(result)
    assert case.npv_usd == 437_850
    assert case.incremental_npv_usd == 57_920
    assert case.incremental_it_mwh == 100
    assert case.pre_campus_served_it_mwh == 200
    assert case.break_even_contribution_usd_per_it_kwh == pytest.approx(0.4208)
    assert case.upfront_premium_headroom_usd == 57_920
    assert case.maximum_additional_upfront_premium_usd == 57_920


def test_discounted_cashflow_and_terminal_liability_against_hand_sum():
    inputs = small_case()
    rate = 0.12
    inputs = replace(inputs, economics=replace(inputs.economics, annual_discount_rate=rate))
    result = compare_bridge_strategies(inputs)
    # Operating amounts exclude the separately discounted time-0 capital and
    # the two contractual lease payments in months beyond the planning horizon.
    bridge_operating = [79_990, 79_990, 87_970, 189_970]
    expected_bridge = -50 + sum(
        value / (1 + rate) ** ((month + 1) / 12) for month, value in enumerate(bridge_operating)
    )
    expected_tail = 10 / (1 + rate) ** (5 / 12) + 10 / (1 + rate) ** (6 / 12)
    expected_bridge -= expected_tail
    expected_wait = -30 + sum(189_980 / (1 + rate) ** (month / 12) for month in (3, 4))
    assert summary(result).npv_usd == pytest.approx(expected_bridge)
    assert summary(result, "wait_for_campus").npv_usd == pytest.approx(expected_wait)
    assert summary(result).incremental_npv_usd == pytest.approx(expected_bridge - expected_wait)
    assert summary(result).tail_obligation_pv_usd == pytest.approx(expected_tail)
    assert rows(result).terminal_obligation_usd.sum() == pytest.approx(
        expected_tail * (1 + rate) ** (4 / 12)
    )


def test_break_even_contribution_replays_to_zero_incremental_npv():
    inputs = small_case()
    result = compare_bridge_strategies(inputs)
    threshold = summary(result).break_even_contribution_usd_per_it_kwh
    replay = compare_bridge_strategies(
        replace(
            inputs,
            economics=replace(inputs.economics, contribution_usd_per_it_kwh=threshold),
        )
    )
    assert summary(replay).incremental_npv_usd == pytest.approx(0, abs=1e-8)


def test_premium_headroom_is_an_actual_additional_time_zero_cost():
    inputs = small_case()
    premium = summary(compare_bridge_strategies(inputs)).upfront_premium_headroom_usd
    costly_site = replace(inputs.sites[0], retrofit_usd=inputs.sites[0].retrofit_usd + premium)
    result = compare_bridge_strategies(replace(inputs, sites=(costly_site,)))
    assert summary(result).incremental_npv_usd == pytest.approx(0, abs=1e-8)


@pytest.mark.parametrize(
    "field",
    [
        "power_ready_month",
        "retrofit_ready_month",
        "network_ready_month",
        "gpu_ready_month",
        "permits_ready_month",
    ],
)
def test_every_readiness_gate_independently_blocks_early_service(field):
    result = compare_bridge_strategies(small_case(sites=(small_site(**{field: 1}),)))
    assert rows(result).bridge_it_mw.tolist() == [0, 1, 0, 0]
    diagnostics = result.sites[result.sites.strategy == "one_bridge"].iloc[0]
    assert diagnostics.ready_month == 1
    assert diagnostics.served_it_mwh == 100


def test_cooling_and_rack_limits_and_replica_fit_precede_aggregation():
    inputs = small_case()
    # Utility capacity could feed 3 MW IT, but cooling and racks permit only
    # 1.8 MW: a 1-MW replica requires rounding each site's capacity down to 1.
    site = small_site(facility_power_mw=6, cooling_it_mw=1.8, rack_it_mw=2.2)
    result = compare_bridge_strategies(replace(inputs, sites=(site,)))
    assert rows(result).bridge_it_mw.iloc[0] == 1

    # Two sites below the minimum replica size cannot pool their power to form
    # a geographically split inference replica.
    a = small_site(name="A", cooling_it_mw=0.6)
    b = small_site(name="B", rack_it_mw=0.6)
    strategy = BridgeStrategy("one_bridge", ("A", "B"))
    result = compare_bridge_strategies(
        replace(inputs, sites=(a, b), strategies=(inputs.strategies[0], strategy))
    )
    assert rows(result).bridge_it_mw.sum() == 0
    assert summary(result).incremental_npv_usd < 0


@pytest.mark.parametrize("changes", [{"latency_ms": 21}, {"region_eligible": False}])
def test_ineligible_sites_cannot_earn_value_but_keep_contractual_costs(changes):
    result = compare_bridge_strategies(small_case(sites=(small_site(**changes),)))
    assert rows(result).bridge_it_mw.sum() == 0
    assert rows(result).migration_cost_usd.sum() == 0
    case = summary(result)
    assert case.incremental_it_mwh == 0
    assert case.incremental_npv_usd == -80  # $20 retrofit and 6 x $10 lease.
    assert pd.isna(case.break_even_contribution_usd_per_it_kwh)
    diagnostics = result.sites[result.sites.strategy == "one_bridge"].iloc[0]
    assert not diagnostics.eligible
    assert diagnostics.exclusion_reason


def test_equal_latency_limit_is_eligible():
    result = compare_bridge_strategies(small_case(sites=(small_site(latency_ms=20),)))
    assert rows(result).bridge_it_mw.iloc[0] == 1


def test_multiple_sites_never_multiply_demand_or_hardware():
    inputs = small_case()
    sites = (small_site(name="A"), small_site(name="B"), small_site(name="C"))
    inputs = replace(
        inputs,
        sites=sites,
        strategies=(inputs.strategies[0], BridgeStrategy("one_bridge", ("A", "B", "C"))),
        economics=replace(inputs.economics, hardware_it_mw=1),
    )
    result = compare_bridge_strategies(inputs)
    monthly = rows(result)
    assert monthly.served_it_mw.max() == 1
    assert (monthly.bridge_it_mw + monthly.campus_it_mw <= 1).all()
    assert np.allclose(monthly.served_it_mw + monthly.unserved_it_mw, 2)
    assert monthly.bridge_it_mw.tolist() == [1, 1, 0, 0]
    assert monthly.campus_it_mw.tolist() == [0, 0, 0, 1]
    assert monthly.migration_cost_usd.sum() == 7_000
    assert result.sites[result.sites.strategy == "one_bridge"].served_it_mwh.sum() == 200


def test_zero_delay_has_no_bridge_benefit_and_retains_negative_economics():
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(inputs, campus=replace(inputs.campus, ready_month=0))
    )
    assert rows(result).bridge_it_mw.sum() == 0
    assert rows(result).migration_cost_usd.sum() == 0
    case = summary(result)
    assert case.incremental_it_mwh == 0
    assert case.incremental_npv_usd == -80
    assert case.upfront_premium_headroom_usd == -80
    assert case.maximum_additional_upfront_premium_usd == 0
    assert pd.isna(case.break_even_contribution_usd_per_it_kwh)


@pytest.mark.parametrize("field", ["demand_it_mw", "hardware_it_mw"])
def test_zero_demand_or_hardware_never_creates_energy_or_contribution(field):
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(inputs, economics=replace(inputs.economics, **{field: 0}))
    )
    monthly = rows(result)
    assert monthly.served_it_mwh.sum() == 0
    assert monthly.facility_energy_mwh.sum() == 0
    assert monthly.contribution_usd.sum() == 0
    assert monthly.migration_cost_usd.sum() == 0
    assert summary(result).incremental_npv_usd == -80


def test_weak_contribution_produces_a_negative_investment_case():
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(inputs, economics=replace(inputs.economics, contribution_usd_per_it_kwh=0))
    )
    assert summary(result).incremental_npv_usd == -42_080
    assert summary(result).maximum_additional_upfront_premium_usd == 0


def test_campus_beyond_horizon_has_no_service_or_fictitious_migration():
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(inputs, campus=replace(inputs.campus, ready_month=10))
    )
    assert rows(result).bridge_it_mw.tolist() == [1, 1, 1, 1]
    assert rows(result).campus_it_mw.sum() == 0
    assert rows(result).migration_cost_usd.sum() == 0
    assert rows(result, "wait_for_campus").served_it_mwh.sum() == 0
    assert summary(result).incremental_it_mwh == 400
    assert summary(result).tail_obligation_pv_usd == 20


def test_migration_with_zero_downtime_preserves_campus_capacity():
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(inputs, economics=replace(inputs.economics, migration_downtime_months=0))
    )
    assert rows(result).served_it_mw.tolist() == [1, 1, 2, 2]
    assert rows(result).hardware_unavailable_it_mw.sum() == 0
    assert rows(result).migration_cost_usd.sum() == 7_000


def test_migration_only_withholds_previously_deployed_hardware():
    inputs = small_case()
    result = compare_bridge_strategies(replace(inputs, sites=(small_site(gpu_ready_month=2),)))
    assert rows(result).bridge_it_mw.sum() == 0
    assert rows(result).served_it_mw.tolist() == [0, 0, 2, 2]
    assert rows(result).hardware_unavailable_it_mw.sum() == 0
    assert rows(result).migration_cost_usd.sum() == 0


def test_network_and_lease_tail_cannot_be_truncated_by_horizon():
    inputs = small_case(sites=(small_site(monthly_network_usd=3),))
    result = compare_bridge_strategies(inputs)
    assert rows(result).network_cost_usd.sum() == 12
    assert rows(result).terminal_obligation_usd.sum() == 26
    assert summary(result).incremental_npv_usd == 57_902
    diagnostics = result.sites[result.sites.strategy == "one_bridge"].iloc[0]
    assert diagnostics.lease_end_month == 6
    assert diagnostics.tail_lease_usd == 20
    assert diagnostics.tail_network_usd == 6


def test_deployed_hardware_does_not_teleport_to_a_later_ready_priority_site():
    inputs = small_case()
    # A has higher priority but is not ready initially. B receives the only
    # hardware replica at month zero and retains it until the campus transition.
    a = small_site(name="A", power_ready_month=1, pue=1, energy_usd_per_kwh=0)
    b = small_site(name="B", energy_usd_per_kwh=0.1)
    inputs = replace(
        inputs,
        sites=(a, b),
        strategies=(inputs.strategies[0], BridgeStrategy("one_bridge", ("A", "B"))),
        economics=replace(inputs.economics, hardware_it_mw=1),
    )
    result = compare_bridge_strategies(inputs)
    sites = result.sites[result.sites.strategy == "one_bridge"].set_index("site")
    assert sites.loc["A", "served_it_mwh"] == 0
    assert sites.loc["B", "served_it_mwh"] == 200
    assert rows(result).bridge_energy_mwh.tolist() == [200, 200, 0, 0]
    assert rows(result).migration_cost_usd.sum() == 7_000


def test_lease_beginning_after_horizon_is_still_discounted_at_its_payment_dates():
    inputs = small_case(sites=(small_site(lease_start_month=6, minimum_lease_months=2),))
    inputs = replace(inputs, economics=replace(inputs.economics, annual_discount_rate=0.12))
    result = compare_bridge_strategies(inputs)
    expected_tail = 10 / 1.12 ** (7 / 12) + 10 / 1.12 ** (8 / 12)
    assert rows(result).bridge_it_mw.sum() == 0
    assert summary(result).tail_obligation_pv_usd == pytest.approx(expected_tail)
    assert summary(result).incremental_npv_usd == pytest.approx(-20 - expected_tail)
    assert rows(result).lease_cost_usd.sum() == rows(result, "wait_for_campus").lease_cost_usd.sum()


def test_zero_minimum_term_still_pays_rent_through_actual_bridge_use():
    result = compare_bridge_strategies(small_case(sites=(small_site(minimum_lease_months=0),)))
    site = result.sites[result.sites.strategy == "one_bridge"].iloc[0]
    assert site.lease_end_month == 2
    assert summary(result).tail_obligation_pv_usd == 0
    assert summary(result).incremental_npv_usd == 57_960


def test_fractional_replica_remainders_stay_visible_as_unserved_demand():
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(
            inputs,
            economics=replace(inputs.economics, demand_it_mw=1.5, hardware_it_mw=1.5),
        )
    )
    monthly = rows(result)
    assert monthly.served_it_mw.tolist() == [1, 1, 0, 1]
    assert monthly.unserved_it_mw.tolist() == [0.5, 0.5, 1.5, 0.5]
    assert np.allclose(monthly.served_it_mw + monthly.unserved_it_mw, 1.5)


def test_excessive_migration_downtime_does_not_claim_a_positive_energy_break_even():
    inputs = small_case()
    inputs = replace(
        inputs,
        campus=replace(inputs.campus, ready_month=1),
        economics=replace(inputs.economics, migration_downtime_months=3),
    )
    result = compare_bridge_strategies(inputs)
    assert summary(result).incremental_it_mwh == -200
    assert pd.isna(summary(result).break_even_contribution_usd_per_it_kwh)
    assert summary(result).incremental_npv_usd < 0


def test_baseline_only_study_keeps_empty_site_diagnostics_well_formed():
    inputs = small_case()
    result = compare_bridge_strategies(
        replace(inputs, sites=(), strategies=(inputs.strategies[0],))
    )
    assert result.sites.empty
    assert {"strategy", "site", "eligible", "exclusion_reason"}.issubset(result.sites.columns)
    assert len(result.comparison) == 1
    assert summary(result, "wait_for_campus").incremental_npv_usd == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"facility_power_mw": float("nan")},
        {"pue": 0.9},
        {"cooling_it_mw": -1},
        {"rack_it_mw": float("inf")},
        {"monthly_lease_usd": -1},
        {"power_ready_month": 0.5},
        {"network_ready_month": True},
        {"retrofit_usd": -1},
        {"latency_ms": -1},
        {"name": ""},
    ],
)
def test_invalid_site_inputs(changes):
    with pytest.raises(ValueError):
        small_site(**changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"horizon_months": 0},
        {"horizon_months": True},
        {"demand_it_mw": float("nan")},
        {"hardware_it_mw": -1},
        {"annual_discount_rate": -0.1},
        {"hours_per_month": float("inf")},
        {"replica_it_mw": 0},
        {"migration_downtime_months": 0.5},
    ],
)
def test_invalid_economic_inputs(changes):
    with pytest.raises(ValueError):
        replace(small_case().economics, **changes)


def test_duplicate_unknown_sites_and_missing_baseline_are_rejected():
    inputs = small_case()
    for changes in (
        {"sites": (small_site(), small_site())},
        {"strategies": (inputs.strategies[0], BridgeStrategy("bad", ("missing",)))},
        {"strategies": (inputs.strategies[1],)},
        {"strategies": (BridgeStrategy("wait_for_campus", ("bridge",)),)},
        {"strategies": (inputs.strategies[0], inputs.strategies[0])},
    ):
        with pytest.raises(ValueError):
            replace(inputs, **changes)


def reject_network(*args, **kwargs):
    raise AssertionError("the reproducible bridge case must not require network access")


@pytest.fixture(scope="module")
def exported_bridge_case(tmp_path_factory):
    output = tmp_path_factory.mktemp("bridge-export")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", reject_network)
        study = export_bridge_capacity_study(output)
    return output, study


def test_exported_inputs_reproduce_the_same_physical_and_financial_ledgers(exported_bridge_case):
    output, study = exported_bridge_case
    decoded = bridge_inputs_from_dict(json.loads((output / "inputs.json").read_text()))
    assert decoded == study.inputs
    replay = compare_bridge_strategies(decoded)
    pd.testing.assert_frame_equal(replay.comparison, study.comparison)
    pd.testing.assert_frame_equal(replay.monthly, study.monthly)
    pd.testing.assert_frame_equal(replay.sites, study.sites)


def test_sensitivity_anchor_reproduces_the_base_case_on_both_axes(exported_bridge_case):
    _, study = exported_bridge_case
    for axis in ("campus_delay_and_value", "demand"):
        anchor = study.sensitivity[
            (study.sensitivity.axis == axis)
            & (study.sensitivity.campus_ready_month == study.inputs.campus.ready_month)
            & (
                study.sensitivity.contribution_usd_per_it_kwh
                == study.inputs.economics.contribution_usd_per_it_kwh
            )
            & (study.sensitivity.demand_it_mw == study.inputs.economics.demand_it_mw)
        ]
        pd.testing.assert_frame_equal(
            anchor[study.comparison.columns].reset_index(drop=True),
            study.comparison.reset_index(drop=True),
            check_dtype=False,  # Other sensitivity rows legitimately have no service date.
        )


def test_exported_cashflows_reconcile_to_comparison_without_hidden_costs(exported_bridge_case):
    output, study = exported_bridge_case
    monthly = pd.read_csv(output / "monthly.csv")
    comparison = pd.read_csv(output / "comparison.csv").set_index("strategy")
    reconciled = {}
    for strategy, ledger in monthly.groupby("strategy"):
        costs = ledger[
            [
                "energy_cost_usd",
                "lease_cost_usd",
                "network_cost_usd",
                "migration_cost_usd",
                "terminal_obligation_usd",
            ]
        ].sum(axis=1)
        discount = (1 + study.inputs.economics.annual_discount_rate) ** (-(ledger.month + 1) / 12)
        expected = float(((ledger.contribution_usd - costs) * discount).sum())
        expected -= float(ledger.upfront_usd.sum())
        reconciled[strategy] = expected
        assert comparison.loc[strategy, "npv_usd"] == pytest.approx(expected)
        assert np.allclose(
            ledger.served_it_mw + ledger.unserved_it_mw, study.inputs.economics.demand_it_mw
        )
    for strategy, expected in reconciled.items():
        assert comparison.loc[strategy, "incremental_npv_usd"] == pytest.approx(
            expected - reconciled["wait_for_campus"]
        )


def test_delay_thresholds_are_actual_nonnegative_cases(exported_bridge_case):
    _, study = exported_bridge_case
    for row in study.delay_thresholds.itertuples():
        if pd.isna(row.earliest_nonnegative_tested_campus_month):
            continue
        month = int(row.earliest_nonnegative_tested_campus_month)
        assert 0 <= month <= study.inputs.economics.horizon_months
        at_threshold = compare_bridge_strategies(
            replace(study.inputs, campus=replace(study.inputs.campus, ready_month=month))
        )
        case = summary(at_threshold, row.strategy)
        assert case.incremental_npv_usd >= 0
        assert case.incremental_it_mwh > 0
        if month:
            before = compare_bridge_strategies(
                replace(study.inputs, campus=replace(study.inputs.campus, ready_month=month - 1))
            )
            prior = summary(before, row.strategy)
            assert prior.incremental_npv_usd < 0 or prior.incremental_it_mwh <= 0


def test_cli_replays_all_audit_files_offline(exported_bridge_case, tmp_path, monkeypatch):
    original, _ = exported_bridge_case
    replay = tmp_path / "replay"
    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setattr(
        sys,
        "argv",
        ["bridge", "--inputs", str(original / "inputs.json"), "--output", str(replay)],
    )
    main()
    for filename in (
        "inputs.json",
        "manifest.json",
        "sources.json",
        "comparison.csv",
        "monthly.csv",
        "sites.csv",
        "sensitivity.csv",
        "delay_thresholds.csv",
    ):
        assert (replay / filename).read_bytes() == (original / filename).read_bytes()
    html = (replay / "bridge-capacity.html").read_text()
    assert not re.search(r"<script\b[^>]*\bsrc=[\"']https?://", html, flags=re.IGNORECASE)
    assert "Plotly.newPlot" in html


def test_provenance_preserves_unconfirmed_rating_boundary_and_publication_order(
    exported_bridge_case,
):
    output, _ = exported_bridge_case
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["numerical_input_status"] == "synthetic"
    assert (
        manifest["inputs_sha256"]
        == hashlib.sha256((output / "inputs.json").read_bytes()).hexdigest()
    )
    sources = json.loads((output / "sources.json").read_text())
    reviewed = date.fromisoformat(sources["reviewed_on"])
    digest_dates, underlying_dates = [], []
    for source in sources["sources"]:
        assert source["url"].startswith("https://")
        assert source["supports"] and source["qualification"]
        published = date.fromisoformat(source["published_on"])
        assert published <= reviewed
        if source["kind"] == "secondary_news_digest":
            digest_dates.append(published)
            assert "boundary is unspecified" in source["qualification"]
        if source["kind"] == "secondary_reporting":
            underlying_dates.append(published)
    assert digest_dates and underlying_dates
    assert min(underlying_dates) < min(digest_dates)
    assert any(source["kind"] == "primary_company_statement" for source in sources["sources"])


@pytest.mark.parametrize("mutation", ["schema", "boolean_schema", "extra", "typo", "invalid_pue"])
def test_input_decoder_rejects_unrecognized_or_invalid_configuration(
    exported_bridge_case, mutation
):
    output, _ = exported_bridge_case
    data = json.loads((output / "inputs.json").read_text())
    if mutation == "schema":
        data["schema_version"] = 2
    elif mutation == "boolean_schema":
        data["schema_version"] = True
    elif mutation == "extra":
        data["unrecognized_parameter"] = 1
    elif mutation == "typo":
        data["sites"][0]["facilty_power_mw"] = 25
    else:
        data["sites"][0]["pue"] = 0.9
    with pytest.raises((ValueError, TypeError)):
        bridge_inputs_from_dict(data)
