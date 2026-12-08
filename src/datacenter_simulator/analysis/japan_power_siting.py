"""Run and export the Japan power-aware site-selection business case offline."""

import argparse
import json
from dataclasses import replace
from html import escape
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from datacenter_simulator.methods.power_siting import SiteEvaluation, evaluate_power_site
from datacenter_simulator.use_cases.japan_power_siting import (
    PowerSitingCase,
    load_japan_power_siting_case,
)


def evaluate_siting_case(case: PowerSitingCase) -> tuple[pd.DataFrame, list[SiteEvaluation]]:
    """Keep infeasible alternatives visible; compare feasible NPVs to one baseline.

    A positive NPV difference is the extra month-zero site premium that could
    be paid before the alternative falls below the baseline, all else fixed.
    It is not a full-project investment return or an estimate of land value.
    """
    evaluations = [evaluate_power_site(site, case.it_kw, case.economics) for site in case.sites]
    frame = pd.DataFrame([result.summary for result in evaluations]).set_index("site")
    baseline = str(case.document["case"]["baseline"])
    base_result = next(result for result in evaluations if result.site.name == baseline)
    raw_npv = base_result.summary["npv"]
    base_npv = float(raw_npv) if isinstance(raw_npv, (int, float)) else float("nan")
    base_ready = base_result.site.ready_month if base_result.summary["feasible"] else float("nan")
    frame["npv"] = pd.to_numeric(frame["npv"])
    frame["npv_advantage_vs_baseline"] = frame["npv"] - base_npv
    frame["additional_capex_headroom"] = frame["npv_advantage_vs_baseline"].clip(lower=0)
    frame["months_earlier_than_baseline"] = (base_ready - frame["ready_month"]).where(
        frame["feasible"]
    )
    return frame.sort_values(["feasible", "npv"], ascending=[False, False]), evaluations


def siting_sensitivities(case: PowerSitingCase) -> pd.DataFrame:
    """One-variable stresses, with full physical feasibility recalculated each time.

    Connection delay affects non-baseline alternatives, including their upgrade
    dates. Construction and fibre dates remain fixed. These stresses are not a
    probability forecast or evidence of any project's actual delay exposure.
    """
    rows: list[dict[str, Any]] = []
    baseline = case.document["case"]["baseline"]
    stresses = {
        "contribution_multiplier": (0.5, 0.75, 1.0, 1.25, 1.5),
        "electricity_price_multiplier": (0.75, 1.0, 1.25),
        "alternative_connection_delay_months": (0, 6, 12, 24),
    }
    for variable, values in stresses.items():
        for value in values:
            economics = case.economics
            sites = case.sites
            if variable == "contribution_multiplier":
                economics = replace(
                    economics,
                    contribution_per_it_mwh=economics.contribution_per_it_mwh * value,
                )
            elif variable == "electricity_price_multiplier":
                sites = tuple(
                    replace(site, electricity_per_kwh=site.electricity_per_kwh * value)
                    for site in sites
                )
            else:
                sites = tuple(
                    replace(
                        site,
                        connection_ready_month=site.connection_ready_month + int(value),
                        upgrade_month=(
                            site.upgrade_month + int(value)
                            if site.upgrade_month is not None
                            else None
                        ),
                    )
                    if site.name != baseline
                    else site
                    for site in sites
                )
            result, _ = evaluate_siting_case(replace(case, sites=sites, economics=economics))
            for name, row in result.iterrows():
                rows.append(
                    {
                        "variable": variable,
                        "value": value,
                        "site": name,
                        **{str(key): item for key, item in row.items()},
                    }
                )
    return pd.DataFrame(rows)


def _report_figure(
    case: PowerSitingCase, comparison: pd.DataFrame, evaluations: list[SiteEvaluation]
) -> go.Figure:
    currency = case.document["case"]["currency"]
    feasible = comparison[comparison["feasible"]]
    fig = make_subplots(
        rows=2,
        cols=2,
        subplot_titles=(
            "Incremental site NPV",
            "First full operating month",
            "Initial constrained day: demand and imports",
            "Cumulative discounted site cash flow",
        ),
        horizontal_spacing=0.15,
        vertical_spacing=0.24,
    )
    labels = [
        str(name).replace(" connection", "").replace("reinforcement", "upgrade")
        for name in feasible.index
    ]
    fig.add_trace(
        go.Bar(x=labels, y=feasible["npv"] / 1e9, name="Site NPV", marker_color="#287f8e"),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Bar(
            x=labels,
            y=feasible["first_operating_month"],
            name="Opening month",
            marker_color="#d88d45",
        ),
        row=1,
        col=2,
    )
    battery_name = case.document["case"].get("battery_candidate")
    for evaluation in evaluations:
        if evaluation.site.name == battery_name:
            day = evaluation.daily_by_phase["initial"].hourly
            for column, label in (
                ("facility_kw", "Facility demand"),
                ("grid_import_kw", "Grid import"),
            ):
                fig.add_trace(
                    go.Scatter(x=day.index, y=day[column] / 1000, name=label, mode="lines"),
                    row=2,
                    col=1,
                )
            fig.add_trace(
                go.Scatter(
                    x=day.index,
                    y=[evaluation.site.grid_import_limit_kw / 1000] * len(day),
                    name="Import limit",
                    line={"dash": "dash"},
                ),
                row=2,
                col=1,
            )
        if evaluation.summary["feasible"]:
            fig.add_trace(
                go.Scatter(
                    x=evaluation.monthly.index,
                    y=evaluation.monthly["discounted_cashflow"].cumsum() / 1e9,
                    name=evaluation.site.name,
                    mode="lines",
                ),
                row=2,
                col=2,
            )
    fig.update_yaxes(title_text=f"{currency} billion", row=1, col=1)
    fig.update_yaxes(title_text="Month after decision", row=1, col=2)
    fig.update_yaxes(title_text="MW at facility meter", row=2, col=1)
    fig.update_xaxes(title_text="Local scenario hour", row=2, col=1)
    fig.update_yaxes(title_text=f"{currency} billion", row=2, col=2)
    fig.update_xaxes(title_text="Month after decision", row=2, col=2)
    fig.update_layout(
        height=850,
        template="plotly_white",
        showlegend=True,
        legend={"orientation": "h", "y": -0.15},
        margin={"t": 70, "b": 150},
    )
    return fig


def export_japan_power_siting_study(
    output: str | Path, *, inputs: str | Path | None = None
) -> dict[str, Path]:
    """Export editable inputs, transparent CSVs and a self-contained HTML report."""
    case = load_japan_power_siting_case(inputs)
    comparison, evaluations = evaluate_siting_case(case)
    sensitivity = siting_sensitivities(case)
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    names = (
        "inputs.json",
        "comparison.csv",
        "monthly_cashflows.csv",
        "daily_dispatch.csv",
        "sensitivities.csv",
        "summary.json",
        "japan-power-siting.html",
    )
    paths = {name: destination / name for name in names}
    paths["inputs.json"].write_text(json.dumps(case.document, indent=2) + "\n", encoding="utf-8")
    comparison.to_csv(paths["comparison.csv"])
    sensitivity.to_csv(paths["sensitivities.csv"], index=False)
    monthly = pd.concat(
        [result.monthly.assign(site=result.site.name).reset_index() for result in evaluations],
        ignore_index=True,
    )
    monthly.to_csv(paths["monthly_cashflows.csv"], index=False)
    daily = pd.concat(
        [
            day.hourly.assign(site=result.site.name, phase=phase).reset_index()
            for result in evaluations
            for phase, day in result.daily_by_phase.items()
        ],
        ignore_index=True,
    )
    daily.to_csv(paths["daily_dispatch.csv"], index=False)
    feasible = comparison[comparison["feasible"]]
    preferred = str(feasible.index[0]) if not feasible.empty else None
    summary = {
        "case": case.document["case"],
        "highest_incremental_site_npv": preferred,
        "comparison": json.loads(comparison.reset_index().to_json(orient="records")),
    }
    paths["summary.json"].write_text(
        json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    table = comparison[
        [
            "feasible",
            "first_operating_month",
            "initial_unserved_mwh_per_day",
            "npv",
            "npv_advantage_vs_baseline",
        ]
    ].copy()
    table["npv"] /= 1e9
    table["npv_advantage_vs_baseline"] /= 1e9
    table.columns = [
        "Feasible",
        "First operating month",
        "Initial unmet MWh/day",
        "Site NPV (billions)",
        "NPV gain vs baseline (billions)",
    ]
    assumptions = "".join(
        f"<li>{escape(item)}</li>" for item in case.document["case"]["assumptions"]
    )
    sources = "".join(
        f'<li><a href="{escape(source["url"], quote=True)}">{escape(source["title"])}</a>'
        f" ({escape(source['date'])}). {escape(source['role'])}</li>"
        for source in case.document["evidence"]
    )
    chart = _report_figure(case, comparison, evaluations).to_html(
        full_html=False, include_plotlyjs=True
    )
    currency = escape(case.document["case"]["currency"])
    title = escape(case.document["case"]["title"])
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>
body{{font:16px/1.6 system-ui,sans-serif;color:#173042;background:#f4f7f9;margin:0}}
main{{max-width:1180px;margin:auto;padding:28px}}h1{{line-height:1.2}}h2{{margin-top:32px}}
.card{{background:white;padding:22px;border-radius:12px;margin:20px 0;overflow:auto}}
table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{padding:10px;text-align:right;border-bottom:1px solid #dce5eb}}
th:first-child,td:first-child{{text-align:left}}a{{color:#176b83}}.tag{{color:#875218;font-weight:650}}
</style></head><body><main>
<p>ASVA Consulting · Data Center Simulator · {escape(case.document["case"]["as_of"])}</p>
<h1>{title}</h1><p class="tag">Synthetic site assumptions · Currency: {currency}</p>
<p>Which site can serve the complete workload, and how much is earlier access to power worth?</p>
<div class="card"><strong>Highest modeled incremental site NPV:</strong>
{escape(preferred or "No feasible site")}
<p>Compare site choices over the same decision horizon. Common data-centre and compute equipment
capex is excluded. Positive values are not full-project investment returns.</p>
{table.to_html(border=0, float_format=lambda x: f"{x:,.2f}", na_rep="Not eligible")}</div>
<div class="card">{chart}</div>
<h2>Decision and evidence boundaries</h2><p>{escape(case.document["case"]["policy_status"])}.</p>
<p>Infeasible candidates retain their dispatch deficits and receive no operating revenue
or ranked NPV.
For feasible candidates, the NPV gain versus the baseline is also the maximum additional upfront
premium before the modeled advantage disappears. A negative gain requires a discount,
not a premium.</p>
<h2>Replay and inspect</h2><p>Edit inputs.json and rerun with --inputs. The companion comparison,
monthly cashflows, hourly dispatch and sensitivity CSVs expose the arithmetic. Sensitivities vary
commercial contribution, electricity prices and alternative connection delays
one variable at a time.</p>
<h2>Assumptions</h2><ul>{assumptions}</ul><h2>Sources</h2><ul>{sources}</ul>
</main></body></html>"""
    paths["japan-power-siting.html"].write_text(html, encoding="utf-8")
    return paths


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/japan-power-siting"))
    parser.add_argument("--inputs", type=Path, help="Replay an exported, editable inputs.json")
    args = parser.parse_args(argv)
    paths = export_japan_power_siting_study(args.output, inputs=args.inputs)
    print(f"Report: {paths['japan-power-siting.html']}")
    print(f"Comparison: {paths['comparison.csv']}")


if __name__ == "__main__":
    main()
