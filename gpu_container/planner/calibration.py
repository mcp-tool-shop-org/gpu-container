"""Receipt-driven recalibration — turn measured receipts into a calibrated forecast.

The planner emits a roofline CEILING (peak bandwidth, zero overhead): a true upper bound on
decode tok/s, but real decode runs at a fraction of it (Qwen3-30B-A3B realized 41% in-VRAM,
56-61% offloaded — milestone 2-3 live receipt). This module closes that static-prediction gap:

    receipt  ->  CalibrationPoint (realized efficiency at a known shape)
              ->  CalibrationStore (a JSON dir; append-only, auditable)
              ->  CalibrationModel (efficiency = f(regime, offload-fraction), with a band)
              ->  planner emits  ceiling x efficiency  +/- band   (the calibrated forecast)

Two regimes, because they are bound by different things (placement.py `basis`):
  - `in_vram`  (N = 0): overhead-bound — small-active MoE spends most of its time NOT moving
    bytes, so realized efficiency is low (~41%) and roughly flat.
  - `offload`  (N > 0): CPU-RAM-bandwidth-bound — the roofline fits better (~56-61%) and tracks
    the offload fraction N / n_moe_layers.

Sparse-data-honest by construction: we bucket by regime and interpolate within `offload` only
when there are >= 2 distinct offload fractions; otherwise we report the regime's central
efficiency. The band never narrows below +/-`default_margin` (we cannot claim more confidence
than the data supports), and it always contains every observed point in the regime. With NO
points for a regime, `estimate()` returns None and the planner falls back to the raw ceiling --
the honest "uncalibrated" path. This mirrors the feasibility verdict's calibration #2: the
+/-10% receipt is scoped to the regimes we have measured; everywhere else is ceiling + band.

The model never grades its own forecast: the points come from llama-bench (a real GPU run, a
DIFFERENT mechanism than the planner's closed form) -- the EXTERNAL_VERIFIER discipline.
"""
from __future__ import annotations

import json
import math
import os
import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from typing import NamedTuple

# Bundled seed: the measured Qwen3-30B-A3B receipts that ship with the package so a known shape
# is calibrated out-of-the-box. Lives next to this module.
_SEED_PATH = os.path.join(os.path.dirname(__file__), "calibration_seed.json")

DEFAULT_MARGIN = 0.25  # +/-25% efficiency band (feasibility #11: heavy offload can miss 2-3x; this
                       # is the *calibrated* band, far tighter than that worst case, but never tighter
                       # than the data supports)

_SAFE_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
_ISO_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$")
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _validate_stem(value: str, label: str = "calibration filename") -> str:
    """Validate a single filename stem component without path traversal or unsafe characters."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid {label}: must be a non-empty string")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        raise ValueError(f"invalid {label}: control characters are not allowed")
    if "/" in value or "\\" in value or ":" in value:
        raise ValueError(f"invalid {label}: path separators and drive prefixes are not allowed")
    if ".." in value or value.startswith(".") or value.endswith("."):
        raise ValueError(f"invalid {label}: parent segments and leading/trailing dots are not allowed")
    if not _SAFE_STEM_RE.fullmatch(value):
        raise ValueError(
            f"invalid {label}: contains disallowed characters (allowed: A-Z, a-z, 0-9, ., _, -)"
        )
    if value.split(".", 1)[0].upper() in _WIN_RESERVED_NAMES:
        raise ValueError(f"invalid {label}: reserved device name is not allowed")
    return value


def _sanitize_created_stamp(created: str | None) -> str:
    """Normalize an optional ISO timestamp and reject unsafe path characters in `created`."""
    if not created:
        return "nodate"
    if not isinstance(created, str):
        raise ValueError("invalid created stamp: must be a string")
    raw = created.replace(":", "-").replace("+", "-") if _ISO_TIMESTAMP_RE.fullmatch(created) else created
    return _validate_stem(raw, label="created stamp")


def _contained_store_path(store_dir: str, filename: str) -> tuple[str, str]:
    """Resolve and enforce that `<store_dir>/<filename>` stays directly inside `store_dir`."""
    if not isinstance(filename, str) or not filename.endswith(".json"):
        raise ValueError(f"invalid calibration filename: expected a .json basename, got {filename!r}")
    stem = _validate_stem(filename[:-5], label="calibration filename")
    safe_name = f"{stem}.json"
    base_path = Path(store_dir).resolve()
    target_path = (base_path / safe_name).resolve()
    if target_path.parent != base_path or not target_path.is_relative_to(base_path):
        raise ValueError(f"calibration file path escapes store directory: {filename!r}")
    return str(base_path), str(target_path)


@dataclass
class CalibrationPoint:
    """One receipt's realized efficiency, tagged with the shape it was measured at.

    `efficiency`, `regime`, and `offload_fraction` are DERIVED (properties) -- we persist only the
    measured facts (ceiling, measured tok/s, the N/L shape, the bandwidth assumptions) so a point is
    auditable and re-derivable, never a number we can silently get wrong.
    """
    model: str
    n_cpu_moe: int
    n_moe_layers: int
    ceiling_tok_s: float
    measured_tok_s: float
    quant: str | None = None
    cpu_bw_gbps: float | None = None
    vram_bw_gbps: float | None = None
    ctx_len: int | None = None
    created: str | None = None        # ISO date (passed in; runners have no clock)
    rig: str | None = None
    source: str | None = None         # provenance (which run / receipt)

    @property
    def regime(self) -> str:
        return "in_vram" if self.n_cpu_moe == 0 else "offload"

    @property
    def offload_fraction(self) -> float:
        if (
            isinstance(self.n_moe_layers, bool)
            or not isinstance(self.n_moe_layers, (int, float))
            or self.n_moe_layers <= 0
        ):
            return 0.0
        if isinstance(self.n_cpu_moe, bool) or not isinstance(self.n_cpu_moe, (int, float)) or self.n_cpu_moe < 0:
            return 0.0
        frac = self.n_cpu_moe / self.n_moe_layers
        return frac if math.isfinite(frac) else 0.0

    @property
    def efficiency(self) -> float | None:
        if (
            isinstance(self.ceiling_tok_s, bool)
            or isinstance(self.measured_tok_s, bool)
            or not isinstance(self.ceiling_tok_s, (int, float))
            or not isinstance(self.measured_tok_s, (int, float))
        ):
            return None
        if not (math.isfinite(self.ceiling_tok_s) and math.isfinite(self.measured_tok_s)):
            return None
        if self.ceiling_tok_s <= 0 or self.measured_tok_s <= 0:
            return None
        return self.measured_tok_s / self.ceiling_tok_s

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> CalibrationPoint:
        if not isinstance(d, dict):
            raise ValueError(f"expected object for CalibrationPoint, got {type(d).__name__}")
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kw = {k: v for k, v in d.items() if k in known}
        if not isinstance(kw.get("model"), str):
            raise ValueError("invalid model: expected string")
        for int_field in ("n_cpu_moe", "n_moe_layers"):
            val = kw.get(int_field)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"invalid {int_field}: expected non-negative int")
        for float_field in ("ceiling_tok_s", "measured_tok_s"):
            val = kw.get(float_field)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise ValueError(f"invalid {float_field}: expected finite number")
            kw[float_field] = float(val)
        return cls(**kw)


@dataclass
class EfficiencyEstimate:
    """A calibrated efficiency (measured / ceiling) for a shape, with an honest band."""
    efficiency: float        # central estimate
    low: float               # band low (efficiency units)
    high: float              # band high (efficiency units, capped at 1.0 -- can't beat the ceiling)
    n_samples: int
    regime: str
    basis: str               # human-readable provenance of the estimate


class CalibrationStore:
    """Append-only JSON-directory persistence for calibration points.

    A point is one `.json` file (so concurrent writers never clobber each other); a file may also
    hold a LIST of points (the bundled seed is one such file). Reading tolerates both shapes and
    skips anything malformed -- a corrupt point degrades the calibration, it never crashes a plan.
    """

    def __init__(self, path: str):
        self.path = path

    def add(self, point: CalibrationPoint, filename: str | None = None) -> str:
        if filename is None:
            # Stable, collision-resistant name from the shape + provenance (no clock dependency).
            stamp = _sanitize_created_stamp(point.created)
            safe_model = "".join(c if c.isalnum() else "-" for c in point.model)[:40]
            if isinstance(point.n_cpu_moe, bool) or not isinstance(point.n_cpu_moe, int) or point.n_cpu_moe < 0:
                raise ValueError(f"invalid n_cpu_moe for filename: {point.n_cpu_moe!r}")
            filename = f"{stamp}_{safe_model}_n{point.n_cpu_moe}.json"
        base_dir, dest = _contained_store_path(self.path, filename)
        os.makedirs(base_dir, exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            json.dump(point.to_dict(), f, indent=2, ensure_ascii=False)
        return dest

    def points(self) -> list[CalibrationPoint]:
        out: list[CalibrationPoint] = []
        if not os.path.isdir(self.path):
            return out
        for name in sorted(os.listdir(self.path)):
            if not name.endswith(".json"):
                continue
            out.extend(_load_points_file(os.path.join(self.path, name)))
        return out


def _load_points_file(path: str) -> list[CalibrationPoint]:
    """Load a JSON file holding either one point (dict) or many (list). Never raises on bad data."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    records = data if isinstance(data, list) else [data]
    out: list[CalibrationPoint] = []
    for rec in records:
        if isinstance(rec, dict):
            try:
                out.append(CalibrationPoint.from_dict(rec))
            except (TypeError, ValueError):
                continue
    return out


def load_seed_points() -> list[CalibrationPoint]:
    """The measured receipts bundled with the package (Qwen3-30B-A3B, milestone 2-3)."""
    return _load_points_file(_SEED_PATH)


class _RegimeIndex(NamedTuple):
    n_samples: int
    curve_x: tuple[float, ...]
    curve_y: tuple[float, ...]
    median_eff: float
    min_eff: float
    max_eff: float


class CalibrationModel:
    """Fits realized efficiency from calibration points, bucketed by regime.

    `estimate(regime, offload_fraction)` returns an `EfficiencyEstimate` or None (no data for that
    regime -> the planner falls back to the ceiling). Within `offload`, it interpolates piecewise-
    linearly over the offload fraction when >= 2 distinct fractions are known; otherwise it uses the
    regime's median efficiency. The band is +/-`margin`, widened so it always contains every observed
    point in the regime, and capped at efficiency 1.0.
    """

    def __init__(self, points: Iterable[CalibrationPoint], margin: float = DEFAULT_MARGIN):
        self._points: list[CalibrationPoint] = []
        self._index: dict[str, _RegimeIndex] = {}
        self.margin = margin
        self.points = points

    @property
    def points(self) -> list[CalibrationPoint]:
        return self._points

    @points.setter
    def points(self, value: Iterable[CalibrationPoint]) -> None:
        filtered: list[CalibrationPoint] = []
        effs_by_regime: dict[str, list[float]] = defaultdict(list)
        fracs_by_regime: dict[str, dict[float, list[float]]] = defaultdict(lambda: defaultdict(list))
        for p in value:
            eff = p.efficiency
            if eff is None:
                continue
            filtered.append(p)
            regime = p.regime
            effs_by_regime[regime].append(eff)
            fracs_by_regime[regime][round(p.offload_fraction, 4)].append(eff)

        index: dict[str, _RegimeIndex] = {}
        for regime, effs in effs_by_regime.items():
            by_frac = fracs_by_regime[regime]
            curve = sorted((f, sum(v) / len(v)) for f, v in by_frac.items())
            index[regime] = _RegimeIndex(
                n_samples=len(effs),
                curve_x=tuple(f for f, _ in curve),
                curve_y=tuple(y for _, y in curve),
                median_eff=float(median(effs)),
                min_eff=min(effs),
                max_eff=max(effs),
            )
        self._points = filtered
        self._index = index

    @classmethod
    def from_seed(cls, extra: Iterable[CalibrationPoint] | None = None,
                  margin: float = DEFAULT_MARGIN) -> CalibrationModel:
        pts = list(load_seed_points())
        if extra:
            pts.extend(extra)
        return cls(pts, margin=margin)

    def has_data(self) -> bool:
        return bool(self._points)

    def estimate(self, regime: str, offload_fraction: float = 0.0) -> EfficiencyEstimate | None:
        stats = self._index.get(regime)
        if stats is None:
            return None
        if not math.isfinite(offload_fraction):
            offload_fraction = 0.0

        n_curve = len(stats.curve_x)
        if regime == "offload" and n_curve >= 2:
            central = _interp_indexed(stats.curve_x, stats.curve_y, offload_fraction)
            basis = (f"calibrated: piecewise-linear over {n_curve} offload fractions "
                     f"({stats.n_samples} receipt(s)) at frac={offload_fraction:.2f}")
        else:
            central = stats.median_eff
            basis = f"calibrated: median of {stats.n_samples} '{regime}' receipt(s)"

        # band: never tighter than +/-margin, always contains every observed point in the regime
        spread = (
            max(abs(stats.min_eff - central), abs(stats.max_eff - central)) / central
            if central
            else 0.0
        )
        rel = max(self.margin, spread)
        low = max(central * (1.0 - rel), 1e-4)
        high = min(central * (1.0 + rel), 1.0)
        return EfficiencyEstimate(efficiency=central, low=low, high=high,
                                  n_samples=stats.n_samples, regime=regime, basis=basis)


def _interp_indexed(xs: tuple[float, ...], ys: tuple[float, ...], x: float) -> float:
    """Binary-search piecewise-linear interpolation over sorted parallel arrays, clamped at ends."""
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    idx = bisect_left(xs, x) - 1
    x0, x1 = xs[idx], xs[idx + 1]
    y0, y1 = ys[idx], ys[idx + 1]
    t = (x - x0) / (x1 - x0) if x1 > x0 else 0.0
    return y0 + t * (y1 - y0)


def _interp(curve: list[tuple], x: float) -> float:
    """Piecewise-linear interpolation over a sorted [(x, y), ...] curve, clamped at both ends
    (NO extrapolation -- beyond the measured fractions we hold the nearest observed efficiency)."""
    xs = tuple(pt[0] for pt in curve)
    ys = tuple(pt[1] for pt in curve)
    return _interp_indexed(xs, ys, x)
