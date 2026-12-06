"""Synthetic fixtures test evidence handling; they are not RTX 4090 results."""

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from datacenter_simulator.workstation_benchmark.validation import (
    freeze_model,
    validate_results,
)


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def window(start, index, role, energy=3000, tasks=100):
    return {
        "window_id": f"{role}-{index}",
        "case_id": "digits-128",
        "role": role,
        "repeat": index,
        "start_utc": start.isoformat(),
        "end_utc": (start + timedelta(seconds=30)).isoformat(),
        "duration_s": 30,
        "completed_tasks": tasks,
        "completed_tokens": 0,
        "status": "complete",
        "energy_j": energy,
        "energy_method": "counter",
        "quality_passed": True,
        "boundary_query_uncertainty_s": 0.001,
    }


@pytest.fixture
def evidence(tmp_path):
    base = datetime.now(UTC) - timedelta(minutes=5)
    provenance = {
        "gpu_uuid": "GPU-synthetic-fixture",
        "source_sha256": "a" * 64,
        "nvml_capture_identity": {
            "device_hash": "test-device",
            "firmware_hash": "test-fw",
            "control_hash": "test-control",
        },
        "host_clock_uncertainty_s": 0.01,
        "operating_conditions": "Synthetic deterministic test fixture only",
    }
    calibration = {
        "schema_version": 1,
        "evidence_kind": "synthetic",
        "campaign_id": "calibration-fixture",
        "plan_sha256": "b" * 64,
        "configuration_sha256": "c" * 64,
        "workload_sha256": "d" * 64,
        "quality_sha256": "e" * 64,
        "topology_sha256": "f" * 64,
        "provenance": provenance,
        "windows": [
            window(base, 0, "calibration"),
            window(base + timedelta(seconds=60), 1, "calibration", 3300),
        ],
    }
    calibration_path = write(tmp_path / "calibration.json", calibration)
    model_path = tmp_path / "model.json"
    model = freeze_model(calibration_path, model_path)
    after_freeze = datetime.fromisoformat(model["frozen_at_utc"]) + timedelta(seconds=10)
    validation = copy.deepcopy(calibration)
    validation.update(
        campaign_id="validation-fixture",
        calibration_model_sha256=digest(model_path),
        windows=[
            window(after_freeze, 0, "validation", 3465),
            window(after_freeze + timedelta(seconds=60), 1, "validation", 3465),
        ],
    )
    validation_path = write(tmp_path / "validation.json", validation)
    return calibration_path, model_path, validation_path, validation


def meter(tmp_path, validation, boundary="gpu_board", interpretation="point_power"):
    stamps = [w[key] for w in validation["windows"] for key in ("start_utc", "end_utc")]
    rows = {"timestamp": stamps, "power_kw": [0.1] * len(stamps)}
    if interpretation == "interval_average":
        rows = {
            "timestamp": [w["start_utc"] for w in validation["windows"]],
            "duration_s": [30, 30],
            "power_kw": [0.1, 0.1],
        }
    if interpretation == "energy_counter":
        rows = {
            "timestamp": stamps,
            "energy_kwh": [5, 5 + 3000 / 3.6e6, 5 + 6000 / 3.6e6, 5 + 9000 / 3.6e6],
        }
    csv = tmp_path / "meter.csv"
    pd.DataFrame(rows).to_csv(csv, index=False)
    metadata = {
        "schema_version": 1,
        "evidence_kind": "synthetic",
        "independent_of_nvml": True,
        "meter_model": "Synthetic meter",
        "meter_serial": "TEST-ONLY",
        "calibration_reference": "Analytical fixture; not a calibration certificate",
        "calibration_date": "2020-01-01",
        "calibration_valid_until": "2099-12-31",
        "metrology_scope": "Synthetic all-rail GPU input"
        if boundary == "gpu_board"
        else "Workstation",
        "uncertainty_basis": "Synthetic 1% test bound",
        "clock_alignment": "Synthetic common clock",
        "measurement_scope_description": "Synthetic fixture",
        "raw_sha256": digest(csv),
        "file": csv.name,
        "capture": {
            "point_id": "independent",
            "interpretation": interpretation,
            "max_gap_s": 31,
            "clock_uncertainty_s": 0.002,
            "device_hash": "synthetic-device",
            "firmware_hash": "synthetic-firmware",
            "control_hash": "synthetic-control",
            "bandwidth_hz": None,
            "relative_uncertainty": 0.01,
            "absolute_uncertainty_kw": 0,
            "boundary": boundary,
            "scope_id": "GPU-synthetic-fixture" if boundary == "gpu_board" else "workstation-test",
        },
    }
    path = write(tmp_path / "meter.json", metadata)
    return path, metadata


def test_frozen_calibration_uses_only_training_tasks_and_heldout_residuals(evidence, tmp_path):
    _, model_path, validation_path, _ = evidence
    model = json.loads(model_path.read_text())
    assert model["cases"]["digits-128"]["j_per_task"] == pytest.approx(31.5)
    result = validate_results(validation_path, model_path, tmp_path / "report")
    assert result["internal_nvml"]["assessed"] == 2
    assert result["internal_nvml"]["mean_relative_error"] == pytest.approx(-1 / 11)
    assert result["independent_validation"] == "not_supplied"
    frame = pd.read_csv(tmp_path / "report" / "nvml-held-out.csv")
    assert frame.measured_j_per_task.tolist() == pytest.approx([34.65, 34.65])
    assert frame.uncertainty_kwh.isna().all()
    assert frame.comparison_kind.str.startswith("internal_nvml").all()


def test_heldout_case_statistics_describe_repeat_variability(evidence, tmp_path):
    _, model, validation_path, payload = evidence
    payload["windows"][0]["energy_j"] = 3000
    payload["windows"][1]["energy_j"] = 3600
    write(validation_path, payload)
    result = validate_results(validation_path, model, tmp_path / "report")
    case = result["cases"]["digits-128"]
    assert case["n"] == 2
    assert case["mean_measured_j_per_task"] == pytest.approx(33)
    assert case["stdev_measured_j_per_task"] == pytest.approx(18**0.5)
    assert case["min_measured_j_per_task"] == pytest.approx(30)
    assert case["max_measured_j_per_task"] == pytest.approx(36)
    assert case["frozen_predicted_j_per_task"] == pytest.approx(31.5)
    assert "not meter uncertainty" in result["repeat_variability_note"]
    csv = pd.read_csv(tmp_path / "report" / "case-summary.csv")
    assert csv.case_id.tolist() == ["digits-128"]
    assert csv.n.tolist() == [2]


@pytest.mark.parametrize("rate", [0, -1, True, 100])
def test_model_cannot_use_different_rates_for_internal_and_independent_validation(
    evidence, tmp_path, rate
):
    _, model, validation_path, payload = evidence
    artifact = json.loads(model.read_text())
    artifact["cases"]["digits-128"]["j_per_task"] = rate
    write(model, artifact)
    # Even binding acquisition to this edited model cannot create two meanings.
    payload["calibration_model_sha256"] = digest(model)
    write(validation_path, payload)
    with pytest.raises(ValueError, match="positive and finite|calibration gain"):
        validate_results(validation_path, model, tmp_path / "invalid")


def test_freeze_is_immutable_and_rejects_validation_data(evidence, tmp_path):
    calibration, model, validation, _ = evidence
    before = model.read_bytes()
    with pytest.raises(FileExistsError):
        freeze_model(calibration, model)
    assert model.read_bytes() == before
    with pytest.raises(ValueError, match="calibration-only"):
        freeze_model(validation, tmp_path / "leaked-model.json")


@pytest.mark.parametrize("failure", ["failed", "quality", "empty", "nan", "repeat"])
def test_incomplete_or_reused_calibration_cannot_silently_change_denominator(
    evidence, tmp_path, failure
):
    calibration, _, _, _ = evidence
    payload = json.loads(calibration.read_text())
    first = payload["windows"][0]
    if failure == "failed":
        first["status"] = "failed"
    elif failure == "quality":
        first["quality_passed"] = False
    elif failure == "empty":
        first["completed_tasks"] = 0
    elif failure == "nan":
        first["energy_j"] = float("nan")
    elif failure == "repeat":
        payload["windows"][1]["repeat"] = 0
    write(calibration, payload)
    with pytest.raises(ValueError):
        freeze_model(calibration, tmp_path / "invalid-model.json")


@pytest.mark.parametrize(
    "field", ["configuration_sha256", "quality_sha256", "plan_sha256", "source"]
)
def test_changed_configuration_or_source_cannot_reuse_calibration(evidence, tmp_path, field):
    _, model, validation_path, payload = evidence
    if field == "source":
        payload["provenance"]["source_sha256"] = "0" * 64
    else:
        payload[field] = "0" * 64
    write(validation_path, payload)
    with pytest.raises(ValueError, match="identity changed"):
        validate_results(validation_path, model, tmp_path / "invalid")


def test_modified_model_is_not_the_model_used_by_acquisition(evidence, tmp_path):
    _, model, validation, _ = evidence
    model.write_text(model.read_text() + "\n")
    with pytest.raises(ValueError, match="not bound"):
        validate_results(validation, model, tmp_path / "invalid")


@pytest.mark.parametrize("leak", ["id", "before_freeze", "cross_case_overlap"])
def test_heldout_time_and_identity_leakage_is_rejected(evidence, tmp_path, leak):
    calibration, model, validation_path, payload = evidence
    if leak == "id":
        payload["windows"][0]["window_id"] = "calibration-0"
    elif leak == "before_freeze":
        old = json.loads(calibration.read_text())["windows"][0]
        payload["windows"][0].update(start_utc=old["start_utc"], end_utc=old["end_utc"])
    else:
        payload["windows"][1].update(
            start_utc=payload["windows"][0]["start_utc"], end_utc=payload["windows"][0]["end_utc"]
        )
    write(validation_path, payload)
    with pytest.raises(ValueError, match="reuses|after the model|overlap"):
        validate_results(validation_path, model, tmp_path / "invalid")


def test_failed_validation_is_preserved_as_insufficient(evidence, tmp_path):
    _, model, validation_path, payload = evidence
    payload["windows"][0].update(status="failed", completed_tasks=0, energy_j=None)
    write(validation_path, payload)
    result = validate_results(validation_path, model, tmp_path / "report")
    assert result["internal_nvml"]["assessed"] == 1
    assert result["internal_nvml"]["insufficient_evidence"] == 1
    frame = pd.read_csv(tmp_path / "report" / "nvml-held-out.csv")
    assert frame.loc[frame.status == "insufficient_evidence", "measured_j_per_task"].isna().all()


@pytest.mark.parametrize("interpretation", ["point_power", "interval_average", "energy_counter"])
def test_independent_board_meter_compares_same_scope_with_pr60(evidence, tmp_path, interpretation):
    _, model, validation_path, payload = evidence
    meter_path, _ = meter(tmp_path, payload, interpretation=interpretation)
    result = validate_results(validation_path, model, tmp_path / "report", meter_path)
    assert result["independent_meter"]["assessed"] == 2
    frame = pd.read_csv(tmp_path / "report" / "independent-meter.csv")
    assert frame.measured_j_per_task.tolist() == pytest.approx([30, 30])
    assert frame.predicted_j_per_task.tolist() == pytest.approx([31.5, 31.5])
    assert (frame.uncertainty_kwh > 0).all()
    assert frame.relative_error.tolist() == pytest.approx([0.05, 0.05])


def test_ac_meter_reports_ac_j_per_task_without_relabelling_board_prediction(evidence, tmp_path):
    _, model, validation_path, payload = evidence
    meter_path, _ = meter(tmp_path, payload, boundary="server_ac")
    result = validate_results(validation_path, model, tmp_path / "report", meter_path)
    assert "different_boundary" in result["independent_validation"]
    frame = pd.read_csv(tmp_path / "report" / "independent-meter.csv")
    assert frame.measured_j_per_task.tolist() == pytest.approx([30, 30])
    assert frame.predicted_j_per_task.isna().all()


@pytest.mark.parametrize("defect", ["scope", "independence", "digest", "uncertainty", "expired"])
def test_meter_provenance_and_boundary_must_be_real_and_consistent(evidence, tmp_path, defect):
    _, model, validation_path, payload = evidence
    meter_path, metadata = meter(tmp_path, payload)
    if defect == "scope":
        metadata["capture"]["scope_id"] = "another-gpu"
    elif defect == "independence":
        metadata["independent_of_nvml"] = False
    elif defect == "digest":
        metadata["raw_sha256"] = "0" * 64
    elif defect == "uncertainty":
        metadata["capture"]["relative_uncertainty"] = None
    elif defect == "expired":
        metadata["calibration_valid_until"] = "2020-12-31"
    write(meter_path, metadata)
    with pytest.raises(ValueError):
        validate_results(validation_path, model, tmp_path / "invalid", meter_path)


@pytest.mark.parametrize("missing", ["host_clock", "query_clock", "gap", "clip"])
def test_insufficient_external_capture_is_not_a_validated_zero(evidence, tmp_path, missing):
    _, model, validation_path, payload = evidence
    interpretation = "interval_average" if missing == "clip" else "point_power"
    meter_path, metadata = meter(tmp_path, payload, interpretation=interpretation)
    if missing == "host_clock":
        payload["provenance"]["host_clock_uncertainty_s"] = None
    elif missing == "query_clock":
        payload["windows"][0]["boundary_query_uncertainty_s"] = None
    elif missing == "gap":
        metadata["capture"]["max_gap_s"] = 1
    elif missing == "clip":
        csv = tmp_path / "meter.csv"
        frame = pd.read_csv(csv)
        frame["duration_s"] = 31
        frame.to_csv(csv, index=False)
        metadata["raw_sha256"] = digest(csv)
    write(validation_path, payload)
    write(meter_path, metadata)
    result = validate_results(validation_path, model, tmp_path / "report", meter_path)
    assert result["independent_meter"]["assessed"] == 0
    assert result["independent_meter"]["insufficient_evidence"] == 2
    assert result["independent_validation"] == "insufficient_evidence"


def measured_contract_fixture(tmp_path):
    """Inject fake collector records into the real measured-artifact contract.

    All values here are analytical test inputs. This test never contacts NVML
    or exports test data as workstation measurements.
    """
    from datacenter_simulator.connectors.gpu import GPUTrace
    from datacenter_simulator.workstation_benchmark.plan import digest as plan_digest
    from datacenter_simulator.workstation_benchmark.plan import make_plan

    plan = make_plan(repeats=2, calibration_repeats=2)
    write(tmp_path / "plan.json", plan)
    rows = []
    base = datetime.now(UTC) - timedelta(minutes=5)
    for index, specification in enumerate(plan["phases"]["calibration"]):
        case = next(c for c in plan["cases"] if c["case_id"] == specification["case_id"])
        start = base + timedelta(seconds=index * 40)
        frame = pd.DataFrame(
            {
                "timestamp": [(start + timedelta(seconds=t)).isoformat() for t in range(31)],
                "elapsed_s": list(range(31)),
                "energy_j": [100 * t for t in range(31)],
                "power_w": [100] * 31,
            }
        )
        metadata = {
            "schema_version": 1,
            "kind": "measured",
            "boundary": "gpu_board",
            "source": "Synthetic unit-test injection; not a hardware result",
            "configuration": {"fixture": True},
            "software_versions": {"fixture": "1"},
            "identity": {"uuid": "GPU-synthetic-fixture"},
        }
        csv = tmp_path / (specification["window_id"] + ".csv")
        GPUTrace(frame, metadata).write_csv(csv)
        row = window(start, specification["repeat"], "calibration", tasks=case["batch_size"] * 2)
        row.update(
            **specification,
            batch_size=case["batch_size"],
            workload_kind=case["workload_kind"],
            attempted_tasks=row["completed_tasks"],
            failed_tasks=0,
            energy_method="nvml_energy_counter",
            trace_file=csv.name,
            trace_sha256=digest(csv),
            trace_metadata_sha256=digest(csv.with_suffix(".metadata.json")),
        )
        write(csv.with_suffix(".json"), row)
        rows.append(row)
    payload = {
        "schema_version": 1,
        "evidence_kind": "measured",
        "campaign_id": "unit-test-injection",
        "status": "complete",
        "plan_sha256": plan_digest(plan),
        "configuration_sha256": "c" * 64,
        "workload_sha256": "d" * 64,
        "quality_sha256": "e" * 64,
        "topology_sha256": "f" * 64,
        "provenance": {
            "source_sha256": "a" * 64,
            "gpu_uuid": "GPU-synthetic-fixture",
            "nvml_capture_identity": {
                "device_hash": "test",
                "firmware_hash": "test",
                "control_hash": "test",
            },
        },
        "windows": rows,
    }
    return write(tmp_path / "results.json", payload), payload


@pytest.mark.parametrize("defect", [None, "subset", "raw", "summary", "tasks", "phase_failed"])
def test_measured_contract_recomputes_raw_energy_and_requires_complete_plan(tmp_path, defect):
    path, payload = measured_contract_fixture(tmp_path)
    first = payload["windows"][0]
    if defect == "subset":
        payload["windows"].pop()
    elif defect == "raw":
        csv = tmp_path / first["trace_file"]
        csv.write_text(csv.read_text() + "\n")
    elif defect == "summary":
        first["energy_j"] = 9999
        write(tmp_path / (first["window_id"] + ".json"), first)
    elif defect == "tasks":
        first["attempted_tasks"] += 1
    elif defect == "phase_failed":
        payload["status"] = "failed"
    write(path, payload)
    if defect is None:
        model = freeze_model(path, tmp_path / "model.json")
        assert len(model["cases"]) == 2
        assert model["cases"]["digits-b128"]["j_per_task"] == pytest.approx(3000 / 256)
    else:
        with pytest.raises(ValueError):
            freeze_model(path, tmp_path / "model.json")
