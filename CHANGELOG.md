# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [0.1.6] - 2026-12-29

### Security
- **Artifact & calibration store path containment (`gpu_container/profiler/baseline.py`, `gpu_container/planner/calibration.py`, [#22](https://github.com/mcp-tool-shop-org/gpu-container/pull/22)):** Added strict stem/timestamp validation and canonical directory containment (`_validate_stem`, `_contained_artifact_path`, `_sanitize_created_stamp`, `_contained_store_path`) preventing traversal writes via `emit_baseline` and `CalibrationStore.add`, surfacing typed `INPUT_BAD_BASELINE_PATH` and `INPUT_BAD_CALIBRATION_PATH` CLI errors.
- **Docs site dependency hygiene & WCAG 2.2 AA (`site/`, [#21](https://github.com/mcp-tool-shop-org/gpu-container/pull/21)):** Upgraded `@mcptoolshop/site-theme` to `2.4.1`, cleared `site/` audit advisories (`0` vulnerabilities, superseding `#20`), wrapped the handbook pipeline Unicode diagram in an accessible `<figure role="img">` + `<figcaption>`, added WCAG 2.2 AA light/dark Starlight palettes, raised `--color-edge` to `#71717a`, enforced 320px reflow and `>= 24px` targets, and added keyboard-scrollable code/table regions and accessible Search shortcut `<kbd>`.

### Performance
- **Pre-indexed `CalibrationModel.estimate()` (`gpu_container/planner/calibration.py`, [#22](https://github.com/mcp-tool-shop-org/gpu-container/pull/22)):** Indexed per-regime sorted offload curves and spread bounds (`_RegimeIndex`) with `bisect_left` lookup (`2,821x` faster queries over 5,000 points with bit-for-bit identical estimates).
- **Immediate child-exit wakeup in `watchdog.supervise()` (`gpu_container/watchdog.py`, [#22](https://github.com/mcp-tool-shop-org/gpu-container/pull/22)):** Replaced blind `time.sleep` waits with `proc.wait(timeout=wait_s)` when using the default clock, cutting immediate-exit latency from `~2000ms` to `46.85ms`.

## [0.1.5] - 2026-12-08

### Security
- **OpenSSF Scorecard & Best Practices hardening**: SHA-pinned GitHub Actions, added explicit minimal workflow permissions (`permissions: {}` at top level, scoped per job), `persist-credentials: false` on checkouts, non-root `Dockerfile` hardening, `SECURITY.md` / `CONTRIBUTING.md` updates, OpenSSF Scorecard workflow (`scorecard.yml`), and OpenSSF Best Practices passing badge.
- **Supply-chain pinning & dependency security**: Committed `uv.lock` and `npm/package-lock.json`, configured Dependabot (`.github/dependabot.yml`), pinned `pypa/gh-action-pypi-publish` to its `v1.14.3` commit, and updated `site/` dependencies (`astro` 7.4.12, `devalue` >= 5.9.3, `postcss-selector-parser` 7.1.6 override, and lockfile updates for `sharp`, `source-map-js`, `http-cache-semantics`, and `smol-toml`).
- **Fuzzing & strict input validation**: Added `fuzz/fuzz_gpu_container.py` and `tests/test_fuzz_corpus.py` with corpus coverage across profiler, planner, receipt, and watchdog parsers, and hardened error handling across CLI and core modules.

### Changed
- **CI & repository tooling**: Upgraded GitHub Actions off the deprecated Node 20 runtime, collapsed duplicate push/PR concurrency runs, migrated `site/` to Astro 7, adopted the Atlas repository map (`@dogfood-lab/atlas@1.28.0`) with CI map verification, and added `pip-audit` + `npm audit` gates.

## [0.1.4] - 2026-06-08

### Fixed
- **npm provenance source link** now resolves to the launcher's `npm/` subdirectory — added `repository.directory: "npm"` to the launcher `package.json`. Cosmetic only: the 0.1.3 attestation was already valid (`npm audit signatures` passes); this points npm's provenance "source" link at the real package folder instead of the repo root.

### Changed
- **Release pipeline** now verifies the launcher's pinned binary `version` + `tag` (`npm/bin/gpu-container.js`) match the release tag before publishing — closing a gap where bumping the package version alone could publish a launcher that downloads the *previous* release's binaries (CI stayed green because it only gated `pyproject.toml` + `npm/package.json`).

## [0.1.3] - 2026-06-04

### Fixed
- **Release pipeline:** `release-binaries` downloaded *all* run artifacts, which since the Docker job emits a `.dockerbuild` build-record meant it tried (and reliably failed) to download that artifact — blocking the binary upload + the npm publish in 0.1.2. Now scoped to `pattern: binary-*`. First release on the fixed pipeline; carries the first-class npm README from 0.1.2.

### Changed
- **npm package README** is now first-class — logo, badges, full content, and 8-language translations (it was a thin stub through 0.1.1).

## [0.1.2] - 2026-06-04

### Changed
- **npm package README** rewritten (logo, badges, content, translations). *Pipeline note: PyPI + Docker published, but the binary-upload + npm jobs were blocked by the `.dockerbuild` artifact-download bug above; superseded by 0.1.3.*

## [0.1.1] - 2026-06-04

First **complete** beta (all four channels: PyPI · npm · Docker/ghcr · GitHub Release binaries).

### Fixed
- Standalone PyInstaller binary + npm launcher: the unified `gpu-container` entry used a relative import (`from . import …`) that raises *"attempted relative import with no known parent package"* in a frozen binary (it works under `python -m`, the trap). Switched to an absolute import so `gpu-container <command>` runs from the binary. 0.1.0 shipped to PyPI + Docker, but the binary smoke test correctly gated out the binaries + npm launcher; 0.1.1 ships them.

## [0.1.0] - 2026-06-04

Initial public beta — PyPI + Docker (the binaries + npm launcher land in 0.1.1).

### Added
- **Hardware + model profiler** (`gpu-container-profile`) — measured PCIe H2D/D2H, NVMe sequential + random-QD1, pinnable-RAM ceiling, CPU RAM bandwidth (all measured in-container, `None`-not-guess); closed-form model param-split (expert vs always-resident) and KV growth.
- **Placement planner** (`gpu-container-plan`) — minimal llama.cpp `--n-cpu-moe N` to fit VRAM, a roofline ceiling **and** a calibrated forecast band, and an honest ship/refuse verdict at the >1 tok/s floor.
- **Receipt + recalibration loop** (`gpu-container-receipt`) — pairs a `llama-bench` run with the plan's forecast, records realized efficiency / within-band, and writes a calibration point back so the next plan is calibrated. The verifier is a real GPU run, a different mechanism than the planner's math.
- **Routing de-risk gate** (`gpu-container-concentration`) — scores expert-routing concentration (`hot_frac_for_coverage`, `concentration_score`) from an activation trace or a `llama-imatrix` capture, to decide whether per-expert caching is worth building. Backed by [ADR-0001](docs/decisions/0001-per-expert-cache-build-vs-upstream.md).
- **Rig-safety watchdog** (`gpu-container-watchdog`) — polls GPU power/temp/VRAM (worst-case across all GPUs) + host memory against thresholds; emits ok/warn/abort (exit 0/5/7). A **supervisor mode** (`run -- <cmd>`) launches a GPU job as a child, polls in parallel, and aborts on a breach via `kill-job` (soft) or `wsl-shutdown` (catastrophic). Peak metrics export to the receipt (`--peaks-out` → `--peaks`) prove a run stayed inside the safe envelope. Shipped `watchdog.example.json`; `mem_source` tags host vs WSL2 VM; `--log` JSONL trajectory.
- **Docs** — `docs/cli.md` (CLI reference), `docs/quickstart.md` (end-to-end walkthrough), `docs/derisk-concentration.md` (the de-risk methodology), `docs/architecture.md`, `docs/features.md`, `docs/moe-lane-architecture.md`, `docs/feasibility.md`, ADR-0001.

### Fixed
- Planner emits `-fa on` (current llama.cpp rejects a value-less `-fa`).
- Receipt: the safety-envelope verdict no longer clobbers the throughput `within_band` verdict (independent fields).

### Notes
- Runtime support: **llama.cpp** is the integrated backend; the placement math is backend-agnostic and vLLM/Accelerate/ExLlamaV2/TensorRT-LLM are designed targets.
- Per-expert tiering is gated behind the de-risk gate + the upstream llama.cpp `#20757` mechanism (ADR-0001); the per-layer hot tier ships today.
