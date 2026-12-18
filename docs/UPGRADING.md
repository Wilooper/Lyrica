# Upgrading Lyrica

## v2.0.0b1 (Cache v8 & Self-Hosting Overhaul)

1. **Default Port**: Unified on `PORT=7860` across `run.py`, `Dockerfile`, and `docker-compose.yml` (previously `9999` in `run.py`).
2. **Data Directory**: All persistent files (`cache_data/`, `provider_index.sqlite`, `provider_state.json`, `admin_key`) now live under `LYRICA_DATA_DIR` (`./data` locally, `/data` in Docker). Explicit `CACHE_DIR` continues to override the cache location.
3. **Cache Version (`v8`)**: Raw cache keys are now song-identity-only. To migrate an existing disk cache without starting cold, run:
   ```bash
   python -m src.cli migrate-cache
   ```
4. **Redis Policy**: Switch Redis from `allkeys-lru` to `volatile-lru` so `lyrica:prov:*` provider health/hold keys are never evicted under memory pressure. Run `python -m src.cli doctor` to verify.
5. **Removed Endpoints**:
   - `/api/jiosaavn/search` and `/api/jiosaavn/play` now return `410 Gone` (Lyrica is lyrics-only).
   - Documented-but-unimplemented `mood` / sentiment parameters have been removed from docs.
6. **Config Validation**: Add `config_version = 2` to `.lyrica.config` `[general]` and validate with:
   ```bash
   python -m src.cli check
   ```
