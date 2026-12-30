"""Standalone probe for Better Lyrics & Unison TTML syllable/word structure.

Usage:
    python Test/standalone/probe_ttml_syllables.py
"""

import asyncio
import re
import httpx

SONGS = [
    ("Coldplay", "Yellow"),
    ("The Weeknd", "Blinding Lights"),
    ("Queen", "Bohemian Rhapsody"),
    ("Kendrick Lamar", "HUMBLE."),
]


def inspect_ttml(label: str, ttml: str) -> None:
    timing_attr = re.search(r'itunes:timing="([^"]+)"', ttml)
    # Check for adjacent </span><span (no whitespace between spans = multi-syllable word!)
    adjacent_spans = re.findall(r"</span><span\b", ttml)
    sample_p = re.search(r"<p\b[^>]*>.*?</p>", ttml, re.DOTALL)
    print(
        f"  [{label}] len={len(ttml)}, itunes:timing={timing_attr.group(1) if timing_attr else None}, "
        f"adjacent_spans={len(adjacent_spans)}"
    )
    if sample_p:
        print(f"    sample <p>: {sample_p.group(0)[:240]!r}")


async def main() -> None:
    hdrs = {"User-Agent": "Lyrica/2.0", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=15.0) as c:
        for artist, song in SONGS:
            print(f"\n=== {artist} - {song} ===")
            # Better Lyrics
            r_bl = await c.get("https://api.betterlyrics.org/getLyrics", params={"a": artist, "s": song}, headers=hdrs)
            if r_bl.status_code == 200:
                ttml = r_bl.json().get("ttml") or ""
                if "<tt" in ttml:
                    inspect_ttml("better_lyrics", ttml)
                else:
                    print("  [better_lyrics] non-ttml:", len(ttml))
            else:
                print(f"  [better_lyrics] HTTP {r_bl.status_code}")

            # Unison
            r_us = await c.get("https://unison.betterlyrics.org/lyrics/search", params={"q": f"{song} {artist}"}, headers=hdrs)
            if r_us.status_code == 200:
                cands = r_us.json().get("data") or []
                if cands:
                    tid = cands[0].get("id")
                    r_ul = await c.get(f"https://unison.betterlyrics.org/lyrics/{tid}", headers=hdrs)
                    if r_ul.status_code == 200:
                        pdata = (r_ul.json().get("data") or {})
                        ttml = pdata.get("lyrics") or ""
                        if "<tt" in ttml:
                            inspect_ttml(f"unison id={tid} syncType={pdata.get('syncType')}", ttml)
                        else:
                            print("  [unison] non-ttml:", pdata.get("format"), len(ttml))
                else:
                    print("  [unison] 0 candidates")
            else:
                print(f"  [unison] search HTTP {r_us.status_code}")


if __name__ == "__main__":
    asyncio.run(main())
