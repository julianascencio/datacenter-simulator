"""Offline synthetic fault-circuit comparison and exact input replay."""

import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pandas as pd

from datacenter_simulator.methods.dc_fault import DCFaultResult, simulate_dc_fault
from datacenter_simulator.models.dc_fault import (
    DCFaultCircuit,
    FaultCapacitorBranch,
    FaultControlledSource,
)


def reference_fault_circuit() -> DCFaultCircuit:
    """All component values are synthetic; no particular 800 V product is implied."""
    return DCFaultCircuit(
        (
            FaultCapacitorBranch(
                "upstream",
                "upstream_of_breaker",
                0.01,
                800,
                0.05,
                50e-6,
                disconnect_after_s=0.0015,
                absorbing_clamp=True,
            ),
            FaultCapacitorBranch("rack", "downstream_of_breaker", 0.002, 800, 0.1),
        ),
        (FaultControlledSource("pcs", 800, 0.1, 4000, 500, 0.0005, 0.0015, 500),),
        0.04,
        "Original synthetic DC circuit; ideal absorbing clamp and terminal source characteristic",
    )


def fault_study(output: str | Path, inputs: str | Path | None = None) -> dict[str, DCFaultResult]:
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if inputs:
        raw: dict[str, Any] = json.loads(Path(inputs).read_text())
        if raw.get("schema_version") != 1:
            raise ValueError("unsupported DC fault replay schema")
        item = raw["circuit"]
        circuit = DCFaultCircuit(
            tuple(FaultCapacitorBranch(**c) for c in item["capacitors"]),
            tuple(FaultControlledSource(**s) for s in item["sources"]),
            item["fault_resistance_ohm"],
            item["provenance"],
        )
        scenarios = {"replay": circuit}
        settings = raw["settings"]
    else:
        circuit = reference_fault_circuit()
        scenarios = {
            "delayed_limit": circuit,
            "immediate_limit": replace(
                circuit, sources=tuple(replace(s, current_limit_delay_s=0) for s in circuit.sources)
            ),
        }
        settings = {"duration_s": 0.003, "report_step_s": 0.00005, "max_step_s": 0.00005}
    results = {}
    summaries = []
    for name, circuit in scenarios.items():
        result = simulate_dc_fault(circuit, **settings)
        result.timeseries.to_csv(output / f"{name}-trace.csv", index=False)
        result.events.to_csv(output / f"{name}-events.csv", index=False)
        payload = {"schema_version": 1, "circuit": asdict(circuit), "settings": settings}
        (output / f"{name}-inputs.json").write_text(
            json.dumps(payload, indent=2, allow_nan=False) + "\n"
        )
        (output / f"{name}-summary.json").write_text(
            json.dumps(result.summary, indent=2, allow_nan=False) + "\n"
        )
        summaries.append(
            {
                "case": name,
                **{k: v for k, v in result.summary.items() if isinstance(v, (str, float, int))},
            }
        )
        results[name] = result
    pd.DataFrame(summaries).to_csv(output / "comparison.csv", index=False)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/dc-fault"))
    parser.add_argument("--inputs", type=Path)
    args = parser.parse_args()
    results = fault_study(args.output, args.inputs)
    print(json.dumps({name: result.summary for name, result in results.items()}, indent=2))


if __name__ == "__main__":
    main()
