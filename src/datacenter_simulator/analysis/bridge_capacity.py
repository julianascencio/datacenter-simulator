"""Run and export an auditable inference bridge-capacity business case."""

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass, replace
from html import escape
from pathlib import Path
from typing import Any

import pandas as pd

from datacenter_simulator.methods.bridge_capacity import compare_bridge_strategies
from datacenter_simulator.models.bridge_capacity import (
    BridgeEconomics,
    BridgeSite,
    BridgeStrategy,
    BridgeStudyInputs,
    CampusTranche,
)
from datacenter_simulator.use_cases.bridge_capacity import (
    bridge_capacity_inputs,
    bridge_capacity_sources,
)

LABELS = {
    "wait_for_campus": "Wait for campus",
    "single_25mw_bridge": "One 25 MW facility",
    "three_site_bridge": "Three facilities: 20 + 25 + 30 MW",
}


@dataclass
class BridgeCapacityStudy:
    """Editable inputs and the full physical, financial and sensitivity ledgers."""

    inputs: BridgeStudyInputs
    comparison: pd.DataFrame
    monthly: pd.DataFrame
    sites: pd.DataFrame
    sensitivity: pd.DataFrame
    delay_thresholds: pd.DataFrame


def bridge_inputs_from_dict(data: dict[str, Any]) -> BridgeStudyInputs:
    """Decode the versioned export; reject misspelled or unexpected input fields."""
    expected = {"schema_version", "economics", "campus", "sites", "strategies"}
    if set(data) != expected or type(data["schema_version"]) is not int:
        raise ValueError("inputs must contain schema_version, economics, campus, sites, strategies")
    if data["schema_version"] != 1:
        raise ValueError("unsupported bridge inputs schema_version")
    strategies = []
    for row in data["strategies"]:
        if set(row) != {"name", "site_names"} or not isinstance(row["site_names"], list):
            raise ValueError("each strategy requires name and a list of site_names")
        strategies.append(BridgeStrategy(row["name"], tuple(row["site_names"])))
    return BridgeStudyInputs(
        economics=BridgeEconomics(**data["economics"]),
        campus=CampusTranche(**data["campus"]),
        sites=tuple(BridgeSite(**row) for row in data["sites"]),
        strategies=tuple(strategies),
    )


def bridge_capacity_study(inputs: BridgeStudyInputs | None = None) -> BridgeCapacityStudy:
    """Evaluate fixed portfolios and independent delay/value and demand sensitivities.

    This is a deterministic comparison, not a portfolio optimizer. A discrete
    month-by-month scan records the first tested campus date at which a bridge
    has nonnegative incremental NPV and additional served IT energy. It does not
    assume monotonicity or extrapolate beyond the stated scan interval.
    """
    inputs = inputs or bridge_capacity_inputs()
    result = compare_bridge_strategies(inputs)
    sensitivity: list[pd.DataFrame] = []
    months = sorted({0, 3, 6, 9, 12, 18, 24, 30, 36, 48, inputs.campus.ready_month})
    values = sorted({0.10, 0.25, 0.45, 0.65, 0.85, inputs.economics.contribution_usd_per_it_kwh})
    for month in months:
        for value in values:
            variant = replace(
                inputs,
                campus=replace(inputs.campus, ready_month=month),
                economics=replace(inputs.economics, contribution_usd_per_it_kwh=value),
            )
            rows = compare_bridge_strategies(variant).comparison
            sensitivity.append(
                rows.assign(
                    axis="campus_delay_and_value",
                    campus_ready_month=month,
                    contribution_usd_per_it_kwh=value,
                    demand_it_mw=inputs.economics.demand_it_mw,
                )
            )
    for fraction in (0.0, 0.25, 0.5, 0.75, 1.0, 1.25):
        demand = inputs.economics.demand_it_mw * fraction
        variant = replace(inputs, economics=replace(inputs.economics, demand_it_mw=demand))
        rows = compare_bridge_strategies(variant).comparison
        sensitivity.append(
            rows.assign(
                axis="demand",
                campus_ready_month=inputs.campus.ready_month,
                contribution_usd_per_it_kwh=inputs.economics.contribution_usd_per_it_kwh,
                demand_it_mw=demand,
            )
        )

    scan_to = inputs.economics.horizon_months
    thresholds: dict[str, int | None] = {
        strategy.name: None for strategy in inputs.strategies if strategy.site_names
    }
    for month in range(scan_to + 1):
        variant = replace(inputs, campus=replace(inputs.campus, ready_month=month))
        rows = compare_bridge_strategies(variant).comparison
        eligible = rows[(rows.incremental_npv_usd >= 0) & (rows.incremental_it_mwh > 0)]
        for key in eligible.strategy:
            name = str(key)
            if name in thresholds and thresholds[name] is None:
                thresholds[name] = month
    threshold_table = pd.DataFrame(
        [
            {
                "strategy": name,
                "earliest_nonnegative_tested_campus_month": month,
                "scan_start_month": 0,
                "scan_end_month": scan_to,
                "contribution_usd_per_it_kwh": inputs.economics.contribution_usd_per_it_kwh,
            }
            for name, month in thresholds.items()
        ],
        columns=[
            "strategy",
            "earliest_nonnegative_tested_campus_month",
            "scan_start_month",
            "scan_end_month",
            "contribution_usd_per_it_kwh",
        ],
    )
    return BridgeCapacityStudy(
        inputs,
        result.comparison,
        result.monthly,
        result.sites,
        pd.concat(sensitivity, ignore_index=True),
        threshold_table,
    )


def export_bridge_capacity_study(
    output: str | Path, inputs: BridgeStudyInputs | None = None
) -> BridgeCapacityStudy:
    """Export offline interactive HTML, exact replay inputs, evidence and CSV ledgers."""
    import plotly.graph_objects as go

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    study = bridge_capacity_study(inputs)
    inputs_json = json.dumps({"schema_version": 1, **asdict(study.inputs)}, indent=2) + "\n"
    (output / "inputs.json").write_text(inputs_json, encoding="utf-8")
    sources = bridge_capacity_sources()
    (output / "sources.json").write_text(json.dumps(sources, indent=2) + "\n", encoding="utf-8")
    for name in ("comparison", "monthly", "sites", "sensitivity", "delay_thresholds"):
        getattr(study, name).to_csv(output / f"{name}.csv", index=False)
    manifest = {
        "case": "inference_bridge_capacity",
        "schema_version": 1,
        "inputs_sha256": hashlib.sha256(inputs_json.encode("utf-8")).hexdigest(),
        "numerical_input_status": "synthetic",
        "currency_basis": "constant illustrative USD; no inflation, tax or financing model",
        "month_hours": study.inputs.economics.hours_per_month,
        "clock": "month 0 is the decision date; months are equal-length model periods",
        "scope": "same demand and compute hardware cap, same later leased campus tranche",
        "source_ledger": "sources.json",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    charts = []
    figure = go.Figure()
    for key, rows in study.monthly.groupby("strategy", sort=False):
        name = str(key)
        figure.add_scatter(
            x=rows.month,
            y=rows.served_it_mw,
            name=LABELS.get(str(name), str(name)),
            mode="lines",
            line_shape="hv",
        )
    figure.add_hline(
        y=study.inputs.economics.demand_it_mw,
        line_dash="dash",
        annotation_text="Inference demand",
    )
    figure.update_layout(
        title="Served inference capacity, including migration downtime",
        xaxis_title="Month from decision",
        yaxis_title="Served IT power [MW]",
    )
    charts.append(figure)

    baseline = study.monthly[study.monthly.strategy == "wait_for_campus"].set_index("month")
    figure = go.Figure()
    for key, rows in study.monthly.groupby("strategy", sort=False):
        name = str(key)
        if name == "wait_for_campus":
            continue
        rows = rows.set_index("month")
        initial = -float(rows.upfront_usd.sum() - baseline.upfront_usd.sum())
        cumulative = (rows.discounted_cashflow_usd - baseline.discounted_cashflow_usd).cumsum()
        figure.add_scatter(
            x=[0, *(rows.index + 1)],
            y=[initial / 1e6, *((cumulative + initial) / 1e6)],
            name=LABELS.get(str(name), str(name)),
            mode="lines",
        )
    figure.add_hline(y=0, line_dash="dash")
    figure.update_layout(
        title="Incremental discounted cash flow versus waiting",
        xaxis_title="Month from decision",
        yaxis_title="Cumulative difference [USD million]",
    )
    charts.append(figure)

    for strategy in study.inputs.strategies:
        if not strategy.site_names:
            continue
        rows = study.sensitivity[
            (study.sensitivity.strategy == strategy.name)
            & (study.sensitivity.axis == "campus_delay_and_value")
        ]
        matrix = (
            rows.pivot(
                index="contribution_usd_per_it_kwh",
                columns="campus_ready_month",
                values="incremental_npv_usd",
            )
            / 1e6
        )
        figure = go.Figure(
            go.Heatmap(
                x=matrix.columns,
                y=matrix.index,
                z=matrix.to_numpy(),
                colorscale="RdBu",
                zmid=0,
                colorbar={"title": "USD M"},
                hovertemplate="Campus month %{x}<br>Contribution %{y:.2f} USD/IT kWh"
                "<br>Incremental NPV %{z:.2f} USD M<extra></extra>",
            )
        )
        figure.update_layout(
            title=f"{escape(LABELS.get(strategy.name, strategy.name))}: delay/value sensitivity",
            xaxis_title="Campus ready month",
            yaxis_title="Contribution [USD / served IT kWh]",
        )
        charts.append(figure)

    figure = go.Figure()
    for key, rows in study.sensitivity[study.sensitivity.axis == "demand"].groupby("strategy"):
        name = str(key)
        if name == "wait_for_campus":
            continue
        figure.add_scatter(
            x=rows.demand_it_mw,
            y=rows.incremental_npv_usd / 1e6,
            name=LABELS.get(str(name), str(name)),
            mode="lines+markers",
        )
    figure.add_hline(y=0, line_dash="dash")
    figure.update_layout(
        title="Committed leases remain costly when demand is low",
        xaxis_title="Inference demand [MW IT]",
        yaxis_title="Incremental NPV [USD million]",
    )
    charts.append(figure)

    plots = []
    for index, figure in enumerate(charts):
        figure.update_layout(
            template="plotly_white",
            autosize=True,
            height=440,
            margin={"l": 65, "r": 25, "t": 90, "b": 105},
            title_font_size=15,
            legend={"orientation": "h", "y": -0.22},
        )
        plots.append(
            figure.to_html(
                full_html=False, include_plotlyjs=index == 0, config={"responsive": True}
            )
        )

    comparison = study.comparison[
        [
            "strategy",
            "first_service_month",
            "pre_campus_served_it_mwh",
            "incremental_it_mwh",
            "incremental_npv_usd",
            "break_even_contribution_usd_per_it_kwh",
            "tail_obligation_pv_usd",
        ]
    ].copy()
    comparison["strategy"] = comparison.strategy.map(lambda x: LABELS.get(x, x))
    comparison["incremental_npv_usd"] /= 1e6
    comparison["tail_obligation_pv_usd"] /= 1e6
    comparison = comparison.rename(
        columns={
            "strategy": "Strategy",
            "first_service_month": "First service month",
            "pre_campus_served_it_mwh": "Pre-campus IT MWh",
            "incremental_it_mwh": "Additional IT MWh",
            "incremental_npv_usd": "Incremental NPV [USD M]",
            "break_even_contribution_usd_per_it_kwh": "Break-even contribution [USD/IT kWh]",
            "tail_obligation_pv_usd": "Post-horizon obligations, PV [USD M]",
        }
    )
    table = comparison.to_html(index=False, float_format=lambda x: f"{x:,.3f}", na_rep="—")
    site_table = study.sites.to_html(index=False, float_format=lambda x: f"{x:,.3f}")
    threshold_table = study.delay_thresholds.to_html(index=False, na_rep="No crossing in scan")
    source_links = "".join(
        f'<li><a href="{escape(row["url"], quote=True)}">{escape(row["publisher"])} — '
        f"{escape(row['published_on'])}</a>: {escape(row['supports'])} "
        f"{escape(row['qualification'])}</li>"
        for row in sources["sources"]
    )
    downloads = [
        "inputs.json",
        "comparison.csv",
        "monthly.csv",
        "sites.csv",
        "sensitivity.csv",
        "delay_thresholds.csv",
        "sources.json",
        "manifest.json",
    ]
    links = " · ".join(f'<a href="{name}">{name}</a>' for name in downloads)
    p = study.inputs.economics
    title = "Inference bridge capacity"
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f2f5f8;color:#182a3a;font:16px system-ui}}
main{{max-width:1180px;margin:auto;padding:24px}}h1{{font-size:clamp(28px,5vw,46px)}}
section{{background:#fff;margin:22px 0;padding:22px;border-radius:12px;min-width:0}}
p,li{{line-height:1.6}}li{{margin:10px 0}}a{{color:#126681}}
.tag{{display:inline-block;background:#dcebed;padding:6px 12px;border-radius:20px}}
.scroll{{overflow-x:auto}}table{{border-collapse:collapse;font-size:13px}}
th,td{{padding:10px;text-align:left;border-bottom:1px solid #dfe5eb}}
.downloads,code{{overflow-wrap:anywhere}}.plotly-graph-div{{width:100%}}
@media(max-width:600px){{main{{padding:12px}}section{{padding:12px}}}}
</style></head><body><main><span class="tag">Synthetic decision case · December 2026</span>
<h1>{title}</h1><p>Lease smaller powered facilities now, then migrate to the same later campus
tranche. Evaluate earlier service against retrofit, rent, energy and transition costs.</p>
<section><h2>The decision and its boundaries</h2>
<p>Same {p.demand_it_mw:g} MW IT demand, {p.hardware_it_mw:g} MW IT hardware budget and
{p.horizon_months}-month horizon in every strategy. The later campus tranche provides
{study.inputs.campus.it_capacity_mw:g} MW IT from month {study.inputs.campus.ready_month}.
The model evaluates independently deployable inference replicas, each requiring
{p.replica_it_mw:g} MW IT. Site MW ratings are assumed facility import limits.</p>
<p><strong>Every numerical input is illustrative.</strong> The December 3 Digest article
recaps September reporting about potential transactions. The news does not provide signed
leases, site power boundaries or economics. It does not forecast either company's results.</p>
<p>Contribution is an assumed {p.contribution_usd_per_it_kwh:g} USD per served IT kWh
after service-linked non-facility costs and before separately modeled facility costs.
It is a user-supplied service cash-value proxy, not gross revenue or full-project investment NPV.
Months use {p.hours_per_month:g} hours; the annual discount rate is {p.annual_discount_rate:.1%}.
The wait alternative assumes no interim cloud fallback.</p></section>
<section><h2>Comparison</h2><div class="scroll">{table}</div>
<p>Additional IT MWh include migration losses. A negative incremental NPV remains visible.
Break-even contribution is undefined where the bridge adds no discounted served IT energy.
Post-horizon obligations include minimum-term lease and network payments still due after the
planning horizon. Lease costs after migration within the horizon remain in monthly cash flows.</p>
{plots[0]}{plots[1]}</section>
<section><h2>When does a bridge become worthwhile?</h2>
<p>Costs, physical site limits and contract lengths stay fixed while campus readiness,
contribution or demand changes. The delay scan tests integer campus months from 0 to
{p.horizon_months}; the reported crossing is the first nonnegative tested result with
additional service, not a guarantee of later profitability.</p>
<div class="scroll">{threshold_table}</div>{"".join(plots[2:])}</section>
<section><h2>Site feasibility and contractual obligations</h2>
<p>Readiness is the latest power, retrofit, network, GPU, permit and lease-start date.
IT capacity is limited by import/PUE, cooling, racks and whole-replica fit.
GPU readiness applies to each bridge deployment; the common hardware pool is assumed
available when the campus opens, except units in transit.
Latency or region exclusions block service but do not erase already committed costs.
One fixed site order allocates the shared hardware budget; this is not a portfolio optimizer.</p>
<div class="scroll">{site_table}</div></section>
<section><h2>Replay and audit</h2><p class="downloads">{links}</p>
<p>Edit inputs.json and run <code>python -m datacenter_simulator.analysis.bridge_capacity
--inputs inputs.json --output outputs/bridge-replay</code>. All charts run offline.</p>
<p>Constant PUE and monthly loads do not validate transient electrical or thermal performance,
availability, failure recovery, tokens per second or training-cluster connectivity.
Fixed compute capital is assumed identical and cancels in this incremental facility comparison.
Differences in idle commitments, hardware procurement timing or refresh, and taxes, financing or
variable demand, require a fuller commercial model.</p></section>
<section><h2>Evidence</h2><ul>{source_links}</ul></section>
</main></body></html>"""
    (output / "bridge-capacity.html").write_text(html, encoding="utf-8")
    return study


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/bridge-capacity"))
    parser.add_argument("--inputs", type=Path, help="Versioned exported inputs.json to replay")
    args = parser.parse_args()
    inputs = (
        bridge_inputs_from_dict(json.loads(args.inputs.read_text(encoding="utf-8")))
        if args.inputs
        else None
    )
    study = export_bridge_capacity_study(args.output, inputs)
    print(
        study.comparison[
            [
                "strategy",
                "incremental_it_mwh",
                "incremental_npv_usd",
                "break_even_contribution_usd_per_it_kwh",
            ]
        ].to_string(index=False)
    )
    print(f"Report: {args.output / 'bridge-capacity.html'}")


if __name__ == "__main__":
    main()
