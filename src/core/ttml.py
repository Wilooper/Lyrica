"""Minimal TTML lyric parser (Apple-style TTML used by Unison / Better Lyrics).

    <p begin="0:33.642" end="0:35.909">
      <span begin="0:33.642" end="0:33.958">Look</span> ...
    </p>

Returns ``(plain_text, timed_lines)`` with timed_lines entries shaped like
Lyrica's canonical timed lyric dicts.
"""

from __future__ import annotations

from html.parser import HTMLParser

_MAX_TTML_CHARS = 512 * 1024  # 512 KiB cap to prevent memory/CPU DoS on poisoned TTML


def _time_to_ms(value: str | None) -> int | None:
    if not value:
        return None
    try:
        nums = [float(p) for p in value.strip().split(":")]
    except ValueError:
        return None
    seconds = 0.0
    for n in nums:
        seconds = seconds * 60 + n
    return int(round(seconds * 1000))


def _collapse_ws(raw: str) -> str:
    return " ".join(raw.split())


class _TTMLScanner(HTMLParser):
    """Linear-time O(n) TTML tag scanner (avoids quadratic regex backtracking)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.plain_lines: list[str] = []
        self.timed: list[dict] = []
        self._in_p = False
        self._p_attrs: dict[str, str] = {}
        self._p_chunks: list[str] = []
        self._in_span = False
        self._span_attrs: dict[str, str] = {}
        self._span_chunks: list[str] = []
        self._words: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k: (v or "") for k, v in attrs}
        if tag == "p":
            # Reset if an earlier <p> was never closed.
            self._in_p = True
            self._p_attrs = attr_map
            self._p_chunks = []
            self._in_span = False
            self._span_attrs = {}
            self._span_chunks = []
            self._words = []
        elif tag == "span" and self._in_p:
            self._in_span = True
            self._span_attrs = attr_map
            self._span_chunks = []

    def handle_data(self, data: str) -> None:
        if not self._in_p:
            return
        self._p_chunks.append(data)
        if self._in_span:
            self._span_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "span" and self._in_p and self._in_span:
            w_text = _collapse_ws("".join(self._span_chunks))
            w_start = _time_to_ms(self._span_attrs.get("begin"))
            if w_text and w_start is not None:
                w_end = _time_to_ms(self._span_attrs.get("end"))
                self._words.append({
                    "text": w_text,
                    "start": w_start,
                    "end": w_end if w_end is not None else w_start,
                })
            self._in_span = False
            self._span_chunks = []
        elif tag == "p" and self._in_p:
            line_text = _collapse_ws("".join(self._p_chunks))
            if line_text:
                self.plain_lines.append(line_text)
                start = _time_to_ms(self._p_attrs.get("begin"))
                end = _time_to_ms(self._p_attrs.get("end"))
                if start is not None:
                    entry: dict = {
                        "text": line_text,
                        "start_time": start,
                        "end_time": end if end is not None else start + 4000,
                        "id": f"ttml_{len(self.timed)}",
                    }
                    if self._words:
                        entry["words"] = self._words
                    self.timed.append(entry)
            self._in_p = False
            self._in_span = False
            self._p_chunks = []
            self._span_chunks = []
            self._words = []


def parse_ttml(ttml: str) -> tuple[str | None, list[dict] | None]:
    if not ttml or len(ttml) > _MAX_TTML_CHARS:
        return None, None

    scanner = _TTMLScanner()
    scanner.feed(ttml)
    scanner.close()

    plain = "\n".join(scanner.plain_lines) if scanner.plain_lines else None
    return plain, (scanner.timed or None)
