# Security Audit Report — Lyrica

- **Timestamp**: 2026-12-20
- **Repository**: `Lyrica-2-experiment` (`2.0.0b1`, base commit `9b74a55`)
- **Mode**: Read-only audit of `src/` + Phase 4 security hardening verification (no secret values printed, no commits/pushes)

---

## Check Status Summary

| Check | Status | Notes |
|---|---|---|
| Tracked secret files (`.env`, `data/admin_key`, keys) | PASS | 0 tracked via `git ls-files`; both covered by `.gitignore` |
| Regex secret scan (API keys, private keys, tokens) | PASS | 0 matches in tracked files via `git grep -l` |
| Hardcoded URL credentials scan | PASS | Only docstring example `http://user:pass@host:port` in `src/proxy_manager.py:40` |
| `.gitignore` & `.env.example` hygiene | PARTIAL | Secret/runtime paths ignored; `.env.example:46` still lists `TRUST_PROXY=0` without documenting `TRUSTED_PROXIES` |
| Phase 4 security remediations | PASS | All P1/P2 assigned fixes implemented & syntax/regression verified |
| Static security lint (`bandit`) | NOT TESTED | CLI not installed locally; enforced in CI (`.github/workflows/ci.yml`) |
| Dependency CVE scan (`pip-audit`) | NOT TESTED | CLI not installed locally; enforced in CI (`.github/workflows/ci.yml`) |
| Secret history scan (`gitleaks`) | NOT TESTED | CLI not installed locally; enforced in CI & `.pre-commit-config.yaml` |
| Runtime dependency pinning & lockfile | PARTIAL | 4 exact pins, 9 `>=` ranges in `requirements.txt`; no lockfile/hashes |

---

## Secret Protection Audit

- **`.gitignore` coverage**: Ignores `.env`, `*.env`, `.lyrica.config`, `data/`, `cache/`, `cache_data/`, `cookies.txt`, `*_auth.json`, `*.credentials`, `*.token`, `security/*.key`, `security/*.pem`, `security/*.p12`.
- **`.env.example`**: Contains only blank placeholders for `GENIUS_TOKEN`, `MUSIXMATCH_TOKEN`, `APPLE_MUSIC_DEVELOPER_TOKEN`, `APPLE_MUSIC_USER_TOKEN`, `GROQ_API_KEY`, `REDIS_URL`, `ADMIN_KEY`, and `PROXY_URL`. No real credentials present.
- **Working tree & recent history (`git log -n 20`)**:
  - `git ls-files` confirmed `.env`, `data/admin_key`, `*.pem`, `*.key`, `data/provider_index.sqlite`, and `data/provider_state.json` are **not** tracked.
  - Note: local `data/admin_key` exists on disk (gitignored); contents were never read or printed.
  - Note: `.dockerignore` updated in Phase 4 to exclude `data/` and `logs/` so local runtime state cannot be baked into Docker images.
- **Regex scan scope**: Tracked files scanned with `git grep -l` for `gsk_...`, AWS `AKIA...`, PEM private keys, `ghp_...`, Slack `xox...`, and `scheme://user:pass@` URLs. **0 secret leaks found.**

---

## Dependency Audit

### `requirements.txt` (Runtime)

| Package | Spec | Pinning | Risk / Compatibility Notes |
|---|---|---|---|
| `fastapi` | `>=0.115` | Loose | Keep patched; verify Starlette transitive CVEs via `pip-audit` |
| `uvicorn[standard]` | `>=0.32` | Loose | Pulls `uvloop`, `httptools`, `websockets`, `watchfiles` |
| `httpx` | `==0.28.1` | Pinned | Async client used across fetchers |
| `orjson` | `>=3.10.0` | Loose | Optional C accelerator; stdlib `json` fallback |
| `rapidfuzz` | `>=3.9.0` | Loose | Optional C++ matcher; `difflib` fallback |
| `python-dotenv` | `==1.2.2` | Pinned | Development `.env` loader |
| `pyyaml` | `>=6.0` | Loose | Used with `yaml.safe_load` (`src/sources/lrclib_fetcher.py:60`) |
| `syncedlyrics` | `==1.0.1` | Pinned | Pulls `requests` and `beautifulsoup4` transitively |
| `selectolax` | `>=0.3.21` | Loose | Required only for `melon`; **not installed** in local env |
| `lxml` | `>=5.0.0` | Loose | Hardened `XMLParser` applied in `apple_music_fetcher.py` |
| `groq` | `==1.6.0` | Pinned | Lazy-imported LLM SDK |
| `redis` | `>=5.0.0` | Loose | Optional L2 client; **not installed** in local env |
| `hiredis` | `>=2.3.2` | Loose | Optional C parser for `redis-py` |

### `requirements-dev.txt` (Dev / CI)

| Package | Spec | Pinning | Notes |
|---|---|---|---|
| `pytest` | `>=8.0` | Loose | Test runner |
| `pytest-asyncio` | `>=0.24` | Loose | **Not installed** locally (2 tests skipped) |
| `ruff` | `>=0.6` | Loose | **Not installed** locally; CI-enforced |
| `vulture` | `>=2.11` | Loose | Dead-code check (`scripts/check_dead_code.py`) |
| `requests` | `>=2.31` | Loose | Dev/test only (never used in `src/`) |

**Reproducibility gap**: No lockfile (`requirements.lock` / `uv.lock` / hashes). Generate a hash-pinned lockfile before high-assurance deployments.

---

## Mitigated Findings (Phase 4)

1. **Redis error leakage on public endpoints** (`src/cache.py:1039-1040`): `cache_stats()` now logs raw Redis exceptions at debug level and returns `"error": "unavailable"` publicly.
2. **Plaintext `ADMIN_KEY` stdout logging** (`src/config.py:40,52`, `src/cli.py:85`): Removed secret echo; logs only `key_file` path / `.env` storage message.
3. **CLI `import` unchecksummed archive members** (`src/cli.py:203-218`): Rejects unreadable/non-dict `manifest.json` and requires `set(checksums) == set(members) - {"manifest.json"}`.
4. **Incomplete URL credential redaction** (`src/core/providers.py:70,77`): Broadened `_URL_AUTH_RE` to cover `socks5h://`, `redis://:pass@`, `rediss://`, and token-only URLs (`https://tok@host`).
5. **`X-Forwarded-For` leftmost-IP spoofing** (`src/api/deps.py:66-82`): Walks `X-Forwarded-For` right-to-left when peer is in `TRUSTED_PROXIES`, selecting the rightmost untrusted valid IP.
6. **`CF-IPCountry` spoofing guard** (`src/api/lyrics.py:321-324`): Requires `_is_trusted_proxy(peer)` before trusting `CF-IPCountry`.
7. **Proxy credentials in query string** (`src/api/admin.py:140-175`): Removed `?proxy=` fallback on `/v2/proxy/set` and `/v2/proxy/remove` (JSON body only); added `ADMIN_AUTH` metadata to hidden `POST /v2/proxy/remove`.
8. **Groq prompt-injection framing & error redaction** (`src/groq_processor.py`): Wrapped lyrics in `<lyrics>...</lyrics>` tags with literal-data system instructions; passed logged exceptions through `redact()`.
9. **Hardened `lxml` TTML parser & HTTPS upgrade**: `XMLParser(resolve_entities=False, no_network=True, dtd_validation=False, load_dtd=False, huge_tree=False)` in `src/sources/apple_music_fetcher.py`; `https://search.kuwo.cn/r.s` in `src/sources/kuwo_fetcher.py`.
10. **Container hardening**: Added `data/` and `logs/` to `.dockerignore` and `security_opt: [no-new-privileges:true]` to `docker-compose.minimal.yml`.

---

## Residual Risks (Deferred P2/P3)

- **No local CVE/secret-history scan**: `pip-audit`, `gitleaks`, and `bandit` are not installed locally — must be run in CI before release.
- **Unpinned dependency ranges**: 9/13 runtime deps in `requirements.txt` use `>=` without a lockfile or hashes.
- **Admin `proxy_set` loopback/private targets** (`src/proxy_manager.py:56-66`): Validates scheme/host/port only (admin-authenticated SSRF/misconfig risk).
- **Per-worker in-memory rate limit & admin lockout** (`src/api/deps.py:24`, `src/api/admin.py:35-36`): Process-local; effective limits scale with worker count and reset on restart.
- **Inconsistent `403` vs `401` on admin auth failure** (`src/api/admin.py:96`).
- **CSP inline allowances on `/admin/status` & external CDN assets in `templates/index.html:8-9`**: `/admin/status` uses `'unsafe-inline'` strictly on that route; `/app` still references external Google Fonts/FontAwesome without SRI (and `static/script.js:26` hardcodes `http://127.0.0.1:9999`).
- **Compose Redis auth** (`docker-compose.yml:46-62`): Redis has no `--requirepass` (internal bridge network only, no published ports).
- **Security headers**: Missing `Strict-Transport-Security` (when served over HTTPS) and `Permissions-Policy`.
- **Docs drift**: `.env.example` does not yet document `TRUSTED_PROXIES` (`openapi.json` already regenerated after `?proxy=` removal).
