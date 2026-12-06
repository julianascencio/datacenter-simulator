"""Read-only NVML collection around synchronized, repeated CUDA inference."""

import importlib
import json
import math
import os
import platform
import statistics
import subprocess
import threading
import time
from importlib.metadata import distributions
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd

from datacenter_simulator.connectors.gpu import GPUTrace, NVMLCollector
from datacenter_simulator.gpu_benchmark import matching_gpu_uuid
from datacenter_simulator.workstation_benchmark.plan import (
    BASE_PR60_COMMIT,
    digest,
    file_sha256,
    now_utc,
    read_plan,
    source_identity,
    write_json,
)
from datacenter_simulator.workstation_benchmark.workloads import ControlledWorkload


def _environment() -> dict[str, Any]:
    versions = {str(d.metadata["Name"]): d.version for d in distributions() if d.metadata["Name"]}
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "packages": dict(sorted(versions.items())),
        "cpu_count": os.cpu_count(),
        "cpu_description": platform.processor() or None,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "cublas_workspace_config": os.environ.get("CUBLAS_WORKSPACE_CONFIG"),
        "python_hash_seed": os.environ.get("PYTHONHASHSEED"),
    }


def _git_provenance() -> dict[str, Any]:
    cwd = Path(__file__).resolve().parents[3]
    result: dict[str, Any] = {}
    for key, arguments in (
        ("commit", ["rev-parse", "HEAD"]),
        ("status", ["status", "--porcelain", "--untracked-files=no"]),
    ):
        try:
            run = subprocess.run(
                ["git", "-C", str(cwd), *arguments],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            result[key] = run.stdout.strip() if run.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            result[key] = None
    result["base_pr60_commit"] = BASE_PR60_COMMIT
    result["source_sha256"] = source_identity()
    return result


def _torch(cuda_device: int, seed: int = 1729) -> Any:
    # This must precede CUDA initialization, including a torch import by a caller.
    if os.environ.get("CUBLAS_WORKSPACE_CONFIG") not in (None, ":4096:8"):
        raise RuntimeError("use CUBLAS_WORKSPACE_CONFIG=:4096:8 for this fixed protocol")
    os.environ["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
    torch: Any = importlib.import_module("torch")
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable: install the pinned CUDA wheel and an NVIDIA driver")
    if cuda_device < 0 or cuda_device >= torch.cuda.device_count():
        raise ValueError("CUDA device index is out of range")
    torch.cuda.set_device(cuda_device)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)
    torch.use_deterministic_algorithms(True)
    torch.backends.cudnn.benchmark = False
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    return torch


def _gpu_identity(collector: NVMLCollector, torch: Any, cuda_device: int) -> dict[str, Any]:
    props = torch.cuda.get_device_properties(cuda_device)
    physical = collector.metadata["identity"]
    if not matching_gpu_uuid(getattr(props, "uuid", None), physical.get("uuid")):
        raise RuntimeError(
            "CUDA/NVML UUID mismatch or UUID unavailable; refuse unverified attribution"
        )
    if "4090" not in str(physical.get("gpu_model", "")):
        raise RuntimeError("this kit requires the selected physical RTX 4090")
    if props.total_memory < 20 * 1024**3:
        raise RuntimeError("selected GPU has less than 20 GiB; check device identity")
    mig = physical.get("mig_mode")
    if mig is not None and mig[0] != 0:
        raise RuntimeError("MIG attribution is not supported")
    extras: dict[str, Any] = {}
    for name, api in (
        ("driver_model", "nvmlDeviceGetDriverModel"),
        ("pstate", "nvmlDeviceGetPerformanceState"),
        ("power_limit_constraints_mw", "nvmlDeviceGetPowerManagementLimitConstraints"),
        ("throttle_reasons", "nvmlDeviceGetCurrentClocksThrottleReasons"),
    ):
        value, status = collector._query(api, collector.handle)
        extras[name], extras[name + "_status"] = value, status
    pci, status = collector._query("nvmlDeviceGetPciInfo", collector.handle)
    extras["pci_bus_id_status"] = status
    bus = getattr(pci, "busId", None)
    extras["pci_bus_id"] = bus.decode() if isinstance(bus, bytes) else bus
    processes, process_status = collector._query(
        "nvmlDeviceGetComputeRunningProcesses", collector.handle
    )
    other_pids = (
        [] if processes is None else [int(p.pid) for p in processes if p.pid != os.getpid()]
    )
    extras["other_compute_pids"] = other_pids
    extras["compute_process_query_status"] = process_status
    if other_pids:
        raise RuntimeError(
            f"other GPU compute processes active: {other_pids}; stop them before collection"
        )
    return {
        **physical,
        "identity_status": collector.metadata["identity_status"],
        "cuda_uuid": str(props.uuid),
        "cuda_device": cuda_device,
        "total_memory_bytes": int(props.total_memory),
        "compute_capability": [props.major, props.minor],
        "torch_cuda_build": torch.version.cuda,
        "optional_observations": extras,
    }


def preflight(
    output: str | Path, *, nvml_device: int | str = 0, cuda_device: int = 0
) -> dict[str, Any]:
    """Probe the user's environment; failure is written explicitly and raised."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "kind": "hardware-preflight",
        "recorded_at_utc": now_utc(),
        "platform": platform.platform(),
        "status": "failed",
        "source": _git_provenance(),
    }
    try:
        torch = _torch(cuda_device)
        with NVMLCollector(nvml_device) as collector:
            result["gpu"] = _gpu_identity(collector, torch, cuda_device)
            sample = collector.sample()
            result["sample"] = {**sample, "timestamp": str(sample["timestamp"])}
            if sample["energy_j"] is None and sample["power_w"] is None:
                raise RuntimeError("neither NVML energy nor power is available on this driver")
            result["energy_counter_supported"] = sample["energy_j"] is not None
            result["environment"] = _environment()
            result["status"] = "ready"
            result["limits"] = [
                "read-only GPU checks; no independent energy measurement",
                "GeForce WDDM optional fields may be unavailable",
                "background graphics/display/desktop energy is included in board telemetry",
                "poll rate is not sensor bandwidth; NVML power is a one-second average on Ada",
            ]
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        write_json(output, result)
        raise
    write_json(output, result)
    return result


def summarize_energy(trace: GPUTrace, *, max_gap_s: float) -> dict[str, Any]:
    """Uniform counter or uniform power evidence, never silently mixed methods."""
    f = trace.samples
    elapsed = f.elapsed_s.to_numpy(dtype=float)
    if np.any(np.diff(elapsed) > max_gap_s) or len(elapsed) < 2:
        raise ValueError("telemetry gap exceeds max_gap_s")
    energy = f.energy_j.to_numpy(dtype=float)
    power = f.power_w.to_numpy(dtype=float)
    finite_counter = np.isfinite(energy)
    if finite_counter.all():
        if np.any(np.diff(energy) < 0):
            raise ValueError("energy counter reset; this window is invalid")
        joules = float(energy[-1] - energy[0])
        method = "nvml_energy_counter"
    elif finite_counter.any():
        raise ValueError(
            "intermittently unavailable counter; do not hide missing telemetry with mixed sources"
        )
    else:
        if not np.isfinite(power).all():
            raise ValueError("energy counter unsupported and power samples missing")
        intervals = trace.intervals(max_gap_s=max_gap_s)
        joules = float((intervals.power_kw * intervals.duration_s).sum() * 1000)
        method = "nvml_averaged_power_trapezoid_estimate"
    if not math.isfinite(joules) or joules <= 0:
        raise ValueError("nonpositive or invalid energy; no valid gross inference measurement")
    return {
        "energy_j": joules,
        "energy_method": method,
        "duration_s": float(elapsed[-1] - elapsed[0]),
        "sample_count": len(f),
        "max_observed_gap_s": float(np.diff(elapsed).max()),
        "independent_meter": False,
        "measurement_accuracy": "not established by NVML; external calibration required",
    }


def _save_raw(
    target: Path, collector: NVMLCollector, samples: list[dict[str, Any]]
) -> GPUTrace | None:
    """Keep even invalid/partial acquisitions; malformed traces never become metrics."""
    f = pd.DataFrame(samples)
    if not f.empty:
        f["elapsed_s"] -= f.elapsed_s.iloc[0]
    f.to_csv(target, index=False)
    write_json(target.with_suffix(".metadata.json"), collector.metadata)
    if len(samples) < 2:
        return None
    return GPUTrace(f, collector.metadata.copy())


def measure_window(
    collector: NVMLCollector,
    workload: Any,
    specification: dict[str, Any],
    plan: dict[str, Any],
    directory: Path,
) -> dict[str, Any]:
    """A complete task includes inference, synchronization and output verification."""
    case = next(c for c in plan["cases"] if c["case_id"] == specification["case_id"])
    row: dict[str, Any] = {
        **specification,
        "workload_kind": case["workload_kind"],
        "batch_size": case["batch_size"],
        "status": "failed",
        "quality_passed": False,
        "attempted_tasks": 0,
        "completed_tasks": 0,
        "failed_tasks": 0,
        "completed_tokens": 0,
        "energy_j": None,
        "energy_method": None,
        "j_per_task": None,
        "j_per_token": None,
        "failure": None,
    }
    samples: list[dict[str, Any]] = []
    errors: list[str] = []
    stop = threading.Event()
    thread: threading.Thread | None = None
    latencies: list[float] = []
    actual_start_utc = pd.Timestamp.now(tz="UTC")
    interrupted: BaseException | None = None
    target = directory / f"{specification['window_id']}.csv"
    row["trace_file"] = target.name
    try:
        warm_started = time.perf_counter()
        while time.perf_counter() - warm_started < plan["warmup_s"]:
            _, _, valid = workload.step(specification["case_id"])
            if not valid:
                raise RuntimeError("warmup output differs from fixed reference")
        workload.synchronize()
        actual_start_utc = pd.Timestamp.now(tz="UTC")
        samples.append(collector.sample())
        row["start_utc"] = str(samples[0]["timestamp"])

        def poll() -> None:
            try:
                while not stop.wait(plan["poll_interval_s"]):
                    samples.append(collector.sample())
            except BaseException as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                stop.set()

        thread = threading.Thread(target=poll, daemon=True)
        thread.start()
        started = time.perf_counter()
        while True:
            row["attempted_tasks"] += case["batch_size"]
            tick = time.perf_counter()
            tasks, tokens, valid = workload.step(specification["case_id"])
            latencies.append(time.perf_counter() - tick)
            if tasks != case["batch_size"] or not valid:
                row["failed_tasks"] += case["batch_size"]
                raise RuntimeError("inference output failed the fixed completion/quality contract")
            row["completed_tasks"] += tasks
            row["completed_tokens"] += tokens
            if errors:
                raise RuntimeError("NVML collector failed: " + "; ".join(errors))
            duration = time.perf_counter() - started
            if duration > plan["max_window_s"]:
                raise RuntimeError(
                    "window exceeded its maximum duration; no partial headline result"
                )
            if duration >= plan["min_window_s"]:
                break
            if len(latencies) >= plan["max_batches_per_window"]:
                raise RuntimeError("batch limit reached before minimum observation time")
        workload.synchronize()
        row["quality_passed"] = True
        row["status"] = "complete"
    except BaseException as exc:
        row["failure"] = f"{type(exc).__name__}: {exc}"
        row["failed_tasks"] = max(
            row["failed_tasks"], row["attempted_tasks"] - row["completed_tasks"]
        )
        if not isinstance(exc, Exception):
            interrupted = exc
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=max(5.0, plan["max_gap_s"] * 2))
            if thread.is_alive():
                row["status"] = "failed"
                errors.append("collector thread did not terminate")
        if thread is None or not thread.is_alive():
            try:
                workload.synchronize()
                samples.append(collector.sample())
            except BaseException as exc:
                errors.append(f"final acquisition failed: {type(exc).__name__}: {exc}")
        if errors:
            row["status"] = "failed"
            row["failure"] = "; ".join([str(row["failure"] or ""), *errors]).strip("; ")
        if samples:
            row.setdefault("start_utc", str(samples[0]["timestamp"]))
            row["end_utc"] = str(samples[-1]["timestamp"])
            row["boundary_query_uncertainty_s"] = float(
                samples[0].get("query_duration_s", 0) + samples[-1].get("query_duration_s", 0)
            )
            actual_end_utc = pd.Timestamp.now(tz="UTC")
            row["host_utc_drift_s"] = abs(
                (actual_end_utc - actual_start_utc).total_seconds()
                - (samples[-1]["timestamp"] - samples[0]["timestamp"]).total_seconds()
            )
        try:
            trace = _save_raw(target, collector, samples)
            if trace is None:
                raise ValueError("fewer than two samples; evidence incomplete")
            if row["status"] == "complete":
                if row["host_utc_drift_s"] > 0.1:
                    raise ValueError("host UTC and monotonic clock diverged by more than 0.1 s")
                limits = trace.samples.power_limit_w.dropna()
                if len(limits) != len(trace.samples) or limits.nunique() != 1:
                    raise ValueError(
                        "power limit changed or unavailable during the measured window"
                    )
                expected_limit = collector.metadata["configuration"].get("power_limit_w")
                if expected_limit is not None and float(limits.iloc[0]) != expected_limit:
                    raise ValueError("power limit differs from the frozen experiment configuration")
                result = summarize_energy(trace, max_gap_s=plan["max_gap_s"])
                row.update(result)
                row["j_per_task"] = result["energy_j"] / row["completed_tasks"]
                row["j_per_token"] = (
                    result["energy_j"] / row["completed_tokens"]
                    if row["completed_tokens"]
                    else None
                )
                row["tasks_per_s"] = row["completed_tasks"] / result["duration_s"]
                row["tokens_per_s"] = row["completed_tokens"] / result["duration_s"]
        except Exception as exc:
            row["status"] = "insufficient_evidence" if row["quality_passed"] else "failed"
            row["failure"] = "; ".join(
                filter(None, [row["failure"], f"{type(exc).__name__}: {exc}"])
            )
        if latencies:
            row["batch_latency_s"] = {
                "count": len(latencies),
                "mean": statistics.mean(latencies),
                "p50": float(np.quantile(latencies, 0.5)),
                "p95": float(np.quantile(latencies, 0.95)),
                "definition": "serialized batch inference plus output validation; no service queue",
            }
        row["trace_sha256"] = file_sha256(target) if target.exists() else None
        metadata_path = target.with_suffix(".metadata.json")
        row["trace_metadata_sha256"] = (
            file_sha256(metadata_path) if metadata_path.exists() else None
        )
        write_json(directory / f"{specification['window_id']}.json", row)
    if interrupted is not None:
        raise interrupted
    return row


def run_phase(
    plan_path: str | Path,
    output: str | Path,
    phase: str,
    *,
    calibration_model: str | Path | None = None,
    nvml_device: int | str = 0,
    cuda_device: int = 0,
    host_clock_uncertainty_s: float | None = None,
) -> dict[str, Any]:
    """Reserve a fresh directory, retain every run and abort on invalid evidence."""
    if phase not in {"calibration", "validation"}:
        raise ValueError("unknown experiment phase")
    if (phase == "validation") != (calibration_model is not None):
        raise ValueError("only validation requires --calibration-model; fit before collecting it")
    if host_clock_uncertainty_s is not None and (
        not math.isfinite(host_clock_uncertainty_s) or host_clock_uncertainty_s < 0
    ):
        raise ValueError("host clock uncertainty must be finite and nonnegative")
    plan = read_plan(plan_path)
    frozen = None
    if calibration_model is not None:
        frozen = json.loads(Path(calibration_model).read_text(encoding="utf-8"))
        if frozen["identity"]["plan_sha256"] != digest(plan):
            raise ValueError("calibration model belongs to another plan")
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=False)
    results: dict[str, Any] = {
        "schema_version": 1,
        "evidence_kind": "measured",
        "campaign_id": str(uuid4()),
        "phase": phase,
        "status": "in_progress",
        "created_at_utc": now_utc(),
        "plan_sha256": digest(plan),
        "windows": [],
        "calibration_model_sha256": file_sha256(calibration_model) if calibration_model else None,
    }
    write_json(directory / "plan.json", plan)
    try:
        torch = _torch(cuda_device, plan["seed"])
        with NVMLCollector(nvml_device) as collector:
            identity = _gpu_identity(collector, torch, cuda_device)
            environment = _environment()
            initial = collector.sample()
            if initial["power_limit_w"] is None:
                raise RuntimeError("cannot verify the fixed power limit; collection refused")
            provenance = {
                **_git_provenance(),
                "environment": environment,
                "gpu": identity,
                "gpu_uuid": identity["uuid"],
                "host_clock_uncertainty_s": host_clock_uncertainty_s,
                "clock_alignment": (
                    "perf_counter anchored to host UTC; external synchronization unverified"
                ),
                "operating_conditions": (
                    "Operator requirement: fixed settings and no concurrent compute; only an "
                    "initial process query is available and may be unsupported; desktop included"
                ),
                "nvml_capture_identity": {
                    "device_hash": digest(
                        {"uuid": identity["uuid"], "model": identity["gpu_model"]}
                    ),
                    "firmware_hash": digest(
                        {"driver": identity["driver"], "vbios": identity["vbios"]}
                    ),
                    "control_hash": digest(
                        {"power_limit_w": initial["power_limit_w"], "writes": False}
                    ),
                },
            }
            results["provenance"] = provenance
            results["source_sha256"] = provenance["source_sha256"]
            # Offline modes prohibit a surprise Hub fetch by optional libraries.
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            workload = ControlledWorkload(plan, cuda_device)
            configuration = {
                "environment": environment,
                "source_sha256": provenance["source_sha256"],
                "gpu_uuid": identity["uuid"],
                "driver": identity["driver"],
                "vbios": identity["vbios"],
                "torch_cuda_build": identity["torch_cuda_build"],
                "power_limit_w": initial["power_limit_w"],
                "deterministic_algorithms": True,
                "tf32": False,
                "cudnn_benchmark": False,
                "cases": plan["cases"],
            }
            results.update(
                configuration_sha256=digest(configuration),
                workload_sha256=digest(workload.identity),
                quality_sha256=digest(workload.quality),
                topology_sha256=digest({"boundary": "gpu_board", "scope_id": identity["uuid"]}),
                workload=workload.identity,
                quality=workload.quality,
                configuration=configuration,
            )
            if frozen is not None:
                for key, value in frozen["identity"].items():
                    if results.get(key) != value:
                        raise ValueError(
                            f"held-out configuration differs from frozen calibration: {key}"
                        )
            collector.metadata.update(
                configuration=configuration,
                source="native NVML; physical GPU board telemetry",
                power_semantics=(
                    "one-second averaged NVML power on Ada; polling does not increase bandwidth"
                ),
                timing=(
                    "sample timestamp precedes field queries; acquisition duration is retained"
                ),
                poll_interval_s=plan["poll_interval_s"],
                independent_meter=False,
            )
            write_json(directory / "results.json", results)
            for specification in plan["phases"][phase]:
                print(f"{phase}: {specification['window_id']}", flush=True)
                time.sleep(plan["cooldown_s"])
                try:
                    row = measure_window(collector, workload, specification, plan, directory)
                except BaseException:
                    partial = directory / f"{specification['window_id']}.json"
                    if partial.exists():
                        results["windows"].append(json.loads(partial.read_text(encoding="utf-8")))
                    raise
                results["windows"].append(row)
                write_json(directory / "results.json", results)
                if row["status"] != "complete":
                    raise RuntimeError(f"window {row['window_id']} invalid: {row['failure']}")
            results["status"] = "complete"
    except BaseException as exc:
        results["status"] = "failed"
        results["failure"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        results["finished_at_utc"] = now_utc()
        write_json(directory / "results.json", results)
    return results
