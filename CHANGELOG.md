# Changelog

## Unreleased

### Removed
- **JioSaavn endpoints (`/api/jiosaavn/search`, `/api/jiosaavn/play`)**: Replaced with `410 Gone` stubs (hidden from `/docs`) because Lyrica is a lyrics-only API. *(TODO: delete the 410 stubs in the next release.)*
- **Mood / sentiment analysis**: Removed the unused `src/sentiment_analyzer.py` module, `textblob` dependency, and stale mood/sentiment documentation claims.
- **Dead dependencies & Flask-era leftovers**: Removed `ffmpeg` from the Docker runtime image, `tenacity`, `python-multipart`, `anyio` pin, `jinja2` template dependency, `security/`, `src/utils.py`, `scripts/parse_flask_routes.py` (replaced by `scripts/dump_openapi.py`), and applied `.patch` files.
