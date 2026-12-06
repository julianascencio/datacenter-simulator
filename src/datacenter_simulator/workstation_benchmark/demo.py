"""Analytical fixture showing the workflow, explicitly not workstation results."""

import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from datacenter_simulator.workstation_benchmark.plan import digest, file_sha256, write_json
from datacenter_simulator.workstation_benchmark.validation import freeze_model, validate_results


def offline_demo(output: str | Path) -> dict[str, Any]:
    """Two invented cases with 3 training/5 held-out repeats and a known 5% shift."""
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=False)
    start = datetime.now(UTC) - timedelta(hours=1)
    common: dict[str, Any] = {
        "schema_version": 1,
        "evidence_kind": "synthetic",
        "status": "complete",
        "plan_sha256": digest("synthetic-design-v1"),
        "configuration_sha256": digest("synthetic-config-v1"),
        "workload_sha256": digest("analytical-fixture-not-a-workload"),
        "quality_sha256": digest("synthetic-exact-completions"),
        "topology_sha256": digest("synthetic-gpu-boundary"),
        "provenance": {
            "gpu_uuid": "GPU-SYNTHETIC-NOT-A-DEVICE",
            "source_sha256": digest("demo-fixture-v1"),
            "operating_conditions": "Invented analytical fixture; never measured on an RTX 4090",
            "nvml_capture_identity": {
                "device_hash": digest("synthetic-device"),
                "firmware_hash": digest("synthetic-fw"),
                "control_hash": digest("synthetic-control"),
            },
        },
    }

    def windows(role: str, origin: datetime) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for case, base in (("synthetic-A", 20.0), ("synthetic-B", 12.0)):
            factors = (0.98, 1.0, 1.02) if role == "calibration" else (1.03, 1.04, 1.05, 1.06, 1.07)
            for repeat, factor in enumerate(factors, start=1):
                stamp = origin + timedelta(seconds=60 * len(result))
                tasks = 100
                energy = base * factor * tasks
                result.append(
                    {
                        "window_id": f"{role}-{case}-{repeat}",
                        "case_id": case,
                        "role": role,
                        "repeat": repeat,
                        "start_utc": stamp.isoformat(),
                        "end_utc": (stamp + timedelta(seconds=30)).isoformat(),
                        "duration_s": 30.0,
                        "completed_tasks": tasks,
                        "completed_tokens": 0,
                        "status": "complete",
                        "quality_passed": True,
                        "energy_j": energy,
                        "j_per_task": energy / tasks,
                        "energy_method": "synthetic-analytical-fixture",
                        "evidence_kind": "synthetic",
                    }
                )
        return result

    calibration: dict[str, Any] = {
        **copy.deepcopy(common),
        "campaign_id": "synthetic-calibration",
        "windows": windows("calibration", start),
    }
    calibration_path = write_json(directory / "calibration-results.json", calibration)
    model_path = directory / "calibration-model.json"
    model = freeze_model(calibration_path, model_path)
    origin = datetime.fromisoformat(model["frozen_at_utc"]) + timedelta(seconds=60)
    validation: dict[str, Any] = {
        **copy.deepcopy(common),
        "campaign_id": "synthetic-validation",
        "calibration_model_sha256": file_sha256(model_path),
        "windows": windows("validation", origin),
    }
    validation_path = write_json(directory / "validation-results.json", validation)
    summary = validate_results(validation_path, model_path, directory / "report")
    summary["disclaimer"] = (
        "SYNTHETIC VERIFICATION ONLY: no Windows, CUDA, NVML or meter measurements"
    )
    write_json(directory / "demo-summary.json", summary)
    return {
        "windows": calibration["windows"] + validation["windows"],
        "summary": summary,
        "model": model,
        "report": str(directory / "report"),
    }
