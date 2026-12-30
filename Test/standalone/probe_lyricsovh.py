"""Standalone probe for lyrics.ovh API (api.lyrics.ovh).

Usage:
    python Test/standalone/probe_lyricsovh.py
"""

import asyncio
from urllib.parse import quote
import httpx

SONGS = [
    ("Coldplay", "Yellow"),
    ("The Weeknd", "Blinding Lights"),
    ("Queen", "Bohemian Rhapsody"),
    ("Billie Eilish", "bad guy"),
    ("Taylor Swift", "Cruel Summer"),
]


async def main() -> None:
    async with httpx.AsyncClient(timeout=15.0) as client:
        for artist, song in SONGS:
            v1_url = f"https://api.lyrics.ovh/v1/{quote(artist, safe='')}/{quote(song, safe='')}"
            r1 = await client.get(v1_url)
            print(f"\n=== {artist} - {song} ===")
            print(f"  /v1 -> HTTP {r1.status_code}")
            try:
                d1 = r1.json()
                print("  /v1 keys:", list(d1.keys()) if isinstance(d1, dict) else type(d1).__name__)
                if isinstance(d1, dict) and d1.get("lyrics"):
                    print("  /v1 lyrics len:", len(d1["lyrics"]), "sample:", repr(d1["lyrics"][:120]))
            except Exception as exc:
                print("  /v1 non-json:", exc)

            sug_url = f"https://api.lyrics.ovh/suggest/{quote(f'{song} {artist}', safe='')}"
            r2 = await client.get(sug_url)
            print(f"  /suggest -> HTTP {r2.status_code}")
            try:
                d2 = r2.json()
                items = d2.get("data") or []
                print(f"  /suggest items: {len(items)}")
                for it in items[:2]:
                    art = (it.get("artist") or {}).get("name") if isinstance(it.get("artist"), dict) else None
                    print(f"    item: artist={art!r}, title={it.get('title')!r}, id={it.get('id')!r}, duration={it.get('duration')!r}")
            except Exception as exc:
                print("  /suggest non-json:", exc)


if __name__ == "__main__":
    asyncio.run(main())
