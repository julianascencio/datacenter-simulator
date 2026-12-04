"""Run an offline campaign and export boundary residuals and evidence manifests."""

import argparse
import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from datacenter_simulator.connectors.measurement_validation import read_campaign, write_campaign
from datacenter_simulator.methods.measurement_validation import (
    assess_response,
    calibrate_boundary,
    validate_campaign,
)
from datacenter_simulator.use_cases.measurement_validation import (
    synthetic_campaign,
    synthetic_response,
)


def measurement_study(
    output: str | Path, campaign: str | Path | None = None, *, calibration_point: str | None = None
) -> dict[str, Any]:
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    run, traces, predictions = read_campaign(campaign) if campaign else synthetic_campaign()
    write_campaign(output / "inputs", run, traces, predictions)
    raw = validate_campaign(run, traces, predictions)
    raw.to_csv(output / "paired-energy.csv", index=False)
    point = calibration_point if campaign else "facility"
    calibrated = None
    if point is not None:
        artifact = calibrate_boundary(run, raw, point)
        (output / "calibration.json").write_text(json.dumps(asdict(artifact), indent=2) + "\n")
        calibrated = validate_campaign(run, traces, predictions, calibration=artifact)
        calibrated.to_csv(output / "held-out-validation.csv", index=False)
    summary: dict[str, Any] = {
        "run_id": run.id,
        "rows": len(raw),
        "assessed": int((raw.status == "assessed").sum()),
        "insufficient_evidence": int((raw.status == "insufficient_evidence").sum()),
        "calibration_point": point,
        "evidence_kind": sorted({p.evidence_kind for p in run.points}),
        "source": "Imported campaign" if campaign else "Original synthetic fixture",
        "limits": "Same-boundary energy comparison; declared uncertainty bounds; no certification",
    }
    if not campaign:
        criteria, trace = synthetic_response()
        trace.samples.to_csv(output / "response.csv", index=False)
        (output / "response-inputs.json").write_text(
            json.dumps({"criteria": asdict(criteria), "capture": asdict(trace.capture)}, indent=2)
            + "\n"
        )
        summary["response"] = assess_response(criteria, trace)
        trace.capture = replace(trace.capture, bandwidth_hz=1)
        summary["insufficient_bandwidth_response"] = assess_response(criteria, trace)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    return {"raw": raw, "calibrated": calibrated, "summary": summary}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("outputs/measurement-validation"))
    parser.add_argument("--campaign", type=Path)
    parser.add_argument("--calibration-point")
    args = parser.parse_args()
    result = measurement_study(args.output, args.campaign, calibration_point=args.calibration_point)
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
