# Contributing to gpu-container

Contributions to `gpu-container` are welcome. Keep changes focused, offline-testable without requiring a live GPU or Docker daemon, and free of private fixtures, tokens, or home paths.

## Development Setup

Requirements:
- Python 3.11 or 3.12 (`requires-python = ">=3.10"`, locked for `>=3.11` via `uv.lock`)
- [`uv`](https://docs.astral.sh/uv/) for locked environment management
- Node.js 22+ (for the `npm/` launcher checks, `site/`, and Atlas boundary checks)

```bash
git clone https://github.com/mcp-tool-shop-org/gpu-container.git
cd gpu-container
uv sync --frozen --dev --group ci --extra host
```

## Linting, Testing, and Verification

Run lint, tests, and the verification gate before opening a pull request:

```bash
uv run --no-sync ruff check .
uv run --no-sync pytest -W error
uv run --no-sync python scripts/verify.py
uv run --no-sync python scripts/gen_calibration_seed.py --check
```

Run dependency vulnerability scans and npm checks:

```bash
uv run --no-sync pip-audit --strict .
(cd npm && npm ci --ignore-scripts && npm audit --audit-level=high && npm pack --dry-run)
(cd site && npm ci --ignore-scripts && npm audit --audit-level=high)
```

Run the Atheris fuzz harness deterministic CPU corpus and regression tests:

```bash
uv run --no-sync pytest -W error tests/test_fuzz_corpus.py
```

If you add or reorganize top-level directories, update `atlas/boundaries.yaml` and regenerate/verify the map:

```bash
npx --yes @dogfood-lab/atlas@1.28.0 check
```

## Security and Privacy Rules

- **Never commit tokens, credentials, model weights, or home paths.**
- **Keep `uv.lock`, `npm/package-lock.json`, and `site/package-lock.json` in sync** with dependency changes.
- **Keep version surfaces aligned:** `pyproject.toml`, `gpu_container/__init__.py`, `npm/package.json`, and `npm/bin/gpu-container.js` must stay consistent.
- **Report vulnerabilities privately:** See [SECURITY.md](SECURITY.md) or open a [private security advisory](https://github.com/mcp-tool-shop-org/gpu-container/security/advisories/new).

## Pull Request Process

1. Branch from `main` and keep changes scoped to one concern.
2. Add or update unit tests in `tests/` for bug fixes and new behavior.
3. Ensure `ruff check .`, `pytest -W error`, `pip-audit --strict .`, `atlas check`, and all GitHub Actions checks pass cleanly.
