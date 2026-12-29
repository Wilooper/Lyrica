# Adding a Lyrics Provider to Lyrica v2

Adding a provider requires **one new file**, **one registration line**, and **saved test fixtures**. You do **not** edit `src/manager/`, `src/manager/http.py`, `src/service/`, or `src/api/`.

## Layer rules
Files in `src/providers/` may import **only**:
- Python standard library (`re`, `json`, `html`, `urllib.parse`, etc.)
- `src/providers/contract.py`

Never import `matching/`, `manager/`, `service/`, `infra/`, `api/`, `os.getenv`, `redis`, or create `httpx.AsyncClient` inside `src/providers/`. This is enforced automatically by `Test/test_layer_boundaries.py`.

## Step 1 — Create `src/providers/example.py`

```python
from __future__ import annotations

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)


class ExampleProvider:
    name = "example"
    sequence_id = 99
    tiers = frozenset({"line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(
            "https://api.example.com/search",
            params={"q": f"{query.song} {query.artist}".strip()},
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        try:
            items = resp.json().get("results") or []
        except Exception as exc:
            raise ProviderBadResponse(f"Example invalid JSON: {exc}") from exc
        return [
            Candidate(
                id=str(item["id"]),
                title=str(item.get("title") or ""),
                artists=(str(item["artist"]),) if item.get("artist") else (),
                duration_ms=int(item["duration_ms"]) if item.get("duration_ms") else None,
            )
            for item in items[:5]
            if item.get("id")
        ]

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(f"https://api.example.com/lyrics/{candidate.id}", allow_404=True)
        if resp.status_code == 404:
            return None
        text = (resp.json().get("lyrics") or "").strip()
        if not text:
            return None
        return RawLyrics(text=text, tier="plain", source_meta={"song_id": candidate.id})
```

### Credentials & proxies
- If your provider needs an API key, declare a `CredentialSpec(name=..., env_vars=(...), allowed_hosts=(...), header=..., scheme="Bearer", required=False|True)` on `credentials`. `ScopedHttp` injects it **only** on `allowed_hosts`.
- Set `proxy_default = True` only for unofficial sources known to block datacenter IPs; leave `False` for open APIs (`lrclib`, `unison`, etc.).

## Step 2 — Register in `src/providers/registry.py`
Add `ExampleProvider()` to `ALL_PROVIDERS`.

## Step 3 — Add saved fixtures & tests
Add sanitized fixtures under `Test/fixtures/providers/captures/` (secrets/cookies redacted, lyric lines replaced with placeholders) and replay them through `ExampleProvider` in `Test/`.
