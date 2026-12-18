# Self-Hosting Lyrica

Lyrica runs with **zero required configuration** (no `.env`, no Redis, no tokens). It listens on port `7860` by default and stores all persistent state (disk cache, SQLite routing index, provider health, auto-generated `admin_key`) in `LYRICA_DATA_DIR` (`./data` locally, `/data` in Docker).

---

## 1. Local Python (`pip` + `python run.py`)

```bash
git clone https://github.com/Wilooper/Lyrica.git
cd Lyrica
pip install -r requirements.txt
python run.py
```

Optional interactive setup wizard and diagnostics:
```bash
python -m src.cli init          # creates .env (mode 600) and .lyrica.config
python -m src.cli doctor        # checks Python, packages, disk, Redis, tokens, reachability
```

---

## 2. Docker Minimal (Single Container)

```bash
docker compose -f docker-compose.minimal.yml up -d
```

- Exposes `http://localhost:7860`
- Mounts `/data` on a named volume (`lyrica-data`) with `read_only: true`
- Auto-detects hardware profile (`low` < 512 MB, `balanced` < 2 GB, `high` >= 2 GB)

---

## 3. Docker + Redis (Multi-Worker / Shared L2 Cache)

```bash
docker compose --profile redis up -d
```

Set `REDIS_URL=redis://redis:6379/0` in `.env` (or environment). Compose configures Redis with `--maxmemory-policy volatile-lru` so cache entries evict safely while persistent `lyrica:prov:*` provider health/hold state is preserved.

---

## Serverless / Read-Only Filesystems (Vercel, etc.)

Serverless platforms have no persistent local disk:
1. Set `REDIS_URL` (e.g. Upstash) so L2 cache, provider state, and the routing index (which falls back from SQLite to Redis hashes `lyrica:idx:*`) persist across invocations.
2. Background tasks (startup warm-up, stale-while-revalidate refresh, batched index writes) may be cut short when the function freezes.
