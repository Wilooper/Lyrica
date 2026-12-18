# Lyrica Grafana k6 Load & Security Test Suite

This directory contains [Grafana k6](https://k6.io/) test scripts for benchmarking Lyrica's API, individual lyrics providers, concurrency backpressure, and security controls.

---

## Test Files

| Script | Purpose |
|---|---|
| `k6/config.js` | Shared `BASE_URL`, `ADMIN_KEY`, song fixtures, and URL helpers |
| `k6/smoke.js` | Quick 1-VU sanity check across `/health`, `/health/ready`, `/v2/capabilities`, `/v2/lyrics`, `/cache/stats` |
| `k6/full_api.js` | Ramping load test across all public API endpoints (`p50`/`p90`/`p95` thresholds) |
| `k6/sources_benchmark.js` | Benchmarks every loaded provider from `/v2/capabilities` with `source` tags |
| `k6/security_checks.js` | Verifies security headers, `bad_fields`, `bad_language`, and admin `?key=` rejection |
| `k6/stress_spike.js` | 60-VU spike test verifying `/health` stays fast while `/v2/lyrics` returns `503` backpressure |

---

## 1. Start the Lyrica Server

Disable the 15-RPM per-IP rate limiter when running load benchmarks:

```bash
# PowerShell
$env:LYRICA_RATELIMIT_ENABLED="false"
uvicorn src.asgi:app --host 0.0.0.0 --port 5002
```

```bash
# Linux / macOS
LYRICA_RATELIMIT_ENABLED=false uvicorn src.asgi:app --host 0.0.0.0 --port 5002
```

---

## 2. Run k6 Tests

### Option A: Local `k6` CLI (with built-in live Grafana Web Dashboard)

```bash
# Quick smoke check
k6 run tests/k6/smoke.js

# Full API load test with built-in live web dashboard at http://127.0.0.1:5665
K6_WEB_DASHBOARD=true k6 run -e BASE_URL=http://127.0.0.1:5002 tests/k6/full_api.js

# Benchmark every source individually
k6 run -e BASE_URL=http://127.0.0.1:5002 tests/k6/sources_benchmark.js

# Security & validation checks
k6 run -e BASE_URL=http://127.0.0.1:5002 tests/k6/security_checks.js

# Stress & /health responsiveness test
k6 run -e BASE_URL=http://127.0.0.1:5002 tests/k6/stress_spike.js
```

### Option B: Stream to Grafana via Prometheus Remote Write

```bash
K6_PROMETHEUS_RW_SERVER_URL=http://localhost:9090/api/v1/write \
k6 run -o experimental-prometheus-rw tests/k6/full_api.js
```

### Option C: Run via Docker (no local k6 install required)

```bash
docker run --rm --network host -v "${PWD}/tests:/tests" grafana/k6 run /tests/k6/full_api.js
```

### Option D: Grafana Cloud k6

```bash
k6 login cloud --token <YOUR_GRAFANA_CLOUD_TOKEN>
k6 cloud tests/k6/full_api.js
```
