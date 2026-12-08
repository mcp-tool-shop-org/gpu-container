# gpu-container: how it works

Mapped at 2026-12-08 from commit 8c1aa33 by Atlas 1.28.0.

## What this is

11 parts, mostly Python (36 files), JavaScript (3), CSS (2), TypeScript (2) and Astro (1). Work enters through 11 doors; CI and Release each reach 5 parts, and CI is followed because a pull request goes through it. It publishes to PyPI, gpu-container to npm, and a container image. It deploys a site to GitHub Pages. People run gpu-container, gpu-container-concentration, gpu-container-plan, gpu-container-profile, gpu-container-receipt and gpu-container-watchdog.

## What changed since 2026-12-05 (eb1e7fb)

- fuzz now imports gpu_container.
- tests now imports fuzz.
- CI's pull request trigger no longer names `.github/workflows/**`, `atlas/**`, `gpu_container/**`, `pyproject.toml`, `scripts/**`, `site/astro.config.mjs`, `site/package-lock.json`, `site/package.json` and `tests/**`.
- CI's push trigger now also names `Dockerfile`, `fuzz/**`, `main`, `npm/bin/**`, `npm/package-lock.json`, `npm/package.json` and `uv.lock`.
- CI now also runs scripts/gen_calibration_seed.py.
- And 6 more changes to doors.
- CHANGELOG.md is now read by .github/workflows/release.yml.
- fuzz is a new part, drawn from `fuzz/**`.
- 8 files added and 29 changed content, across 7 parts.

## What comes in

1. **CI.** On a pull request; on a push to main touching 15 paths; or by hand. Runs gpu_container/watchdog.py, scripts/gen_calibration_seed.py, scripts/verify.py and 11 more; checks gpu_container/, npm/bin/gpu-container.js, fuzz/ and 3 more.
2. **Release.** When a tag matching `v*.*.*` is pushed; or by hand. Runs tests/; checks gpu_container/, fuzz/ and scripts/. On a run by hand with dry_run false, it also runs gpu_container/profiler/cli.py; builds gpu_container/__main__.py; packs LICENSE, README.md, pyproject.toml and 1 more into an image.
3. **Deploy site to GitHub Pages.** On a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
4. **OpenSSF Scorecard.** On a `branch_protection_rule` event; on a schedule (`41 17 * * 1`), Monday at 17:41 UTC; or by hand. Runs no file this map can see.
5. **gpu-container** (a command people run, from npm/package.json). Runs npm/bin/gpu-container.js.
6. **gpu-container** (a command people run, from pyproject.toml). Runs gpu_container/__main__.py.
7. **gpu-container-concentration** (a command people run). Runs gpu_container/planner/concentration_cli.py.
8. **gpu-container-plan** (a command people run). Runs gpu_container/planner/cli.py.
9. **gpu-container-profile** (a command people run). Runs gpu_container/profiler/cli.py.
10. **gpu-container-receipt** (a command people run). Runs gpu_container/planner/receipt_cli.py.
11. **gpu-container-watchdog** (a command people run). Runs gpu_container/watchdog.py.

## What happens through CI

1. The workflow runs gpu_container/watchdog.py in gpu_container, scripts/gen_calibration_seed.py and scripts/verify.py in scripts, and tests/ in tests; it checks fuzz/ in fuzz, gpu_container/ in gpu_container, npm/bin/gpu-container.js in npm and scripts/ in scripts.
   1. Inside scripts/gen_calibration_seed.py, `main` does, in order: `schema.py` (gpu_container, 5 steps), `analyze_config`, `plan_llama_cpp` and `CalibrationPoint`.
   2. **`plan_llama_cpp`** (gpu_container) runs, in order: `bytes_per_weight`, `non_expert_bytes_per_weight` and `PlacementPlan`.

## Who reads the results

CI writes nothing this map can see.

## The other doors

**Release** runs tests/, checks gpu_container/, fuzz/ and scripts/, runs gpu_container/profiler/cli.py and packs LICENSE, README.md, pyproject.toml and 1 more into an image (on a run by hand, only with dry_run false), builds gpu_container/__main__.py into binaries for darwin-arm64, linux-x64 and win-x64 and uploads them to the release, and publishes to PyPI, gpu-container to npm, and a container image, and creates a GitHub release, (on a run by hand, only with dry_run false).

**Deploy site to GitHub Pages** runs site/astro.config.mjs and site/src/, and deploys the site.

**OpenSSF Scorecard** runs no file this map can see and uploads a SARIF report to code scanning.

**gpu-container** (a command people run, from npm/package.json) runs npm/bin/gpu-container.js.

**gpu-container** (a command people run, from pyproject.toml) runs gpu_container/__main__.py.

**gpu-container-concentration** (a command people run) runs gpu_container/planner/concentration_cli.py.

**gpu-container-plan** (a command people run) runs gpu_container/planner/cli.py.

**gpu-container-profile** (a command people run) runs gpu_container/profiler/cli.py.

**gpu-container-receipt** (a command people run) runs gpu_container/planner/receipt_cli.py.

**gpu-container-watchdog** (a command people run) runs gpu_container/watchdog.py.

## What breaks what

- **gpu_container** is imported by 2 parts (fuzz, scripts), and by 1 more only from tests, is run as a child process by 1 part (scripts), and sits on the path of 8 doors.
- **tests** is run as a child process by 1 part (scripts) and sits on the path of 2 doors.
- **fuzz** is imported only from tests, by 1 part (tests), and sits on the path of 2 doors.
- **npm** is imported by no other part and sits on the path of 2 doors.
- **scripts** is imported by no other part and sits on the path of 2 doors.

## What tends to change together

No two source files changed together often enough to name.

Window: 180 days; a pair counts from 3 shared commits, since the window holds fewer than 30 qualifying commits.

## What no test touches

- **npm** is imported by no test.
- **scripts** is imported by no test.

## Written but never read

No place this map can see is written, so none goes unread.

## Helpers that look duplicated

No two parts export a helper that looks alike.

## Generated, never hand-edited

Nothing in this repository writes to a tracked place this map can see.

## Hand-authored

People write .claude/, .github/, docs/, the repository root and site/. The data in assets/ is written by no code this map names; 4 writes with paths built at run time may land here.

## Where to start

.github/workflows/ci.yml → gpu_container/watchdog.py → gpu_container/errors.py

Read those in order to follow one pull request end to end.

## What this map cannot see

- 2 imports could not be resolved: `.claude/hooks/pre-tool-use.mjs` imports `../../E:/AI/role-os/src/hooks.mjs`, which is not in this repository; `gpu_container/__main__.py` imports a path built at run time.
- 4 writes and 5 reads use paths built at run time and are not named here.
- 11 writes and 12 reads go to a path their caller passes, not to this repository.
- Statistics confidence is low: fewer than 30 qualifying commits in the window, and fewer than 25 source files reach 10 revisions.

Regenerate with `npx --yes @dogfood-lab/atlas map`.
