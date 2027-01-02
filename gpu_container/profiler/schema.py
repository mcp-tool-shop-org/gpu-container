"""Profile schema — the contract every downstream component (planner, receipt) reads.

A `Profile` = `HardwareProfile` + optional `ModelProfile` + provenance, fully
JSON-serializable. Measurement fields are `Optional` and default to `None`: a value
of `None` means "not measured / unknown", and the planner MUST NOT treat it as zero
or assume a spec-sheet number (docker-knowledge wave-1, lane `hw-measurement`: honest
refusal depends on honest inputs; consumer cards are PCIe-bound and NVMe random-QD1 is
far below sequential, so guessing here silently corrupts every downstream plan).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from typing import Any

SCHEMA_VERSION = "0.1.0"


@dataclass
class GpuInfo:
    name: str
    vram_total_mib: int | None = None
    vram_free_mib: int | None = None
    vram_reserved_mib: int | None = None     # driver-reserved (pynvml v2 only); v1 folds this into 'used'
    driver_version: str | None = None
    cuda_version: str | None = None
    compute_capability: str | None = None   # e.g. "12.0" for sm_120 (desktop Blackwell)
    pcie_gen: int | None = None
    pcie_width: int | None = None            # lanes, e.g. 16
    vram_source: str | None = None           # "pynvml-v2" | "pynvml-v1" | "nvidia-smi" (provenance)


@dataclass
class PlatformInfo:
    os: str                                     # "windows" | "linux"
    in_container: bool = False
    wsl2: bool = False
    container_runtime: str | None = None     # "docker" | None
    nvidia_runtime: bool | None = None       # NVIDIA Container Toolkit wired in
    # The load-bearing positioning (docker-knowledge lane `container-runtime`):
    # CUDA UVM oversubscription is unavailable on windows/wsl2 -> explicit placement only.
    uvm_oversubscription: bool | None = None


@dataclass
class BandwidthInfo:
    """Measured, never spec-sheet. None until benchmarked (hardened in docker-knowledge wave-2)."""
    pcie_h2d_gbps: float | None = None              # achieved pinned (~50-55 on Gen5; never the 64 theoretical)
    pcie_d2h_gbps: float | None = None              # measured separately — asymmetry is real
    nvme_seq_read_gbps: float | None = None         # optimistic ceiling only
    nvme_rand_qd1_read_iops: float | None = None   # the one a sequential assumption gets wrong
    nvme_rand_qd1_read_mbps: float | None = None   # what cold-expert / KV-spill streaming math keys off
    method: str | None = None                       # how it was measured (provenance summary)
    details: dict | None = None                     # structured provenance: buffer sizes, fs, samples, flags


@dataclass
class MemoryInfo:
    ram_total_gib: float | None = None
    ram_available_gib: float | None = None
    pinnable_ceiling_gib: float | None = None       # WSL2 limits this (docker-knowledge container-runtime)
    pinnable_method: str | None = None              # how the ceiling was probed (provenance)
    pinnable_capped: bool | None = None             # True => probe hit its max; ceiling is a lower bound
    cpu_mem_bw_gbps: float | None = None            # measured CPU RAM bandwidth — the MoE-offload throughput input
    cpu_mem_bw_method: str | None = None            # how it was measured (provenance)


@dataclass
class HardwareProfile:
    gpu: GpuInfo
    platform: PlatformInfo
    bandwidth: BandwidthInfo = field(default_factory=lambda: BandwidthInfo())
    memory: MemoryInfo = field(default_factory=lambda: MemoryInfo())


@dataclass
class ExpertInfo:
    is_moe: bool = False
    num_experts: int | None = None
    experts_per_token: int | None = None     # top-k
    shared_params: int | None = None
    expert_params_each: int | None = None


@dataclass
class ModelProfile:
    name: str
    architecture: str = "unknown"               # "dense" | "moe" | "unknown"
    total_params: int | None = None
    n_layers: int | None = None
    n_kv_heads: int | None = None
    head_dim: int | None = None
    dtype_bytes: float = 2.0                     # fp16/bf16 default
    quant: str | None = None                  # "gguf-q4_k_m" | "gptq" | "awq" | "fp8" | None
    expert: ExpertInfo = field(default_factory=ExpertInfo)
    kv_bytes_per_token: int | None = None     # closed-form; see model.kv_bytes_per_token()
    # Closed-form param split (model.analyze_config) — the planner's placement math keys off these.
    # `expert_params_total` is the part `--n-cpu-moe` can move to CPU; `non_expert_params` (attention,
    # router, embeddings, head, shared experts, dense layers) ALWAYS stays on the GPU.
    expert_params_total: int | None = None
    non_expert_params: int | None = None
    n_moe_layers: int | None = None           # layers that actually carry routed experts

    def kv_bytes_at(self, context_tokens: int, batch: int = 1) -> int | None:
        """KV-cache bytes at a given context — linear in context (docker-knowledge throughput-prediction)."""
        if self.kv_bytes_per_token is None:
            return None
        return self.kv_bytes_per_token * context_tokens * batch


@dataclass
class Profile:
    schema_version: str
    created: str                                 # ISO date, passed in (workflows/runners have no clock)
    hardware: HardwareProfile
    model: ModelProfile | None = None
    notes: list[str] = field(default_factory=list)

    # --- serialization -------------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> Profile:
        return _build(cls, d)

    @classmethod
    def from_json(cls, s: str) -> Profile:
        return cls.from_dict(json.loads(s))


@dataclass
class PlacementPlan:
    """The planner's output: how to place an MoE model across VRAM/RAM for a runtime, with a
    predicted memory map + throughput and an honest ship/refuse verdict (>1 tok/s floor)."""
    fits: bool
    verdict: str                                 # "ship" | "refuse"
    runtime: str = "llama.cpp"
    n_cpu_moe: int | None = None              # the --n-cpu-moe value (MoE layers whose experts -> CPU RAM)
    n_moe_layers: int | None = None
    llama_flags: str | None = None            # the exact flag string to launch with
    vram_budget_mib: float | None = None
    vram_used_mib: float | None = None
    ram_used_mib: float | None = None         # CPU-resident expert bytes (regular host RAM)
    predicted_decode_tok_s: float | None = None   # the CALIBRATED forecast (== ceiling when uncalibrated)
    ceiling_decode_tok_s: float | None = None     # the roofline upper bound (real decode is a fraction of it)
    predicted_band_low_tok_s: float | None = None   # calibrated band low (None when uncalibrated)
    predicted_band_high_tok_s: float | None = None  # calibrated band high
    throughput_basis: str | None = None       # "in-VRAM (±10%)" | "cpu-offload estimate — confirmed by receipt"
    calibration_basis: str | None = None      # how the forecast was derived (calibrated vs raw ceiling)
    calibration_n_samples: int | None = None  # receipts informing the forecast (None/0 = uncalibrated)
    floor_tok_s: float = 1.0
    message: str | None = None                # plan summary / contrastive refusal frame
    assumptions: dict | None = None           # cpu_mem_bw_gbps, vram_bw_gbps, bpw, ctx, overhead_mib

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> PlacementPlan:
        return _build(cls, d)

    @classmethod
    def from_json(cls, s: str) -> PlacementPlan:
        return cls.from_dict(json.loads(s))


@dataclass
class Receipt:
    """The measured proof — a DIFFERENT mechanism (measurement) verifying the planner's forecast."""
    runtime: str = "llama.cpp"
    n_cpu_moe: int | None = None
    measured_decode_tok_s: float | None = None
    measured_prefill_tok_s: float | None = None
    measured_vram_used_mib: float | None = None
    predicted_decode_tok_s: float | None = None    # the plan's CALIBRATED forecast
    ceiling_decode_tok_s: float | None = None      # the plan's roofline upper bound
    decode_error_pct: float | None = None     # 100*(measured-predicted)/predicted vs the calibrated forecast
    realized_efficiency_pct: float | None = None   # 100*measured/ceiling — the calibration seed
    within_band: bool | None = None           # did measured land inside the calibrated band? (the proof)
    cleared_floor: bool | None = None
    # Optional per-expert routing de-risk (set when the receipt is built with --trace; activation.py gate):
    routing_cache_helps: bool | None = None        # would a hot-expert cache help THIS workload?
    routing_hot_frac_for_coverage: float | None = None  # fraction of experts for the routing-coverage target
    routing_concentration: float | None = None     # 1 - normalized entropy (0 uniform, 1 peaked)
    # Optional safety envelope (set when the receipt is built with --peaks from a supervised run; watchdog.py):
    peak_gpu_power_pct: float | None = None         # worst GPU power draw % observed during the run
    peak_gpu_temp_c: float | None = None
    peak_gpu_vram_used_mib: float | None = None
    peak_host_mem_pct: float | None = None          # THE incident metric — worst host memory % during the run
    min_host_avail_mib: float | None = None         # lowest free host RAM seen
    safety_samples: int | None = None               # how many watchdog polls backed the envelope
    stayed_within_envelope: bool | None = None      # True => no watchdog abort fired across the run
    method: str | None = None                 # how it was measured (provenance)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)


def _build(dc_type: Any, value: Any) -> Any:
    """Recursively reconstruct a (possibly nested) dataclass from plain dicts.

    Tolerant: ignores unknown keys and leaves missing fields at their defaults, so an
    older profile.json still loads against a newer schema. Rejects non-object payloads
    and missing required fields with ValueError so CLI callers catch them cleanly.
    """
    if not (isinstance(dc_type, type) and is_dataclass(dc_type)):
        return value
    if not isinstance(value, dict):
        raise ValueError(f"expected object for {dc_type.__name__}, got {type(value).__name__}")
    kwargs = {}
    type_by_name = {f.name: f.type for f in fields(dc_type)}
    known = set(type_by_name)
    for k, v in value.items():
        if k not in known:
            continue
        ftype = type_by_name[k]
        # nested dataclass fields are referenced by their global type here
        nested = _GLOBALS.get(_strip_optional(ftype))
        if nested is not None and v is not None:
            kwargs[k] = _build(nested, v)
        else:
            kwargs[k] = v
    try:
        return dc_type(**kwargs)
    except TypeError as exc:
        raise ValueError(f"invalid {dc_type.__name__}: {exc}") from exc


def _strip_optional(t: Any) -> str:
    """Best-effort: map a field's type annotation to a bare dataclass name for nesting."""
    s = t if isinstance(t, str) else getattr(t, "__name__", str(t))
    # annotations may arrive as "Optional[ExpertInfo]" / "ExpertInfo" depending on import style
    for name in _GLOBALS:
        if name in s:
            return name
    return s


_GLOBALS = {
    "GpuInfo": GpuInfo, "PlatformInfo": PlatformInfo, "BandwidthInfo": BandwidthInfo,
    "MemoryInfo": MemoryInfo, "HardwareProfile": HardwareProfile, "ExpertInfo": ExpertInfo,
    "ModelProfile": ModelProfile,
}
