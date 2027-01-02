"""Unit tests for nullable/type-guard edge cases fixed during mypy parity."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from gpu_container import watchdog
from gpu_container.planner import placement, receipt, receipt_cli
from gpu_container.profiler import hardware
from gpu_container.profiler.schema import (
    ExpertInfo,
    GpuInfo,
    HardwareProfile,
    MemoryInfo,
    ModelProfile,
    PlacementPlan,
    PlatformInfo,
    Profile,
)


def test_watchdog_human_and_log_handle_none_sample(tmp_path: Path) -> None:
    rep = watchdog.WatchdogReport(verdict="ok", breaches=[], sample=None)
    assert watchdog._human(rep) == "[OK] no metrics"

    log_path = tmp_path / "watchdog.jsonl"
    watchdog._append_log(str(log_path), rep, elapsed_s=1.5)
    record = json.loads(log_path.read_text(encoding="utf-8").strip())
    assert record["verdict"] == "ok"
    assert record["sample"] is None


def test_watchdog_supervise_handles_none_breach_report(capsys) -> None:
    fake_res = watchdog.SuperviseResult(
        job_rc=1,
        verdict="abort",
        peaks=watchdog.PeakTracker(),
        breached=True,
        breach=None,
    )
    with patch.object(watchdog, "supervise", return_value=fake_res):
        rc = watchdog.main(["run", "--", "echo", "hi"])
    assert rc == 7
    assert "ABORT: None" in capsys.readouterr().err


def test_receipt_within_band_with_missing_predicted_rate() -> None:
    plan = PlacementPlan(
        fits=True,
        verdict="ship",
        n_cpu_moe=0,
        n_moe_layers=8,
        predicted_decode_tok_s=None,
        ceiling_decode_tok_s=None,
        predicted_band_low_tok_s=100.0,
        predicted_band_high_tok_s=200.0,
        floor_tok_s=1.0,
    )
    rec = receipt.build_receipt(plan, decode_tok_s=150.0)
    assert rec.within_band is True
    assert any("calibrated forecast unknown tok/s" in note for note in rec.notes)


def test_receipt_cli_writeback_handles_none_efficiency(tmp_path: Path) -> None:
    plan = PlacementPlan(
        fits=True,
        verdict="ship",
        n_cpu_moe=0,
        n_moe_layers=8,
        predicted_decode_tok_s=None,
        ceiling_decode_tok_s=None,
        floor_tok_s=1.0,
    )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(plan.to_json(), encoding="utf-8")
    out_path = tmp_path / "receipt.json"
    calib_dir = tmp_path / "calib"

    rc = receipt_cli.main([
        "--plan", str(plan_path),
        "--decode-tok-s", "42.0",
        "--model-name", "ZeroCeilingMoE",
        "--calibration-dir", str(calib_dir),
        "--created", "2027-01-02",
        "-o", str(out_path),
    ])
    assert rc == 0
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert any("efficiency unknown" in note for note in saved["notes"])


def test_placement_handles_none_ceiling() -> None:
    prof = Profile(
        schema_version="0.1.0",
        created="2027-01-02",
        hardware=HardwareProfile(
            gpu=GpuInfo(name="TestGPU", vram_total_mib=24576, vram_free_mib=24000),
            platform=PlatformInfo(os="linux"),
            memory=MemoryInfo(ram_total_gib=64.0, ram_available_gib=60.0),
        ),
        model=ModelProfile(
            name="ZeroByteMoE",
            architecture="moe",
            total_params=0,
            n_layers=4,
            n_kv_heads=4,
            head_dim=64,
            expert=ExpertInfo(is_moe=True, num_experts=8, experts_per_token=2, expert_params_each=0),
            kv_bytes_per_token=0,
            expert_params_total=0,
            non_expert_params=0,
            n_moe_layers=4,
        ),
    )
    plan = placement.plan_llama_cpp(prof)
    assert plan.verdict == "ship"
    assert plan.ceiling_decode_tok_s is None
    assert plan.message is not None and "unknown (bandwidth model could not compute a ceiling)" in plan.message


def test_hardware_as_int_none_and_short_smi_row() -> None:
    assert hardware._as_int(None) is None
    assert hardware._as_int("123.7") == 123

    with (
        patch.object(hardware, "_nvidia_smi_query", return_value=["RTX 5090", "570.0", "32768", "30000"]),
        patch.object(hardware.cuda_bench, "runtime_version", return_value=None),
        patch.object(hardware, "_refine_vram_pynvml", side_effect=lambda gpu: gpu),
    ):
        gpu = hardware.detect_gpu()
    assert gpu.name == "RTX 5090"
    assert gpu.vram_total_mib == 32768
    assert gpu.vram_free_mib == 30000
    assert gpu.compute_capability is None
    assert gpu.pcie_gen is None
    assert gpu.pcie_width is None
