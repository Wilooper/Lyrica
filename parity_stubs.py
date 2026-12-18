#!/usr/bin/env python3
"""
parity_stubs.py

Tiny deterministic HTTP stub for the parity harness. Currently emulates the
LRCLIB API so /lyrics* responses are stable while recording goldens.

Run standalone:
    python parity_stubs.py --port 5010

Then start the app with:
    LRCLIB_API_URL=http://127.0.0.1:5010/api/get
    LYRICA_DISABLED_PROVIDERS=<all providers except lrclib>

Endpoints:
    GET /api/get?track_name=&artist_name=[&duration=]  -> record or 404
    GET /api/search?track_name=&artist_name=&q=         -> [record] or []

Records deliberately include plainLyrics + syncedLyrics + a word-synced
lyricsfile so the word/line/plain paths can all be exercised.
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_EN_LYRICSFILE = (
    "version: '1.0'\n"
    "metadata:\n"
    "  title: Yellow\n"
    "  artist: Coldplay\n"
    "  duration_ms: 267000\n"
    "lines:\n"
    "- text: Look at the stars\n"
    "  start_ms: 33370\n"
    "  end_ms: 34667\n"
    "  words:\n"
    "  - text: 'Look '\n"
    "    start_ms: 33370\n"
    "  - text: 'at '\n"
    "    start_ms: 33803\n"
    "  - text: stars\n"
    "    start_ms: 34152\n"
    "- text: Look how they shine for you\n"
    "  start_ms: 36160\n"
    "  end_ms: 38588\n"
    "  words:\n"
    "  - text: 'Look '\n"
    "    start_ms: 36160\n"
    "  - text: 'how '\n"
    "    start_ms: 36351\n"
    "  - text: you\n"
    "    start_ms: 37282\n"
)

_KO_LYRICSFILE = (
    "version: '1.0'\n"
    "metadata:\n"
    "  title: 좋은 날\n"
    "  artist: 아이유\n"
    "  duration_ms: 231000\n"
    "lines:\n"
    "- text: 어쩜 이렇게 하늘은 더 파란 건지\n"
    "  start_ms: 12000\n"
    "  end_ms: 16000\n"
    "  words:\n"
    "  - text: '어쩜 '\n"
    "    start_ms: 12000\n"
    "  - text: 하늘은\n"
    "    start_ms: 14000\n"
)

RECORDS = {
    ("yellow", "coldplay"): {
        "id": 1, "trackName": "Yellow", "artistName": "Coldplay",
        "albumName": "Parachutes", "duration": 267, "instrumental": False,
        "hasWordSync": True,
        "plainLyrics": "Look at the stars\nLook how they shine for you",
        "syncedLyrics": "[00:33.37]Look at the stars\n[00:36.16]Look how they shine for you",
        "lyricsfile": _EN_LYRICSFILE,
    },
    ("좋은 날", "아이유"): {
        "id": 2, "trackName": "좋은 날", "artistName": "아이유",
        "albumName": "Real", "duration": 231, "instrumental": False,
        "hasWordSync": True,
        "plainLyrics": "어쩜 이렇게 하늘은 더 파란 건지",
        "syncedLyrics": "[00:12.00]어쩜 이렇게 하늘은 더 파란 건지",
        "lyricsfile": _KO_LYRICSFILE,
    },
}


def _lookup(track: str, artist: str):
    track_l = (track or "").strip().lower()
    artist_l = (artist or "").strip().lower()
    for (t, a), rec in RECORDS.items():
        if t.lower() == track_l and (a.lower() in artist_l or artist_l in a.lower()):
            return rec
    return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _send(self, code: int, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        track = (qs.get("track_name") or qs.get("q") or [""])[0]
        artist = (qs.get("artist_name") or [""])[0]
        path = parsed.path

        if path.endswith("/api/get"):
            rec = _lookup(track, artist)
            if rec:
                self._send(200, rec)
            else:
                self._send(404, {"message": "Failed to find specified track", "name": "TrackNotFound", "statusCode": 404})
            return
        if path.endswith("/api/search"):
            rec = _lookup(track, artist)
            self._send(200, [rec] if rec else [])
            return

        # ── Apple Music RSS (trending) ──────────────────────────────────────
        if "/apple/" in path or "/music/most-played/" in path:
            self._send(200, {"feed": {"results": [
                {"id": "1", "name": "Yellow", "artistName": "Coldplay",
                 "artworkUrl100": "https://img.example/1.jpg",
                 "url": "https://music.apple.com/song/1", "genres": [{"name": "Rock"}]},
                {"id": "2", "name": "Fix You", "artistName": "Coldplay",
                 "artworkUrl100": "https://img.example/2.jpg",
                 "url": "https://music.apple.com/song/2", "genres": [{"name": "Rock"}]},
            ]}})
            return
