"""Standalone probe for Better Lyrics API (api.betterlyrics.org).

Usage:
    python Test/standalone/probe_better_lyrics.py
"""

import asyncio
import json
import os
import httpx

URL = "https://api.betterlyrics.org/getLyrics"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}
SONGS = [
    ("Coldplay", "Yellow"),
    ("The Weeknd", "Blinding Lights"),
    ("Billie Eilish", "bad guy"),
    ("Taylor Swift", "Cruel Summer"),
    ("Arijit Singh", "Tum Hi Ho"),
]


async def main() -> None:
    api_key = (os.getenv("BETTER_LYRICS_API_KEY") or "").strip()
    hdrs = {**HEADERS, "X-API-Key": api_key} if api_key else HEADERS
    async with httpx.AsyncClient(timeout=15.0) as client:
        for artist, song in SONGS:
            r = await client.get(URL, params={"a": artist, "s": song}, headers=hdrs)
            print(f"\n=== {artist} - {song} -> HTTP {r.status_code} ===")
            try:
                data = r.json()
                keys = list(data.keys()) if isinstance(data, dict) else type(data).__name__
                print("Keys:", keys)
                if isinstance(data, dict):
                    meta = {k: v for k, v in data.items() if k not in ("ttml", "lyrics", "text")}
                    print("Non-lyric fields:", json.dumps(meta, ensure_ascii=False))
                    raw = data.get("ttml") or data.get("lyrics") or data.get("text") or ""
                    print("Lyric length:", len(raw), "Sample:", repr(raw[:220]))
            except Exception as exc:
                print("Non-JSON:", exc, repr(r.text[:200]))


if __name__ == "__main__":
    asyncio.run(main())
