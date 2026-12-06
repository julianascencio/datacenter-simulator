"""Run controlled RTX 4090 experiments, or replay synthetic evidence offline."""

import argparse
import json
from pathlib import Path
from typing import Any

from datacenter_simulator.workstation_benchmark.plan import make_plan, prepare_model, write_json


def _selector(value: str) -> int | str:
    return int(value) if value.isdecimal() else value


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pre = commands.add_parser(
        "preflight", help="read-only CUDA/NVML capability and identity checks"
    )
    pre.add_argument("--output", type=Path, required=True)
    prepare = commands.add_parser(
        "prepare-model", help="download and hash a model before experiments"
    )
    prepare.add_argument("--model-id", default="Qwen/Qwen2.5-0.5B-Instruct")
    prepare.add_argument("--revision")
    prepare.add_argument("--output", type=Path, required=True)
    plan = commands.add_parser("plan", help="create the complete randomized experimental design")
    plan.add_argument("--profile", choices=("digits", "llm"), default="digits")
    plan.add_argument("--model", type=Path)
    plan.add_argument("--repeats", type=int, default=5)
    plan.add_argument("--calibration-repeats", type=int, default=3)
    plan.add_argument("--min-window-s", type=float, default=30)
    plan.add_argument("--seed", type=int, default=1729)
    plan.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("run", help="acquire one phase on the physical workstation")
    run.add_argument("--plan", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--phase", choices=("calibration", "validation"), required=True)
    run.add_argument("--calibration-model", type=Path)
    run.add_argument("--host-clock-uncertainty-s", type=float)
    for sub in (pre, run):
        sub.add_argument("--nvml-device", type=_selector, default=0)
        sub.add_argument("--cuda-device", type=int, default=0)
    fit = commands.add_parser("fit", help="fit PR60 calibration using calibration windows only")
    fit.add_argument("--results", type=Path, required=True)
    fit.add_argument("--output", type=Path, required=True)
    val = commands.add_parser("validate", help="assess frozen-model held-out windows")
    val.add_argument("--results", type=Path, required=True)
    val.add_argument("--model", type=Path, required=True)
    val.add_argument("--output", type=Path, required=True)
    val.add_argument("--meter-manifest", type=Path)
    demo = commands.add_parser(
        "offline-demo", help="synthetic fixture only: no CUDA/NVML or network"
    )
    demo.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result: dict[str, Any]
    if args.command == "plan":
        if args.output.exists():
            raise FileExistsError("plan exists; choose a fresh path")
        result = make_plan(
            args.profile,
            model=args.model,
            repeats=args.repeats,
            calibration_repeats=args.calibration_repeats,
            min_window_s=args.min_window_s,
            seed=args.seed,
        )
        write_json(args.output, result)
    elif args.command == "prepare-model":
        result = prepare_model(args.model_id, args.output, args.revision)
    elif args.command == "preflight":
        from datacenter_simulator.workstation_benchmark.runner import preflight

        result = preflight(args.output, nvml_device=args.nvml_device, cuda_device=args.cuda_device)
    elif args.command == "run":
        from datacenter_simulator.workstation_benchmark.runner import run_phase

        result = run_phase(
            args.plan,
            args.output,
            args.phase,
            calibration_model=args.calibration_model,
            nvml_device=args.nvml_device,
            cuda_device=args.cuda_device,
            host_clock_uncertainty_s=args.host_clock_uncertainty_s,
        )
    elif args.command == "fit":
        from datacenter_simulator.workstation_benchmark.validation import freeze_model

        result = freeze_model(args.results, args.output)
    elif args.command == "validate":
        from datacenter_simulator.workstation_benchmark.validation import validate_results

        result = validate_results(args.results, args.model, args.output, args.meter_manifest)
    else:
        from datacenter_simulator.workstation_benchmark.demo import offline_demo

        result = offline_demo(args.output)["summary"]
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
