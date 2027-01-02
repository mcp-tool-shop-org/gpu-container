"""Regression tests for Stitch Loop security (69cf6910, d21ef320) and perf (dc7e55ee)."""
from __future__ import annotations

import math
import os
import random
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from statistics import median

import pytest

from gpu_container import watchdog
from gpu_container.planner.calibration import (
    DEFAULT_MARGIN,
    CalibrationModel,
    CalibrationPoint,
    CalibrationStore,
    EfficiencyEstimate,
)
from gpu_container.planner.receipt_cli import main as receipt_main
from gpu_container.profiler import baseline as baseline_mod
from gpu_container.profiler.cli import main as profile_main
from gpu_container.profiler.schema import (
    BandwidthInfo,
    GpuInfo,
    HardwareProfile,
    MemoryInfo,
    PlacementPlan,
    PlatformInfo,
    Profile,
)

_DDL = """
CREATE TABLE measurements (
  id INTEGER PRIMARY KEY, metric TEXT NOT NULL, value REAL, unit TEXT, context TEXT,
  tool TEXT, source_file TEXT, note TEXT, wave_id INTEGER, measured_date TEXT
);
CREATE TABLE waves (
  id INTEGER PRIMARY KEY, wave_number INTEGER NOT NULL UNIQUE, title TEXT NOT NULL,
  dispatched_date TEXT NOT NULL
);
"""

_BAD_STEMS = [
    "../escape",
    "..\\evil",
    "foo/bar",
    "foo\\bar",
    "/tmp/escape",
    "C:\\evil",
    "C:evil",
    "2026\x00evil",
    "2026\nevil",
    ".hidden",
    "..",
    "foo..bar",
    "trailing.",
    "CON",
    "NUL.sub",
    "   ",
]


def _measured_profile(created: str = "2026-06-04", gpu_name: str = "NVIDIA GeForce RTX 5090") -> Profile:
    return Profile(
        schema_version="0.1.0",
        created=created,
        hardware=HardwareProfile(
            gpu=GpuInfo(name=gpu_name, vram_total_mib=32607, vram_free_mib=30000, vram_source="pynvml-v2"),
            platform=PlatformInfo(os="linux", in_container=True, wsl2=True),
            bandwidth=BandwidthInfo(
                pcie_h2d_gbps=52.3,
                pcie_d2h_gbps=51.1,
                nvme_seq_read_gbps=12.0,
                nvme_rand_qd1_read_iops=18000.0,
                nvme_rand_qd1_read_mbps=70.3,
            ),
            memory=MemoryInfo(ram_total_gib=63.4, pinnable_ceiling_gib=0.44),
        ),
    )


def _seed_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(_DDL)
    conn.execute("INSERT INTO waves (wave_number, title, dispatched_date) VALUES (2, 'Measurement', '2026-06-04')")
    conn.commit()
    conn.close()


def _reference_estimate(
    points: list[CalibrationPoint],
    regime: str,
    offload_fraction: float = 0.0,
    margin: float = DEFAULT_MARGIN,
) -> EfficiencyEstimate | None:
    pts = [p for p in points if p.efficiency is not None and p.regime == regime]
    if not pts:
        return None
    if not math.isfinite(offload_fraction):
        offload_fraction = 0.0
    effs = [p.efficiency for p in pts if p.efficiency is not None]
    by_frac: dict[float, list[float]] = defaultdict(list)
    for p in pts:
        assert p.efficiency is not None
        by_frac[round(p.offload_fraction, 4)].append(p.efficiency)
    curve = sorted((f, sum(v) / len(v)) for f, v in by_frac.items())

    if regime == "offload" and len(curve) >= 2:
        if offload_fraction <= curve[0][0]:
            central = curve[0][1]
        elif offload_fraction >= curve[-1][0]:
            central = curve[-1][1]
        else:
            central = curve[-1][1]
            for (x0, y0), (x1, y1) in zip(curve, curve[1:], strict=False):
                if x0 <= offload_fraction <= x1:
                    t = (offload_fraction - x0) / (x1 - x0) if x1 > x0 else 0.0
                    central = y0 + t * (y1 - y0)
                    break
        basis = (
            f"calibrated: piecewise-linear over {len(curve)} offload fractions "
            f"({len(pts)} receipt(s)) at frac={offload_fraction:.2f}"
        )
    else:
        central = float(median(effs))
        basis = f"calibrated: median of {len(pts)} '{regime}' receipt(s)"

    spread = max((abs(e - central) / central for e in effs), default=0.0) if central else 0.0
    rel = max(margin, spread)
    low = max(central * (1.0 - rel), 1e-4)
    high = min(central * (1.0 + rel), 1.0)
    return EfficiencyEstimate(
        efficiency=central,
        low=low,
        high=high,
        n_samples=len(pts),
        regime=regime,
        basis=basis,
    )


# --- 69cf6910: emit_baseline path traversal guards -------------------------------

@pytest.mark.parametrize("bad_stem", [*_BAD_STEMS, ""])
def test_emit_baseline_rejects_traversal_source_stem(tmp_path: Path, bad_stem: str) -> None:
    db = tmp_path / "findings.db"
    _seed_db(db)
    baselines_dir = tmp_path / "baselines"
    before = set(tmp_path.rglob("*"))

    with pytest.raises(ValueError):
        baseline_mod.emit_baseline(
            _measured_profile(),
            db_path=str(db),
            baselines_dir=str(baselines_dir),
            source_stem=bad_stem,
        )

    assert set(tmp_path.rglob("*")) == before
    conn = sqlite3.connect(str(db))
    assert conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("bad_date", _BAD_STEMS)
def test_emit_baseline_rejects_traversal_measured_date_and_profile_created(tmp_path: Path, bad_date: str) -> None:
    db = tmp_path / "findings.db"
    _seed_db(db)
    baselines_dir = tmp_path / "baselines"

    with pytest.raises(ValueError):
        baseline_mod.emit_baseline(
            _measured_profile(),
            db_path=str(db),
            baselines_dir=str(baselines_dir),
            measured_date=bad_date,
        )

    with pytest.raises(ValueError):
        baseline_mod.emit_baseline(
            _measured_profile(created=bad_date),
            db_path=str(db),
            baselines_dir=str(baselines_dir),
        )

    assert not baselines_dir.exists()


def test_emit_baseline_accepts_safe_stems_and_sanitizes_gpu_name(tmp_path: Path) -> None:
    db = tmp_path / "findings.db"
    _seed_db(db)
    baselines_dir = tmp_path / "baselines"

    summary = baseline_mod.emit_baseline(
        _measured_profile(created="2026-06-04", gpu_name="../../weird GPU"),
        db_path=str(db),
        baselines_dir=str(baselines_dir),
    )
    artifact = Path(summary["artifact"]).resolve()
    assert artifact.parent == baselines_dir.resolve()
    assert artifact.is_file()

    summary2 = baseline_mod.emit_baseline(
        _measured_profile(),
        db_path=str(db),
        baselines_dir=str(baselines_dir),
        source_stem="2026-06-04-custom.v1",
    )
    artifact2 = Path(summary2["artifact"]).resolve()
    assert artifact2 == (baselines_dir / "2026-06-04-custom.v1.json").resolve()
    assert artifact2.is_file()


def test_emit_baseline_rejects_symlink_escape(tmp_path: Path) -> None:
    db = tmp_path / "findings.db"
    _seed_db(db)
    baselines_dir = tmp_path / "baselines"
    baselines_dir.mkdir()
    outside = tmp_path / "outside.json"
    link = baselines_dir / "escape.json"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    with pytest.raises(ValueError, match="escapes"):
        baseline_mod.emit_baseline(
            _measured_profile(),
            db_path=str(db),
            baselines_dir=str(baselines_dir),
            source_stem="escape",
        )
    assert not outside.exists()


@pytest.mark.parametrize("bad_date", ["../escape", "..\\evil", "foo/bar", "C:evil"])
def test_profile_cli_emit_baseline_rejects_traversal_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_date: str
) -> None:
    db = tmp_path / "findings.db"
    _seed_db(db)
    prof_path = tmp_path / "profile.json"
    prof_path.write_text(_measured_profile().to_json(), encoding="utf-8")

    rc = profile_main([
        "--from-profile",
        str(prof_path),
        "--emit-baseline",
        "--baseline-db",
        str(db),
        "--date",
        bad_date,
    ])
    assert rc == 2
    err = capsys.readouterr().err
    assert "INPUT_BAD_BASELINE_PATH" in err
    assert not (tmp_path / "baselines").exists()


# --- d21ef320: CalibrationStore.add path traversal guards ------------------------

@pytest.mark.parametrize("bad_created", _BAD_STEMS)
def test_calibration_store_rejects_traversal_created(tmp_path: Path, bad_created: str) -> None:
    store_dir = tmp_path / "calib"
    store = CalibrationStore(str(store_dir))
    pt = CalibrationPoint(
        model="Qwen3-30B-A3B",
        n_cpu_moe=24,
        n_moe_layers=48,
        ceiling_tok_s=100.0,
        measured_tok_s=60.0,
        created=bad_created,
    )
    with pytest.raises(ValueError):
        store.add(pt)
    assert not store_dir.exists()


@pytest.mark.parametrize(
    "bad_filename",
    [
        "../escape.json",
        "..\\evil.json",
        "sub/escape.json",
        "sub\\evil.json",
        "/tmp/escape.json",
        "C:\\evil.json",
        "C:evil.json",
        ".hidden.json",
        "foo..bar.json",
        "foo\x00.json",
        "CON.json",
        "escape.txt",
        "",
    ],
)
def test_calibration_store_rejects_traversal_filename(tmp_path: Path, bad_filename: str) -> None:
    store_dir = tmp_path / "calib"
    store = CalibrationStore(str(store_dir))
    pt = CalibrationPoint(
        model="Qwen3-30B-A3B",
        n_cpu_moe=24,
        n_moe_layers=48,
        ceiling_tok_s=100.0,
        measured_tok_s=60.0,
        created="2026-06-04",
    )
    with pytest.raises(ValueError):
        store.add(pt, filename=bad_filename)
    assert not store_dir.exists()


def test_calibration_store_accepts_valid_inputs_and_iso_timestamp(tmp_path: Path) -> None:
    store_dir = tmp_path / "calib"
    store = CalibrationStore(str(store_dir))
    for created, model_name in [
        ("2026-06-04", "Qwen3-30B-A3B"),
        ("2026-06-04T12:30:00Z", "../../evil-model"),
        (None, "ModelX"),
    ]:
        pt = CalibrationPoint(
            model=model_name,
            n_cpu_moe=24,
            n_moe_layers=48,
            ceiling_tok_s=100.0,
            measured_tok_s=60.0,
            created=created,
        )
        dest = Path(store.add(pt)).resolve()
        assert dest.parent == store_dir.resolve()
        assert dest.is_file()

    dest_custom = Path(store.add(pt, filename="custom_entry.v1.json")).resolve()
    assert dest_custom == (store_dir / "custom_entry.v1.json").resolve()
    assert len(store.points()) == 4


def test_calibration_store_rejects_symlink_escape(tmp_path: Path) -> None:
    store_dir = tmp_path / "calib"
    store_dir.mkdir()
    outside = tmp_path / "outside.json"
    link = store_dir / "link.json"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    store = CalibrationStore(str(store_dir))
    pt = CalibrationPoint(
        model="Qwen3",
        n_cpu_moe=0,
        n_moe_layers=48,
        ceiling_tok_s=100.0,
        measured_tok_s=40.0,
        created="2026-06-04",
    )
    with pytest.raises(ValueError, match="escapes"):
        store.add(pt, filename="link.json")
    assert not outside.exists()


@pytest.mark.parametrize("bad_created", ["../escape", "..\\evil", "foo/bar", "C:evil"])
def test_receipt_cli_rejects_traversal_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_created: str
) -> None:
    plan = PlacementPlan(fits=True, verdict="ship", n_cpu_moe=0, n_moe_layers=48, predicted_decode_tok_s=300.0)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(plan.to_json(), encoding="utf-8")
    calib_dir = tmp_path / "calib"

    rc = receipt_main([
        "--plan",
        str(plan_path),
        "--decode-tok-s",
        "250.0",
        "--model-name",
        "Qwen3-30B-A3B",
        "--calibration-dir",
        str(calib_dir),
        "--created",
        bad_created,
    ])
    assert rc == 2
    err = capsys.readouterr().err
    assert "INPUT_BAD_CALIBRATION_PATH" in err
    assert not calib_dir.exists()


def test_receipt_cli_accepts_normal_created(tmp_path: Path) -> None:
    plan = PlacementPlan(fits=True, verdict="ship", n_cpu_moe=0, n_moe_layers=48, predicted_decode_tok_s=300.0)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(plan.to_json(), encoding="utf-8")
    calib_dir = tmp_path / "calib"

    rc = receipt_main([
        "--plan",
        str(plan_path),
        "--decode-tok-s",
        "250.0",
        "--model-name",
        "Qwen3-30B-A3B",
        "--calibration-dir",
        str(calib_dir),
        "--created",
        "2026-06-04",
    ])
    assert rc == 0
    assert len(CalibrationStore(str(calib_dir)).points()) == 1


# --- dc7e55ee: CalibrationModel.estimate indexing + binary search ----------------

def _synthetic_points(count: int = 5000, seed: int = 42) -> list[CalibrationPoint]:
    rng = random.Random(seed)
    pts: list[CalibrationPoint] = []
    for i in range(count):
        n_cpu = 0 if i % 10 == 0 else rng.randint(1, 200)
        n_layers = 200
        ceiling = rng.uniform(20.0, 800.0)
        eff = rng.uniform(0.25, 0.90)
        pts.append(
            CalibrationPoint(
                model=f"m-{i % 5}",
                n_cpu_moe=n_cpu,
                n_moe_layers=n_layers,
                ceiling_tok_s=ceiling,
                measured_tok_s=ceiling * eff,
            )
        )
    return pts


def test_calibration_model_exact_equivalence_and_reassignment() -> None:
    pts = _synthetic_points(count=400, seed=7)
    model = CalibrationModel(pts)
    queries = [
        ("in_vram", 0.0),
        ("in_vram", float("nan")),
        ("offload", -0.5),
        ("offload", 0.0),
        ("offload", 0.005),
        ("offload", 0.1234),
        ("offload", 0.5),
        ("offload", 0.9999),
        ("offload", 1.0),
        ("offload", 1.5),
        ("offload", float("inf")),
        ("offload", float("nan")),
        ("unknown", 0.5),
    ]
    for regime, frac in queries:
        got = model.estimate(regime, frac)
        exp = _reference_estimate(pts, regime, frac)
        assert got == exp

    # Reassigning points invalidates and rebuilds the precomputed index.
    single = [
        CalibrationPoint(
            model="only",
            n_cpu_moe=12,
            n_moe_layers=48,
            ceiling_tok_s=100.0,
            measured_tok_s=50.0,
        )
    ]
    model.points = single
    assert model.estimate("in_vram", 0.0) is None
    assert model.estimate("offload", 0.25) == _reference_estimate(single, "offload", 0.25)


def test_calibration_model_500_queries_over_5000_points_fast() -> None:
    pts = _synthetic_points(count=5000, seed=123)
    rng = random.Random(999)
    queries = [("offload" if i % 5 else "in_vram", rng.uniform(0.0, 1.0)) for i in range(500)]

    t_build_start = time.perf_counter()
    model = CalibrationModel(pts)
    t_build_ms = (time.perf_counter() - t_build_start) * 1000.0

    t_query_start = time.perf_counter()
    results = [model.estimate(regime, frac) for regime, frac in queries]
    t_query_ms = (time.perf_counter() - t_query_start) * 1000.0

    assert all(r is not None for r in results)
    # Historical unindexed baseline: ~8,015 ms for 500 queries over 5,000 points.
    assert t_query_ms < 250.0, f"500 queries took {t_query_ms:.2f} ms (build {t_build_ms:.2f} ms)"


# --- ec353f0b: watchdog.supervise wakes immediately on child exit ----------------

def test_watchdog_supervise_returns_immediately_on_child_exit() -> None:
    t0 = time.perf_counter()
    res = watchdog.supervise(
        [sys.executable, "-c", "pass"],
        watchdog.Thresholds(),
        interval=2.0,
        sampler=lambda: watchdog.Sample(host_mem_pct=10.0),
    )
    elapsed_s = time.perf_counter() - t0
    assert res.verdict == "ok"
    assert res.job_rc == 0
    assert elapsed_s < 0.5, f"supervise stalled for {elapsed_s:.3f}s after immediate child exit (interval=2.0s)"


# --- de9625ff / 6d554b2f / 2753affe: sdist filter, Python >=3.11, non-root Docker, CI ---

def test_pyproject_sdist_filter_and_python_floor() -> None:
    import tomllib

    repo_root = Path(__file__).resolve().parent.parent
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["requires-python"] == ">=3.11"
    sdist = data["tool"]["hatch"]["build"]["targets"]["sdist"]
    include = set(sdist["include"])
    assert {"/gpu_container", "/pyproject.toml", "/README.md", "/LICENSE"} <= include
    for forbidden in ("/site", "/.github", "/.claude", "/npm", "/fuzz", "/atlas", "/docs"):
        assert forbidden not in include

    uv_lock_head = "\n".join((repo_root / "uv.lock").read_text(encoding="utf-8").splitlines()[:10])
    assert 'requires-python = ">=3.11"' in uv_lock_head

    contributing = (repo_root / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.11"' in contributing
    assert 'requires-python = ">=3.10"' not in contributing


def test_dockerfile_non_root_user_and_dockerignore() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    dockerfile = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    user_idx = dockerfile.find("\nUSER appuser")
    entry_idx = dockerfile.find("\nENTRYPOINT ")
    chown_idx = dockerfile.find("chown -R appuser:appuser /app /bench")
    vol_idx = dockerfile.find('VOLUME ["/bench"]')
    assert user_idx != -1 and entry_idx != -1 and user_idx < entry_idx
    assert chown_idx != -1 and vol_idx != -1 and chown_idx < vol_idx

    ignore_lines = {
        line.strip()
        for line in (repo_root / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert {".github", ".claude", "site", "npm", "fuzz", "atlas", ".venv", "dist", "build"} <= ignore_lines


def test_ci_workflow_pr_scoped_concurrency_and_single_pytest() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    ci_yml = (repo_root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in ci_yml
    assert "cancel-in-progress: true" not in ci_yml
    assert "python scripts/verify.py --skip-tests" in ci_yml
    assert "uv build --sdist --out-dir" in ci_yml
    assert "import tarfile" in ci_yml
    assert "Requires-Python: >=3.11" in ci_yml
