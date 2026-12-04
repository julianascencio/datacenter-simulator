"""Offline connection, equivalent-work and shared battery-reserve comparisons."""

import argparse
import json
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from datacenter_simulator.methods.battery_reservations import (
    compile_battery_reservations,
    replay_reserved_activation,
)
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.methods.flexible_connection import (
    FlexibleConnectionResult,
    evaluate_flexible_connection,
)
from datacenter_simulator.methods.optimization import optimize_dispatch
from datacenter_simulator.models.battery_envelope import BatteryLimits
from datacenter_simulator.models.flexible_connection import (
    BatteryCommitment,
    ConnectionEvent,
    FlexibleConnection,
    FlexibleJob,
    WorkMode,
)
from datacenter_simulator.models.performance import Provenance


@dataclass
class FlexibleConnectionStudy:
    document: dict[str, Any]
    profiles: pd.DataFrame
    jobs: tuple[FlexibleJob, ...]
    contract: FlexibleConnection
    battery: Battery
    commitments: tuple[BatteryCommitment, ...]
    asset_id: str
    pue: float
    dt_hours: float
    auxiliary_kw: float
    throughput_cost_per_kwh: float


def load_flexible_connection_study(path: str | Path | None = None) -> FlexibleConnectionStudy:
    """Import exact, evidence-qualified terms and profiles, including offline assumptions.

    Every connection, work mode, operating point and trace carries Provenance.
    An EDI source may replace the synthetic document when its terms/units and
    timestamps satisfy this interface; an issue URL alone is not operating data.
    """
    text = (
        Path(path).read_text(encoding="utf-8")
        if path is not None
        else files("datacenter_simulator")
        .joinpath("data/flexible_connection_demo.json")
        .read_text(encoding="utf-8")
    )
    document = json.loads(text)
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("unsupported flexible-connection input document")
    trace = document["profile"]
    Provenance(**trace["provenance"])
    dt = float(trace["dt_hours"])
    profile = pd.DataFrame(
        {
            key: trace[key]
            for key in ("base_it_kw", "facility_auxiliary_kw", "generation_kw", "import_price")
        },
        index=pd.date_range(
            trace["start"], periods=len(trace["base_it_kw"]), freq=pd.Timedelta(hours=dt)
        ),
    )
    terms = dict(document["connection"])
    terms["provenance"] = Provenance(**terms["provenance"])
    terms["events"] = tuple(ConnectionEvent(**row) for row in terms["events"])
    jobs = []
    for row in document["jobs"]:
        values = dict(row)
        values["modes"] = tuple(
            WorkMode(**{**mode, "provenance": Provenance(**mode["provenance"])})
            for mode in values["modes"]
        )
        jobs.append(FlexibleJob(**values))
    asset = document["battery"]
    Provenance(**asset["provenance"])
    limits = BatteryLimits(**asset["limits"])
    battery = limits.battery(
        minimum_soc=float(asset["minimum_soc"]),
        maximum_soc=float(asset["maximum_soc"]),
        initial_soc=float(asset["initial_soc"]),
    )
    commitments = tuple(
        BatteryCommitment(**{**row, "provenance": Provenance(**row["provenance"])})
        for row in document["commitments"]
    )
    return FlexibleConnectionStudy(
        document,
        profile,
        tuple(jobs),
        FlexibleConnection(**terms),
        battery,
        commitments,
        str(asset["asset_id"]),
        float(document["pue"]),
        dt,
        limits.auxiliary_kw,
        float(document["throughput_cost_per_kwh"]),
    )


def _evaluate(
    study: FlexibleConnectionStudy,
    variant: Literal["firm", "workload", "bess", "combined"],
    *,
    jobs: tuple[FlexibleJob, ...] | None = None,
    contract: FlexibleConnection | None = None,
) -> FlexibleConnectionResult:
    return evaluate_flexible_connection(
        study.profiles,
        study.jobs if jobs is None else jobs,
        study.contract if contract is None else contract,
        study.battery,
        variant=variant,
        commitments=study.commitments,
        asset_id=study.asset_id,
        pue=study.pue,
        dt_hours=study.dt_hours,
        battery_auxiliary_kw=study.auxiliary_kw,
        throughput_cost_per_kwh=study.throughput_cost_per_kwh,
    )


def _backup_stress(
    study: FlexibleConnectionStudy, plan: FlexibleConnectionResult, destination: Path
) -> dict[str, Any]:
    """Separate critical-service stress, followed by capped actual-inventory recharge."""
    scenario = study.document.get("backup_stress")
    if scenario is None or not plan.summary["feasible"]:
        return {
            "status": "not_assessed",
            "reason": "no requested stress or feasible combined schedule",
        }
    start = int(scenario["start_slot"])
    if not 0 <= start < len(study.profiles):
        raise ValueError("backup stress must start in the supplied schedule")
    initial = (
        study.battery.capacity_kwh * study.battery.initial_soc
        if start == 0
        else float(plan.timeseries.battery_energy_kwh.iloc[start - 1])
    )
    activated, services = replay_reserved_activation(
        plan.ledger,
        scenario["commitment_id"],
        scenario["target_kw"],
        start_slot=start,
        initial_energy_kwh=initial,
        dt_hours=study.dt_hours,
    )
    activated.to_csv(destination / "backup_activation.csv", index_label="timestamp")
    services.to_csv(destination / "backup_services.csv")
    end = start + len(activated)
    if end >= len(study.profiles):
        raise ValueError("backup stress needs an explicit post-event recovery horizon")
    item = next(value for value in plan.ledger.commitments if value.id == scenario["commitment_id"])
    held = tuple(
        value
        for value in study.commitments
        if value.id in plan.ledger.accepted_ids
        and value.id != item.id
        and not (item.exclusive_group and value.exclusive_group == item.exclusive_group)
    )
    assert isinstance(study.profiles.index, pd.DatetimeIndex)
    remaining = compile_battery_reservations(
        study.profiles.index,
        study.battery,
        held,
        asset_id=study.asset_id,
        dt_hours=study.dt_hours,
        auxiliary_kw=study.auxiliary_kw,
    )
    profiles = plan.timeseries.iloc[end:][["demand_kw", "generation_kw", "grid_limit_kw"]].copy()
    profiles["import_price"] = study.profiles.import_price.iloc[end:]
    result: dict[str, Any] = {
        "status": "activated",
        "scope": scenario["note"],
        "actual_pre_event_energy_kwh": initial,
        "post_event_energy_kwh": float(activated.energy_end_kwh.iloc[-1]),
        "delivered_service_kwh": float(activated.delivered_kw.clip(lower=0).sum() * study.dt_hours),
        "unserved_service_kwh": float(activated.unserved_service_kw.sum() * study.dt_hours),
        "unserved_auxiliary_kwh": float(activated.unserved_auxiliary_kw.sum() * study.dt_hours),
        "activation_delivery_status": str(
            services.loc[scenario["commitment_id"], "delivery_status"]
        ),
    }
    try:
        recovery = optimize_dispatch(
            profiles,
            study.battery,
            dt_hours=study.dt_hours,
            initial_energy_kwh=result["post_event_energy_kwh"],
            terminal_soc_exact=True,
            require_served=True,
            throughput_cost_per_kwh=study.throughput_cost_per_kwh,
            storage_bounds=remaining.bounds.iloc[end:],
        )
    except ValueError as error:
        result.update(recovery_feasible=False, recovery_reason=str(error), reserve_restored=False)
        return result
    frame = recovery.timeseries
    frame["grid_limit_kw"] = profiles.grid_limit_kw
    frame["baseline_grid_kw"] = plan.timeseries.baseline_grid_kw.iloc[end:]
    frame["rebound_kw"] = (frame.grid_import_kw - frame.baseline_grid_kw).clip(lower=0)
    frame.to_csv(destination / "backup_recovery.csv", index_label="timestamp")
    final = float(frame.battery_energy_kwh.iloc[-1])
    target_bounds = plan.ledger.bounds.iloc[-1]
    result.update(
        recovery_feasible=True,
        terminal_energy_kwh=final,
        reserve_restored=bool(
            target_bounds.minimum_energy_kwh - 1e-8
            <= final
            <= target_bounds.maximum_energy_kwh + 1e-8
        ),
        recovery_import_kwh=float(frame.grid_import_kw.sum() * study.dt_hours),
        recovery_rebound_kwh=float(frame.rebound_kw.sum() * study.dt_hours),
        peak_recovery_import_kw=float(frame.grid_import_kw.max()),
    )
    return result


def export_flexible_connection_study(
    output: str | Path, *, inputs: str | Path | None = None
) -> pd.DataFrame:
    """Export four service-equivalent variants, explicit infeasibility and sensitivities."""
    study = load_flexible_connection_study(inputs)
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    results: dict[str, FlexibleConnectionResult] = {}
    variants: tuple[Literal["firm", "workload", "bess", "combined"], ...] = (
        "firm",
        "workload",
        "bess",
        "combined",
    )
    for variant in variants:
        results[variant] = _evaluate(study, variant)
    results["inflexible_without_bess"] = _evaluate(
        study, "workload", jobs=tuple(replace(job, flexible=False) for job in study.jobs)
    )
    for name, result in results.items():
        records.append({"case": name, **result.summary})
        result.timeseries.to_csv(destination / f"{name}_dispatch.csv", index_label="timestamp")
        result.jobs.to_csv(destination / f"{name}_jobs.csv", index=False)
        result.events.to_csv(destination / f"{name}_events.csv", index=False)
        result.ledger.services.to_csv(destination / f"{name}_reservations.csv")
        result.ledger.bounds.to_csv(
            destination / f"{name}_storage_bounds.csv", index_label="timestamp"
        )
    comparison = pd.DataFrame(records).set_index("case")
    comparison.to_csv(destination / "comparison.csv")
    sensitivities = []
    assumptions = study.document.get("sensitivity", {})
    if assumptions and len(study.contract.events) != 1:
        raise ValueError("the offline duration sensitivity requires exactly one declared event")
    for duration in assumptions.get("event_duration_hours", []):
        slots = float(duration) / study.dt_hours
        if not slots.is_integer() or slots <= 0:
            raise ValueError("duration sensitivities must span positive whole intervals")
        original = study.contract.events[0]
        end = original.start_slot + int(slots)
        event = replace(
            original,
            end_slot=end,
            import_limit_kw=float(assumptions["duration_import_limit_kw"]),
            requested_reduction_kw=0,
            recovery_end_slot=len(study.profiles) if end < len(study.profiles) else None,
            recovery_import_limit_kw=original.recovery_import_limit_kw
            if end < len(study.profiles)
            else None,
        )
        for flexible in assumptions["workload_flexible"]:
            for available in assumptions["bess_available"]:
                if type(flexible) is not bool or type(available) is not bool:
                    raise ValueError(
                        "availability and workload sensitivities must be explicit booleans"
                    )
                response = _evaluate(
                    study,
                    "combined" if available else "workload",
                    jobs=tuple(replace(job, flexible=flexible) for job in study.jobs),
                    contract=replace(study.contract, events=(event,)),
                )
                sensitivities.append(
                    {
                        "event_duration_hours": duration,
                        "workload_flexible": flexible,
                        "bess_available": available,
                        **response.summary,
                    }
                )
    pd.DataFrame(sensitivities).to_csv(destination / "sensitivities.csv", index=False)
    stress = _backup_stress(study, results["combined"], destination)
    for name, document in (
        ("inputs.json", study.document),
        (
            "results.json",
            {"comparison": records, "sensitivities": sensitivities, "backup_stress": stress},
        ),
        (
            "provenance.json",
            {
                "sources": study.document["sources"],
                "profile": study.document["profile"]["provenance"],
                "connection": study.document["connection"]["provenance"],
                "battery": study.document["battery"]["provenance"],
                "work_modes": [
                    mode["provenance"] for job in study.document["jobs"] for mode in job["modes"]
                ],
                "commitments": [item["provenance"] for item in study.document["commitments"]],
                "baseline": (
                    "Earliest available first-mode, common quality, no BESS; no export; "
                    "full-horizon useful work and exact terminal SOC"
                ),
                "interpretation": (
                    "Input assumptions, not utility approval, tariff qualification, "
                    "thermal dynamics or outage SLA"
                ),
            },
        ),
    ):
        (destination / name).write_text(
            json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
    return comparison


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/flexible-connection"))
    parser.add_argument("--inputs", type=Path)
    args = parser.parse_args(argv)
    print(export_flexible_connection_study(args.output, inputs=args.inputs).to_string())


if __name__ == "__main__":
    main()
