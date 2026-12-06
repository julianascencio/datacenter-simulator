"""Immutable experiment plans, source identities and local model manifests."""

import hashlib
import json
import math
import random
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BASE_PR60_COMMIT = "cb79cdd6eabc6f8fe4c8de02f5d48e22a4fc3a7b"


def now_utc() -> str:
    return datetime.now(UTC).isoformat()


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path: str | Path, value: Any) -> Path:
    """Atomic replacement inside an already uniquely reserved campaign directory."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(target)
    return target


def source_identity() -> str:
    """Hash installed Python source, including GPU Lab and PR #60 implementations."""
    root = Path(__file__).resolve().parents[1]
    return digest(
        {p.relative_to(root).as_posix(): file_sha256(p) for p in sorted(root.rglob("*.py"))}
    )


def _integer(name: str, value: Any, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def _seconds(name: str, value: Any, minimum: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError(f"{name} must be finite and >= {minimum}")
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be finite and >= {minimum}")


def model_manifest(path: str | Path) -> dict[str, Any]:
    """Verify every model byte before inference, without contacting the Hub."""
    root = Path(path)
    manifest = json.loads((root / "model-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1 or not re.fullmatch(
        r"[0-9a-f]{40}", str(manifest.get("revision", ""))
    ):
        raise ValueError("a model manifest with a full immutable Hub commit is required")
    entries = manifest.get("files", {})
    if not entries or not any(name.endswith(".safetensors") for name in entries):
        raise ValueError("model manifest requires safetensors weights")
    for name, expected in entries.items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or "\\" in name:
            raise ValueError("model file paths must remain inside the snapshot")
        if file_sha256(root / relative) != expected:
            raise ValueError(f"model artifact changed: {name}")
    actual = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file()
        and ".cache" not in p.relative_to(root).parts
        and p.name != "model-manifest.json"
    }
    if actual != set(entries):
        raise ValueError("model snapshot contains unrecorded or missing files")
    if manifest.get("artifacts_sha256") != digest(entries):
        raise ValueError("model artifact manifest digest mismatch")
    return dict(manifest)


def prepare_model(model_id: str, output: str | Path, revision: str | None = None) -> dict[str, Any]:
    """Download once at an immutable revision; no network during timed inference."""
    from huggingface_hub import HfApi, snapshot_download

    if revision is not None and not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("--revision must be a full 40-character commit SHA")
    target = Path(output)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError("model output must be a new or empty directory")
    sha = HfApi().model_info(model_id, revision=revision).sha
    if not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Hub did not return an immutable model revision")
    snapshot_download(
        repo_id=model_id,
        revision=sha,
        local_dir=target,
        allow_patterns=[
            "*.json",
            "*.safetensors",
            "*.model",
            "*.txt",
            "*.tiktoken",
            "README.md",
            "LICENSE*",
        ],
    )
    entries = {
        p.relative_to(target).as_posix(): file_sha256(p)
        for p in sorted(target.rglob("*"))
        if p.is_file() and ".cache" not in p.relative_to(target).parts
    }
    result = {
        "schema_version": 1,
        "model_id": model_id,
        "revision": sha,
        "downloaded_at_utc": now_utc(),
        "files": entries,
        "artifacts_sha256": digest(entries),
        "remote_code": False,
    }
    write_json(target / "model-manifest.json", result)
    return model_manifest(target)


def make_plan(
    profile: str = "digits",
    *,
    model: str | Path | None = None,
    repeats: int = 5,
    calibration_repeats: int = 3,
    min_window_s: float = 30,
    seed: int = 1729,
) -> dict[str, Any]:
    """Choose all cases and both phase orders before observing measurements."""
    _integer("repeats", repeats, 2)
    _integer("calibration_repeats", calibration_repeats, 2)
    _integer("seed", seed, 0)
    _seconds("min_window_s", min_window_s, 30)
    if profile == "digits":
        if model is not None:
            raise ValueError("digits uses the existing fixed CPU reference; omit --model")
        cases = [
            {
                "case_id": f"digits-b{n}",
                "workload_kind": "digits",
                "batch_size": n,
                "precision": "float32",
            }
            for n in (128, 450)
        ]
        artifacts: dict[str, Any] | None = None
    elif profile == "llm":
        if model is None:
            raise ValueError("llm requires a prepared local --model directory")
        verified = model_manifest(model)
        artifacts = {
            "path": str(Path(model).resolve()),
            "model_id": verified["model_id"],
            "revision": verified["revision"],
            "artifacts_sha256": verified["artifacts_sha256"],
        }
        cases = [
            {
                "case_id": f"llm-b{batch}-i{inputs}-o{outputs}",
                "workload_kind": "llm",
                "batch_size": batch,
                "input_tokens": inputs,
                "new_tokens": outputs,
                "precision": "float16",
            }
            for batch, inputs, outputs in ((1, 128, 32), (2, 128, 32), (1, 512, 64))
        ]
    else:
        raise ValueError("profile must be digits or llm")
    phases = {}
    for role, count in (("calibration", calibration_repeats), ("validation", repeats)):
        rng = random.Random(f"{seed}:{role}")
        sequence: list[dict[str, Any]] = []
        for repeat in range(1, count + 1):
            block = list(cases)
            rng.shuffle(block)
            sequence.extend(
                {
                    "window_id": f"{role}-{repeat:03d}-{case['case_id']}",
                    "case_id": case["case_id"],
                    "role": role,
                    "repeat": repeat,
                }
                for case in block
            )
        phases[role] = sequence
    return {
        "schema_version": 1,
        "kit_version": 1,
        "base_pr60_commit": BASE_PR60_COMMIT,
        "profile": profile,
        "seed": seed,
        "calibration_repeats": calibration_repeats,
        "repeats": repeats,
        "min_window_s": float(min_window_s),
        "warmup_s": 5.0,
        "cooldown_s": 2.0,
        "poll_interval_s": 0.2,
        "max_gap_s": 1.0,
        "max_window_s": max(300.0, float(min_window_s) * 4),
        "max_batches_per_window": 1000000,
        "task_definition": (
            "one fixed input sequence or digit image with an exact reference-output match"
        ),
        "measurement_boundary": "gpu_board",
        "energy_accounting": (
            "gross; includes Python dispatch, synchronization and output verification"
        ),
        "cases": cases,
        "model": artifacts,
        "phases": phases,
    }


def read_plan(path: str | Path) -> dict[str, Any]:
    """Reject edits that would silently alter the declared benchmark protocol."""
    payload: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("unsupported plan schema_version")
    expected = make_plan(
        payload["profile"],
        model=payload["model"]["path"] if payload.get("model") else None,
        repeats=payload["repeats"],
        calibration_repeats=payload["calibration_repeats"],
        min_window_s=payload["min_window_s"],
        seed=payload["seed"],
    )
    if payload != expected:
        raise ValueError("plan differs from the supported protocol; generate a new plan")
    return payload
