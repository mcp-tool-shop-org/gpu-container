"""Deterministic CPU fuzz corpus and regression tests for gpu-container."""

from __future__ import annotations

import json
import random
from types import SimpleNamespace

import pytest

from fuzz.fuzz_gpu_container import TestOneInput
from gpu_container import watchdog
from gpu_container.errors import GpuContainerError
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
from gpu_container.planner.receipt_cli import main as receipt_main
from gpu_container.profiler import model as model_mod
from gpu_container.profiler.schema import (
    GpuInfo,
    HardwareProfile,
    MemoryInfo,
    PlacementPlan,
    PlatformInfo,
    Profile,
)


def test_fuzz_harness_deterministic_corpus():
    """Run TestOneInput deterministically across structured edge cases and PRNG payloads."""
    rng = random.Random(20261208)
    structured_seeds = [
        b"",
        b"\x00[]",
        b"\x00null",
        b"\x00{}",
        b'\x00{"hardware": "bad", "schema_version": "0.1.0", "created": "2026-06-04"}',
        b'\x00{"hidden_size": true, "num_hidden_layers": 32, "num_attention_heads": 0}',
        b'\x00{"hidden_size": 4096, "num_hidden_layers": -5, "num_experts": true}',
        b"\x01[]",
        b'\x01{"model": "x", "num_experts": 4, "experts_per_token": 2, "n_tokens": 10, '
        b'"layers": [{"expert_counts": [1e309]}]}',
        b'\x01{"model": "x", "num_experts": 4, "experts_per_token": 2, "n_tokens": 10, '
        b'"layers": [{"expert_counts": "bad"}]}',
        b"\x02[]",
        b'\x02{"model": "x", "n_cpu_moe": 0, "n_moe_layers": 4, "ceiling_tok_s": "10", "measured_tok_s": 5}',
        b'\x02{"model": "x", "n_cpu_moe": 0, "n_moe_layers": 4, "ceiling_tok_s": 10, "measured_tok_s": NaN}',
        b"\x03[]",
        b'\x03[{"test": "tg128", "avg_ts": "fast"}, {"test": "pp512", "avg_ts": NaN}]',
        b'\x03{"peak_host_mem_pct": "high", "samples": "ten", "stayed_within_envelope": "yes"}',
        b"\x04NaN, 575.0, inf, 100, 32607, 1",
        b"\x04[], bad, 1, 2, 3, 4",
        b"\x05unknown-cmd",
    ]
    for seed in structured_seeds:
        TestOneInput(seed)

    json_fragments = [
        b"{}",
        b"[]",
        b"null",
        b"1e309",
        b"-1e309",
        b"NaN",
        b'{"hidden_size":2048,"num_hidden_layers":12,"num_attention_heads":16,"num_experts":8}',
        b'{"model":"m","num_experts":2,"experts_per_token":1,"n_tokens":1,"layers":[{"expert_counts":[1,2]}]}',
        b'{"model":"m","n_cpu_moe":1,"n_moe_layers":2,"ceiling_tok_s":100,"measured_tok_s":50}',
        b'[{"test":"tg128","avg_ts":123.4}]',
        b"10.0, 500.0, 55, 1024, 32768, 25",
    ]
    for i in range(600):
        selector = bytes([i % 6])
        if i % 3 == 0:
            frag = rng.choice(json_fragments)
            TestOneInput(selector + frag)
        else:
            size = rng.randint(0, 128)
            raw = bytes(rng.getrandbits(8) for _ in range(size))
            TestOneInput(selector + raw)


def test_schema_rejects_non_object_and_missing_fields():
    for payload in ("[]", "123", '"hello"', "null", "{}"):
        with pytest.raises(ValueError):
            Profile.from_json(payload)
        with pytest.raises(ValueError):
            PlacementPlan.from_json(payload)

    bad_nested = json.dumps({
        "schema_version": "0.1.0",
        "created": "2026-06-04",
        "hardware": "not-an-object",
    })
    with pytest.raises(ValueError):
        Profile.from_json(bad_nested)


def test_model_analyze_config_rejects_non_dict_and_bool_fields():
    with pytest.raises(ValueError):
        model_mod.analyze_config(["not", "a", "dict"])  # type: ignore[arg-type]

    mp = model_mod.analyze_config({
        "hidden_size": True,
        "num_hidden_layers": -4,
        "num_attention_heads": "eight",
        "num_experts": True,
        "torch_dtype": "bfloat16",
    })
    assert mp.architecture == "unknown"
    assert mp.expert.is_moe is False
    assert mp.total_params is None
    assert mp.kv_bytes_per_token is None


def test_load_trace_and_activation_tolerate_malformed_json_and_nonfinite_targets(tmp_path):
    for name, content in [
        ("list.json", "[]"),
        ("null.json", "null"),
        (
            "inf_count.json",
            '{"model":"m","num_experts":2,"experts_per_token":1,"n_tokens":1,'
            '"layers":[{"expert_counts":[1e309]}]}',
        ),
        (
            "str_count.json",
            '{"model":"m","num_experts":2,"experts_per_token":1,"n_tokens":1,'
            '"layers":[{"expert_counts":"12"}]}',
        ),
        ("bool_experts.json", '{"model":"m","num_experts":true,"experts_per_token":1,"n_tokens":1,"layers":[]}'),
    ]:
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        assert load_trace(p) is None

    tr = ActivationTrace.from_dict({
        "model": "m",
        "num_experts": 4,
        "experts_per_token": 2,
        "n_tokens": 10,
        "layers": [{"layer_index": 0, "expert_counts": [10, 5, 1, 0]}],
    })
    rep = analyze_concentration(tr, coverage_target=float("nan"), cache_helps_threshold=float("inf"))
    assert rep.n_layers == 1
    assert 0.0 < rep.coverage_target <= 1.0


def test_calibration_store_and_point_reject_nonfinite_and_typed_poison(tmp_path):
    (tmp_path / "str_ceil.json").write_text(
        '{"model":"m","n_cpu_moe":0,"n_moe_layers":4,"ceiling_tok_s":"10","measured_tok_s":5}',
        encoding="utf-8",
    )
    (tmp_path / "nan_meas.json").write_text(
        '{"model":"m","n_cpu_moe":0,"n_moe_layers":4,"ceiling_tok_s":10,"measured_tok_s":NaN}',
        encoding="utf-8",
    )
    (tmp_path / "list.json").write_text("[]", encoding="utf-8")
    pts = CalibrationStore(str(tmp_path)).points()
    assert pts == []

    bad_pt = CalibrationPoint(
        model="m",
        n_cpu_moe=0,
        n_moe_layers=4,
        ceiling_tok_s=100.0,
        measured_tok_s=float("nan"),
    )
    model = CalibrationModel([bad_pt])
    assert model.estimate("in_vram", float("nan")) is None


def test_receipt_and_cli_handle_malformed_bench_peaks_and_plan(tmp_path):
    assert parse_llama_bench('[{"test":"tg128","avg_ts":"bad"}]')[0]["avg_ts"] is None
    assert _pick(parse_llama_bench('[{"test":"tg128","avg_ts":"bad"}]'), "tg") is None
    assert _pick(parse_llama_bench('[{"test":"tg128","avg_ts":NaN}]'), "tg") is None

    plan = PlacementPlan(fits=True, verdict="ship", n_cpu_moe=0, predicted_decode_tok_s=100.0)
    rec = build_receipt(
        plan,
        decode_tok_s=50.0,
        peaks={"peak_host_mem_pct": "high", "samples": "many", "stayed_within_envelope": "yes"},
    )
    assert rec.peak_host_mem_pct is None
    assert rec.safety_samples is None
    assert rec.stayed_within_envelope is None

    bad_plan = tmp_path / "bad_plan.json"
    bad_plan.write_text("[]", encoding="utf-8")
    assert receipt_main(["--plan", str(bad_plan), "--decode-tok-s", "50.0"]) == 2


def test_watchdog_rejects_nan_samples_and_bad_config(tmp_path):
    fake = SimpleNamespace(stdout="NaN, 575.0, inf, 100, 32607, 1", returncode=0)
    s = watchdog.sample_nvidia_smi(run=lambda *a, **k: fake)
    assert s.gpu_power_pct is None
    assert s.gpu_temp_c is None
    assert watchdog.evaluate(s, watchdog.Thresholds()).verdict == "ok"

    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text('{"power_pct_max": "hot"}', encoding="utf-8")
    args = SimpleNamespace(
        config=str(bad_cfg),
        power_max=None,
        temp_max=None,
        vram_max=None,
        host_mem_max=None,
        host_avail_min=None,
        warn_fraction=None,
    )
    with pytest.raises(GpuContainerError):
        watchdog._thresholds_from_args(args)


def test_planner_refuses_nonfinite_or_nonpositive_overrides():
    prof = Profile(
        schema_version="0.1.0",
        created="2026-06-04",
        hardware=HardwareProfile(
            gpu=GpuInfo(name="RTX 5090", vram_total_mib=32607, vram_free_mib=29613),
            platform=PlatformInfo(os="linux", in_container=True, wsl2=True),
            memory=MemoryInfo(ram_total_gib=60.0, ram_available_gib=60.0, cpu_mem_bw_gbps=40.7),
        ),
        model=model_mod.analyze_config({
            "model_type": "mixtral",
            "num_hidden_layers": 4,
            "hidden_size": 512,
            "intermediate_size": 1024,
            "num_attention_heads": 8,
            "num_local_experts": 4,
            "num_experts_per_tok": 2,
            "vocab_size": 1000,
        }),
    )
    assert plan_llama_cpp(prof, ctx_len=0).verdict == "refuse"
    assert plan_llama_cpp(prof, floor_tok_s=float("nan")).verdict == "refuse"
    assert plan_llama_cpp(prof, cpu_mem_bw_gbps=-1.0).verdict == "refuse"
