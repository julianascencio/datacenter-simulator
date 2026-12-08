"""Offline, editable nominal/hot/aged battery comparison with provenance exports."""

import argparse
import json
from importlib.resources import files
from pathlib import Path
from typing import Any

import pandas as pd

from datacenter_simulator.methods.battery_envelope import replay_envelope_dispatch
from datacenter_simulator.models.battery_envelope import (
    BatteryEnvelope,
    BatteryLimits,
    BatteryState,
)
from datacenter_simulator.models.performance import Provenance


def load_battery_envelope_study(
    path: str | Path | None = None,
) -> tuple[dict[str, Any], BatteryEnvelope]:
    """Load a packaged synthetic case or an exact exported input document."""
    text = (
        Path(path).read_text(encoding="utf-8")
        if path is not None
        else files("datacenter_simulator")
        .joinpath("data/battery_envelope_demo.json")
        .read_text(encoding="utf-8")
    )
    document = json.loads(text)
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("unsupported battery study input document")
    values = dict(document["envelope"])
    values["temperatures_c"] = tuple(values["temperatures_c"])
    values["state_of_health"] = tuple(values["state_of_health"])
    values["points"] = tuple(
        tuple(BatteryLimits(**point) for point in row) for row in values["points"]
    )
    values["provenance"] = Provenance(**values["provenance"])
    return document, BatteryEnvelope(**values)


def export_battery_envelope_study(
    output: str | Path, *, inputs: str | Path | None = None
) -> pd.DataFrame:
    """Export service shortfall, backup interval, applied limits and evidence."""
    document, envelope = load_battery_envelope_study(inputs)
    parameters = document["profile"]
    dt = float(parameters["dt_hours"])
    demand = parameters["demand_kw"]
    profile = pd.DataFrame(
        {key: parameters[key] for key in ("demand_kw", "generation_kw", "grid_limit_kw")},
        index=pd.date_range(parameters["start"], periods=len(demand), freq=pd.Timedelta(hours=dt)),
    )
    names = [scenario["name"] for scenario in document["scenarios"]]
    if not names or len(set(names)) != len(names):
        raise ValueError("scenario names must be nonempty and unique")
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    records, hourly, evidence = [], [], {}
    for scenario in document["scenarios"]:
        state = BatteryState(
            str(scenario["name"]),
            float(scenario["initial_energy_kwh"]),
            float(scenario["state_of_health"]),
        )
        result = replay_envelope_dispatch(
            profile.assign(temperature_c=float(scenario["temperature_c"])),
            envelope,
            state,
            dt_hours=dt,
        )
        records.append({"scenario": scenario["name"], **result.summary})
        hourly.append(
            result.timeseries.assign(scenario=scenario["name"]).reset_index(names="timestamp")
        )
        evidence[scenario["name"]] = result.provenance
    comparison = pd.DataFrame(records).set_index("scenario")
    comparison.to_csv(destination / "comparison.csv")
    pd.concat(hourly, ignore_index=True).to_csv(destination / "dispatch.csv", index=False)
    (destination / "inputs.json").write_text(
        json.dumps(document, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    (destination / "provenance.json").write_text(
        json.dumps(evidence, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    return comparison


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/battery-envelope"))
    parser.add_argument("--inputs", type=Path)
    args = parser.parse_args(argv)
    print(export_battery_envelope_study(args.output, inputs=args.inputs).to_string())


if __name__ == "__main__":
    main()
