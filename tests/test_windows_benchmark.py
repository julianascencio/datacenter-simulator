"""CPU-only protocol/failure tests; fake telemetry is never hardware evidence."""

import json
import math
import subprocess
import sys
import time
from types import SimpleNamespace

import pandas as pd
import pytest

from datacenter_simulator.connectors.gpu import GPUTrace
from datacenter_simulator.workstation_benchmark.demo import offline_demo
from datacenter_simulator.workstation_benchmark.plan import (
    digest,
    file_sha256,
    make_plan,
    model_manifest,
    read_plan,
    write_json,
)
from datacenter_simulator.workstation_benchmark.runner import (
    _gpu_identity,
    measure_window,
    preflight,
    run_phase,
    summarize_energy,
)


def trace(*, counters=(0, 100, 200), power=(100, 100, 100), times=(0, 1, 2)):
    origin = pd.Timestamp("2026-01-01T00:00:00Z")
    return GPUTrace(
        pd.DataFrame(
            {
                "timestamp": [origin + pd.Timedelta(seconds=t) for t in times],
                "elapsed_s": times,
                "energy_j": counters,
                "power_w": power,
            }
        ),
        {
            "schema_version": 1,
            "kind": "synthetic",
            "boundary": "gpu_board",
            "source": "analytical test fixture",
            "configuration": {"synthetic": True},
            "software_versions": {"fixture": "1"},
        },
    )


def test_counter_and_uniform_fallback_integrate_analytical_energy():
    counter = summarize_energy(trace(power=(999, 999, 999)), max_gap_s=1)
    assert counter["energy_j"] == 200
    assert counter["energy_method"] == "nvml_energy_counter"
    assert counter["independent_meter"] is False
    fallback = summarize_energy(trace(counters=(None, None, None)), max_gap_s=1)
    assert fallback["energy_j"] == pytest.approx(200)
    assert fallback["energy_method"] == "nvml_averaged_power_trapezoid_estimate"


@pytest.mark.parametrize(
    "counters,power,times,match",
    [
        ((0, 100, 2), (100, 100, 100), (0, 1, 2), "reset"),
        ((0, None, 200), (100, 100, 100), (0, 1, 2), "intermittently"),
        ((None, None, None), (100, None, 100), (0, 1, 2), "missing"),
        ((0, 100, 200), (100, 100, 100), (0, 1, 3), "gap"),
        ((0, 0, 0), (100, 100, 100), (0, 1, 2), "nonpositive"),
    ],
)
def test_bad_energy_evidence_is_never_zero_filled(counters, power, times, match):
    with pytest.raises(ValueError, match=match):
        summarize_energy(trace(counters=counters, power=power, times=times), max_gap_s=1)


def test_plan_has_fixed_disjoint_randomized_repeat_blocks(tmp_path):
    plan = make_plan()
    assert plan == make_plan()
    assert len(plan["phases"]["calibration"]) == 6
    assert len(plan["phases"]["validation"]) == 10
    training = {w["window_id"] for w in plan["phases"]["calibration"]}
    heldout = {w["window_id"] for w in plan["phases"]["validation"]}
    assert training.isdisjoint(heldout)
    for role, records in plan["phases"].items():
        for repeat in {w["repeat"] for w in records}:
            assert {w["case_id"] for w in records if w["repeat"] == repeat} == {
                "digits-b128",
                "digits-b450",
            }
        assert all(w["role"] == role for w in records)
    path = write_json(tmp_path / "plan.json", plan)
    assert read_plan(path) == plan
    plan["phases"]["validation"][0]["role"] = "calibration"
    write_json(path, plan)
    with pytest.raises(ValueError, match="protocol"):
        read_plan(path)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"repeats": 1},
        {"repeats": True},
        {"calibration_repeats": 1},
        {"min_window_s": math.nan},
        {"min_window_s": 0.1},
        {"seed": -1},
    ],
)
def test_plan_rejects_nonfinite_or_inadequate_experiment(kwargs):
    with pytest.raises(ValueError):
        make_plan(**kwargs)


def test_model_bytes_and_manifest_are_verified_before_plan(tmp_path):
    artifact = tmp_path / "weights.safetensors"
    artifact.write_bytes(b"SYNTHETIC TEST; not model weights")
    files = {artifact.name: file_sha256(artifact)}
    record = {
        "schema_version": 1,
        "model_id": "synthetic-fixture",
        "revision": "a" * 40,
        "files": files,
        "artifacts_sha256": digest(files),
    }
    write_json(tmp_path / "model-manifest.json", record)
    plan = make_plan("llm", model=tmp_path)
    assert [(c["batch_size"], c["input_tokens"], c["new_tokens"]) for c in plan["cases"]] == [
        (1, 128, 32),
        (2, 128, 32),
        (1, 512, 64),
    ]
    artifact.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        model_manifest(tmp_path)


class FakeCollector:
    def __init__(self):
        self.origin = time.perf_counter()
        self.utc_origin = pd.Timestamp.now(tz="UTC")
        self.metadata = {
            "schema_version": 1,
            "kind": "synthetic",
            "boundary": "gpu_board",
            "source": "fake analytical collector; no hardware",
            "configuration": {"power_limit_w": 450},
            "software_versions": {"fixture": "1"},
        }

    def sample(self):
        seconds = time.perf_counter() - self.origin
        return {
            "elapsed_s": seconds,
            "timestamp": self.utc_origin + pd.Timedelta(seconds=seconds),
            "energy_j": 100 * seconds,
            "power_w": 100,
            "power_limit_w": 450,
            "query_duration_s": 0.0001,
        }


class FakeWorkload:
    def __init__(self, fail_at=None, exception=False):
        self.calls = 0
        self.synchronized = 0
        self.fail_at = fail_at
        self.exception = exception

    def step(self, identity):
        self.calls += 1
        time.sleep(0.003)
        if self.calls == self.fail_at and self.exception:
            raise RuntimeError("synthetic OOM")
        return 2, 0, self.calls != self.fail_at

    def synchronize(self):
        self.synchronized += 1


def measured_fixture(tmp_path, workload):
    plan = {
        "cases": [{"case_id": "fixture", "workload_kind": "digits", "batch_size": 2}],
        "warmup_s": 0.002,
        "poll_interval_s": 0.004,
        "max_gap_s": 1,
        "min_window_s": 0.02,
        "max_window_s": 2,
        "max_batches_per_window": 1000,
    }
    spec = {
        "window_id": "synthetic-window",
        "case_id": "fixture",
        "role": "calibration",
        "repeat": 1,
    }
    return measure_window(FakeCollector(), workload, spec, plan, tmp_path)


def test_window_counts_only_completed_work_and_excludes_warmup(tmp_path):
    workload = FakeWorkload()
    result = measured_fixture(tmp_path, workload)
    assert result["status"] == "complete", result["failure"]
    assert result["completed_tasks"] == (workload.calls - 1) * 2
    assert result["attempted_tasks"] == result["completed_tasks"]
    assert result["energy_j"] == pytest.approx(result["duration_s"] * 100)
    assert result["j_per_task"] == result["energy_j"] / result["completed_tasks"]
    assert result["j_per_token"] is None
    assert result["boundary_query_uncertainty_s"] == pytest.approx(0.0002)
    assert workload.synchronized >= 3
    assert file_sha256(tmp_path / result["trace_file"]) == result["trace_sha256"]
    assert (
        json.loads((tmp_path / "synthetic-window.metadata.json").read_text())["kind"] == "synthetic"
    )


@pytest.mark.parametrize("exception", [False, True])
def test_failed_task_preserves_trace_and_does_not_inflate_denominator(tmp_path, exception):
    workload = FakeWorkload(fail_at=3, exception=exception)
    result = measured_fixture(tmp_path, workload)
    assert result["status"] == "failed"
    assert result["completed_tasks"] == 2
    assert result["attempted_tasks"] == 4
    assert result["failed_tasks"] == 2
    assert result["j_per_task"] is None
    assert result["energy_j"] is None
    assert (tmp_path / result["trace_file"]).is_file()
    assert (tmp_path / "synthetic-window.json").is_file()


def test_device_mismatch_fails_before_attribution():
    props = SimpleNamespace(uuid="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    torch = SimpleNamespace(cuda=SimpleNamespace(get_device_properties=lambda index: props))
    collector = SimpleNamespace(
        metadata={"identity": {"uuid": "GPU-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}}
    )
    with pytest.raises(RuntimeError, match="UUID mismatch"):
        _gpu_identity(collector, torch, 0)


def test_failed_preflight_writes_explicit_failure_without_simulating_gpu(tmp_path, monkeypatch):
    def no_cuda(*args, **kwargs):
        raise RuntimeError("CUDA unavailable test fixture")

    monkeypatch.setattr("datacenter_simulator.workstation_benchmark.runner._torch", no_cuda)
    path = tmp_path / "preflight.json"
    with pytest.raises(RuntimeError, match="CUDA unavailable"):
        preflight(path)
    result = json.loads(path.read_text())
    assert result["status"] == "failed"
    assert "sample" not in result


def test_validation_requires_frozen_artifact_before_touching_hardware(tmp_path):
    with pytest.raises(ValueError, match="requires"):
        run_phase(tmp_path / "missing.json", tmp_path / "output", "validation")
    assert not (tmp_path / "output").exists()


def test_offline_demo_has_known_fit_and_no_independent_validation(tmp_path):
    result = offline_demo(tmp_path / "synthetic")
    assert result["model"]["cases"]["synthetic-A"]["j_per_task"] == pytest.approx(20)
    assert result["summary"]["evidence_kind"] == "synthetic"
    assert result["summary"]["internal_nvml"]["assessed"] == 10
    assert result["summary"]["independent_validation"] == "not_supplied"
    assert all(w["evidence_kind"] == "synthetic" for w in result["windows"])


def test_offline_import_never_loads_cuda_nvml_or_transformers():
    command = (
        "import sys; from datacenter_simulator.workstation_benchmark.demo import offline_demo; "
        "assert not any(x in sys.modules for x in ('torch','pynvml','transformers'))"
    )
    subprocess.run([sys.executable, "-c", command], check=True)
