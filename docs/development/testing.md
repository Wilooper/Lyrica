# Testing & Quality Gate

Lyrica uses `pytest` for unit and integration tests, a cross-platform quality runner (`scripts/quality.py`), pre-commit hooks, GitHub Actions CI, and a Grafana k6 suite in `tests/`.

## Pytest Suite (`Test/`)

Run the full suite:

```bash
python -m pytest Test/ -q
```

Run a specific file or test:

```bash
python -m pytest Test/test_swarm_fixes.py -q
python -m pytest Test/test_hardening.py -q
```

Optional integration tests that hit live providers are skipped unless opted in:

```bash
LYRICA_RUN_INTEGRATION=1 python -m pytest Test/test_real_genius.py -q
```

## Unified Quality Gate (`scripts/quality.py`)

```bash
python scripts/quality.py          # local mode: skips missing optional tools
python scripts/quality.py --strict # CI mode: fails if any tool is missing or fails
```

Checks included:

| Check | Required | Tool |
|-------|----------|------|
| Bytecode compilation | Mandatory | `python -m compileall` |
| Unit & API tests | Mandatory | `pytest Test/ -q` |
| Documentation links & fences | Mandatory | `python scripts/verify_docs.py` |
| Lint | Optional / CI | `ruff check src Test scripts` |
| Formatting | Optional / CI | `ruff format --check src Test scripts` |
| Type checking | Optional / CI | `mypy src` |
| Security SAST | Optional / CI | `bandit -q -r src -ll` |
| Dependency audit | Optional / CI | `pip-audit -r requirements.txt` |
| Secret scanning | Optional / CI | `gitleaks detect --no-banner` |

### `Makefile` Shortcuts

```bash
make quality
make quality-strict
make test
make lint
make format
make security
make docs
```

## Pre-Commit & CI

- `.pre-commit-config.yaml` runs `pre-commit-hooks` (`trailing-whitespace`, `check-merge-conflict`, `detect-private-key`, `check-yaml`), `ruff` / `ruff-format`, and `gitleaks`.
- `.github/workflows/ci.yml` runs on `pull_request` and `push` to `main`, `v2-beta-rollout`, and `swarm/**` with least-privilege `permissions: contents: read`. It installs dependencies, runs compile/lint/format/mypy/pytest/verify_docs/bandit/pip-audit, performs an app startup smoke check, and runs `gitleaks`.

## Benchmarks

### Local Mock Benchmark (`Test/benchmark_p0_mock.py`)

Measures cold miss, L3 disk hit, and L1 hit latency (p50/p95/p99) at concurrency 1, 50, and 200 plus RSS — never hits live providers:

```bash
python Test/benchmark_p0_mock.py
```

Or use the CLI benchmark helper:

```bash
python -m src.cli bench
```

### k6 Load & Security Suite (`tests/`)

The `tests/` directory contains Grafana k6 scripts for load and security testing against a running local instance. Run them only against your own test server (never third-party providers).

## OpenAPI Export & Dead-Code Check

```bash
python scripts/dump_openapi.py      # regenerates openapi.json from create_app().openapi()
python scripts/verify_docs.py       # checks markdown links, images, and code fences
python scripts/check_dead_code.py   # runs vulture with vulture_whitelist.py
```
