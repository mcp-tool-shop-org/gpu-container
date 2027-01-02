"""`gpu-container-receipt` — close the loop: measure a plan, write the receipt, recalibrate.

    gpu-container-receipt --plan plan.json --bench bench.json \
        --model-name Qwen3-30B-A3B --quant gguf-q4_k_m --calibration-dir ./calib -o receipt.json

It pairs a llama-bench run (`-o json`, via --bench file or stdin) with the plan's forecast, emits a
Receipt (realized efficiency, calibrated-forecast error, within-band), and — when --calibration-dir
is given — appends a CalibrationPoint so the NEXT plan for this shape is calibrated. That write-back
is the recalibration loop. The verifier is a real GPU run, a DIFFERENT mechanism than the planner's
closed form (EXTERNAL_VERIFIER).

Exit code (ANDON): 0 = measured cleared the floor and sat at/below the ceiling; 3 = measured fell
below the >1 tok/s floor (the plan's ship was optimistic); 4 = measured EXCEEDED the ceiling (the
bandwidth model itself is wrong — halt and fix assumptions, don't just recalibrate efficiency).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
from datetime import date

from ..errors import GpuContainerError, guard
from ..profiler.schema import PlacementPlan
from .calibration import CalibrationStore
from .receipt import (
    _pick,  # decode/prefill row selector
    build_receipt,
    parse_llama_bench,
    plan_to_calibration_point,
)


def _read(path: str | None) -> str:
    if path in (None, "-"):
        return sys.stdin.read()
    with open(path, encoding="utf-8") as f:
        return f.read()


def _main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(_stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(AttributeError, ValueError):
                reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(
        prog="gpu-container-receipt",
        description="Measure a plan against a llama-bench run -> receipt + recalibration write-back.",
    )
    ap.add_argument("--debug", action="store_true", help="show the full traceback on an unexpected error")
    ap.add_argument("--plan", required=True, help="plan.json from gpu-container-plan")
    ap.add_argument("--bench", help="llama-bench -o json output (file or '-' for stdin)")
    ap.add_argument("--decode-tok-s", type=float, help="measured decode tok/s (instead of --bench)")
    ap.add_argument("--prefill-tok-s", type=float, help="measured prefill tok/s (optional)")
    ap.add_argument("--vram-used-mib", type=float, help="measured VRAM use (optional)")
    ap.add_argument("--model-name", help="model name for the calibration point (e.g. Qwen3-30B-A3B)")
    ap.add_argument("--quant", help="quant tag for the calibration point (e.g. gguf-q4_k_m)")
    ap.add_argument("--calibration-dir", help="append a CalibrationPoint here (the recalibration write-back)")
    ap.add_argument("--created", default=date.today().isoformat(), help="ISO date stamp (default: today)")
    ap.add_argument("--rig", help="rig provenance for the calibration point")
    ap.add_argument("--source", help="free-text provenance (which run)")
    ap.add_argument(
        "--trace",
        help="ActivationTrace JSON — fold the per-expert routing de-risk verdict into the receipt",
    )
    ap.add_argument("--coverage", type=float, default=0.90, help="routing-coverage target for --trace (default 0.90)")
    ap.add_argument("--threshold", type=float, default=0.50, help="cache_helps threshold for --trace (default 0.50)")
    ap.add_argument(
        "--peaks",
        help="peak-metrics JSON from `gpu-container-watchdog run --peaks-out` — "
             "fold the run's safety envelope (peak power/host-mem/VRAM) into the receipt",
    )
    ap.add_argument("-o", "--out", help="write the receipt JSON here (default: stdout)")
    args = ap.parse_args(argv)

    try:
        plan = PlacementPlan.from_json(_read(args.plan))
    except FileNotFoundError as exc:
        raise GpuContainerError("IO_PLAN_NOT_FOUND", f"plan not found: {args.plan}",
                                hint="run `gpu-container-plan -o plan.json` first") from exc
    except (ValueError, OSError) as e:
        raise GpuContainerError("INPUT_BAD_PLAN", f"could not read {args.plan}",
                                hint="expected a plan.json from gpu-container-plan", cause=str(e)) from e

    decode = args.decode_tok_s
    prefill = args.prefill_tok_s
    if args.bench is not None:
        rows = parse_llama_bench(_read(args.bench))
        if not rows:
            raise GpuContainerError("INPUT_NO_BENCH_ROWS", "--bench produced no parseable llama-bench rows",
                                    hint="pass `llama-bench -o json` output (a file or '-' for stdin)")
        decode = _pick(rows, "tg") if decode is None else decode
        prefill = _pick(rows, "pp") if prefill is None else prefill
    if decode is None:
        raise GpuContainerError("INPUT_NO_DECODE_RATE", "need a measured decode rate",
                                hint="give --bench output with a tg (token-generation) row, or --decode-tok-s")

    # Optional per-expert routing de-risk: fold the concentration verdict into the receipt (--trace).
    concentration = None
    if args.trace:
        from .activation import analyze_concentration, load_trace
        tr = load_trace(args.trace)
        if tr is None:
            print(f"WARN: --trace {args.trace} could not be loaded; omitting the routing de-risk.", file=sys.stderr)
        else:
            concentration = analyze_concentration(tr, coverage_target=args.coverage,
                                                   cache_helps_threshold=args.threshold)

    # Optional safety envelope: fold the supervised run's peak metrics into the receipt (--peaks).
    peaks = None
    if args.peaks:
        try:
            with open(args.peaks, encoding="utf-8") as f:
                peaks = json.load(f)
        except (OSError, ValueError) as e:
            print(f"WARN: --peaks {args.peaks} could not be loaded ({e}); omitting the safety envelope.",
                  file=sys.stderr)

    receipt = build_receipt(plan, decode_tok_s=decode, prefill_tok_s=prefill,
                            vram_used_mib=args.vram_used_mib, method=args.source or "llama-bench",
                            concentration=concentration, peaks=peaks)

    # The write-back: append this measurement to the calibration store so the next plan is calibrated.
    if args.calibration_dir and args.model_name:
        point = plan_to_calibration_point(
            plan, measured_decode_tok_s=decode, model_name=args.model_name, quant=args.quant,
            created=args.created, rig=args.rig, source=args.source or "gpu-container-receipt",
        )
        try:
            dest = CalibrationStore(args.calibration_dir).add(point)
        except ValueError as e:
            raise GpuContainerError(
                "INPUT_BAD_CALIBRATION_PATH",
                str(e),
                hint="pass a plain ISO date (e.g. 2026-06-04) without path separators or '..'",
                cause=str(e),
            ) from e
        eff_note = f"efficiency {point.efficiency * 100:.0f}%" if point.efficiency is not None else "efficiency unknown"
        receipt.notes.append(f"recalibration: appended a CalibrationPoint to {dest} "
                             f"({eff_note} at N={point.n_cpu_moe}).")
    elif args.calibration_dir:
        receipt.notes.append("note: --calibration-dir given but no --model-name; skipped the write-back.")

    js = receipt.to_json()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(js + "\n")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(js)
    for note in receipt.notes:
        print(note, file=sys.stderr)

    if receipt.ceiling_decode_tok_s and decode > receipt.ceiling_decode_tok_s:
        return 4  # ANDON: measured beat the ceiling — the bandwidth model is wrong
    if receipt.cleared_floor is False:
        return 3  # below the >1 tok/s floor — the ship was optimistic
    return 0


def main(argv: list[str] | None = None) -> int:
    return guard(_main, argv)


if __name__ == "__main__":
    raise SystemExit(main())
