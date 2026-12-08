"""Atheris fuzzing harness for gpu-container parsers, planners, receipts, and watchdog."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

try:
    import atheris  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    atheris = None

if atheris is not None:
    with atheris.instrument_imports():
        from gpu_container import __main__ as dispatch_mod
        from gpu_container import errors, watchdog
        from gpu_container.planner import (
            CalibrationModel,
            CalibrationPoint,
            CalibrationStore,
            plan_llama_cpp,
        )
        from gpu_container.planner.activation import (
            ActivationTrace,
            analyze_concentration,
            load_trace,
        )
        from gpu_container.planner.receipt import _pick, build_receipt, parse_llama_bench
        from gpu_container.profiler import model as model_mod
        from gpu_container.profiler.schema import (
            GpuInfo,
            HardwareProfile,
            MemoryInfo,
            PlacementPlan,
            PlatformInfo,
            Profile,
        )
else:
    from gpu_container import __main__ as dispatch_mod
    from gpu_container import errors, watchdog
    from gpu_container.planner import (
        CalibrationModel,
        CalibrationPoint,
        CalibrationStore,
        plan_llama_cpp,
    )
    from gpu_container.planner.activation import (
        ActivationTrace,
        analyze_concentration,
        load_trace,
    )
    from gpu_container.planner.receipt import _pick, build_receipt, parse_llama_bench
    from gpu_container.profiler import model as model_mod
    from gpu_container.profiler.schema import (
        GpuInfo,
        HardwareProfile,
        MemoryInfo,
        PlacementPlan,
        PlatformInfo,
        Profile,
    )


def _decode_text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _try_json(text: str) -> object:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, RecursionError, ValueError):
        return None


def _base_profile() -> Profile:
    return Profile(
        schema_version="0.1.0",
        created="2026-06-04",
        hardware=HardwareProfile(
            gpu=GpuInfo(name="RTX 5090", vram_total_mib=32607, vram_free_mib=29613),
            platform=PlatformInfo(os="linux", in_container=True, wsl2=True),
            memory=MemoryInfo(ram_total_gib=60.0, ram_available_gib=60.0, cpu_mem_bw_gbps=40.7),
        ),
    )


def TestOneInput(data: bytes) -> None:
    """Fuzz gpu-container offline parsers, planners, receipt builders, and watchdog."""
    if not data:
        return

    selector = data[0] % 6
    payload = data[1:]
    text = _decode_text(payload)

    if selector == 0:
        with contextlib.suppress(ValueError, TypeError, RecursionError):
            Profile.from_json(text)
        with contextlib.suppress(ValueError, TypeError, RecursionError):
            PlacementPlan.from_json(text)
        obj = _try_json(text)
        if isinstance(obj, dict):
            prof = _base_profile()
            with contextlib.suppress(ValueError, TypeError, RecursionError):
                prof.model = model_mod.analyze_config(obj, quant=str(obj.get("quant", ""))[:32])
                plan_llama_cpp(prof)
        model_mod.bytes_per_weight(text[:32])
        model_mod.non_expert_bytes_per_weight(text[:32])
        return

    if selector == 1:
        with contextlib.suppress(ValueError, TypeError, OverflowError, RecursionError):
            tr = ActivationTrace.from_json(text)
            analyze_concentration(tr)
        with tempfile.TemporaryDirectory() as tmp:
            trace_path = Path(tmp) / "trace.json"
            trace_path.write_bytes(payload)
            loaded = load_trace(trace_path)
            if loaded is not None:
                analyze_concentration(loaded)
        return

    if selector == 2:
        obj = _try_json(text)
        if isinstance(obj, dict):
            with contextlib.suppress(ValueError, TypeError, OverflowError):
                pt = CalibrationPoint.from_dict(obj)
                _ = pt.efficiency
                _ = pt.offload_fraction
                _ = pt.regime
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pt.json").write_bytes(payload)
            pts = CalibrationStore(tmp).points()
            cm = CalibrationModel(pts)
            cm.estimate("offload", 0.5)
            cm.estimate("in_vram", 0.0)
        return

    if selector == 3:
        rows = parse_llama_bench(text)
        decode = _pick(rows, "tg")
        prefill = _pick(rows, "pp")
        obj = _try_json(text)
        plan = PlacementPlan(
            fits=True,
            verdict="ship",
            n_cpu_moe=0,
            n_moe_layers=48,
            predicted_decode_tok_s=300.0,
            ceiling_decode_tok_s=700.0,
            predicted_band_low_tok_s=225.0,
            predicted_band_high_tok_s=375.0,
            vram_used_mib=18000.0,
        )
        build_receipt(
            plan,
            decode_tok_s=decode,
            prefill_tok_s=prefill,
            peaks=obj if isinstance(obj, dict) else None,
        )
        return

    if selector == 4:
        fake_res = SimpleNamespace(stdout=text, returncode=0)
        sample = watchdog.sample_nvidia_smi(run=lambda *a, **k: fake_res)
        rep = watchdog.evaluate(sample, watchdog.Thresholds())
        watchdog.PeakTracker().update(sample)
        watchdog._human(rep)
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "wd.json"
            cfg_path.write_bytes(payload)
            args = SimpleNamespace(
                config=str(cfg_path),
                power_max=None,
                temp_max=None,
                vram_max=None,
                host_mem_max=None,
                host_avail_min=None,
                warn_fraction=None,
            )
            with contextlib.suppress(errors.GpuContainerError):
                watchdog._thresholds_from_args(args)
        return

    err = errors.GpuContainerError(
        code=text[:16] or "ERR",
        message=text[:128],
        hint=text[128:256] or None,
        cause=text[256:384] or None,
    )
    err.render()
    err.to_dict()
    token = text.strip().split(" ", 1)[0][:32]
    if token not in ("profile", "plan", "receipt", "concentration", "watchdog", "-h", "--help", "-V", "--version"):
        dispatch_mod.main([token])


def main() -> None:
    if atheris is None:
        raise RuntimeError("atheris is required to run the fuzzer")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
