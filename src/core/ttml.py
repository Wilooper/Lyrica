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


def _group_to_word(group: list[dict]) -> dict:
    if len(group) == 1:
        s = group[0]
        return {"text": s["text"], "start": s["start"], "end": s["end"]}
    return {
        "text": "".join(s["text"] for s in group),
        "start": group[0]["start"],
        "end": group[-1]["end"],
        "syllables": [
            {"text": s["text"], "start": s["start"], "end": s["end"]}
            for s in group
        ],
    }


def ttml_sync_level(timed: list[dict] | None) -> str | None:
    """Return 'syllable', 'word', 'line', or None for parsed TTML timed lines."""
    if not timed:
        return None
    has_words = False
    for line in timed:
        for w in line.get("words") or ():
            has_words = True
            if w.get("syllables"):
                return "syllable"
    return "word" if has_words else "line"


class _TTMLScanner(HTMLParser):
    """Linear-time O(n) TTML tag scanner (avoids quadratic regex backtracking)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.plain_lines: list[str] = []
        self.timed: list[dict] = []
        self._in_p = False
        self._p_attrs: dict[str, str] = {}
        self._p_chunks: list[str] = []
        self._span_stack: list[tuple[dict[str, str], list[str]]] = []
        self._span_tokens: list[dict] = []
        self._gap_has_ws = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k: (v or "") for k, v in attrs}
        if tag == "p":
            # Reset if an earlier <p> was never closed.
            self._in_p = True
            self._p_attrs = attr_map
            self._p_chunks = []
            self._span_stack = []
            self._span_tokens = []
            self._gap_has_ws = True
        elif tag == "span" and self._in_p:
            self._span_stack.append((attr_map, []))

    def handle_data(self, data: str) -> None:
        if not self._in_p:
            return
        # Skip text inside translation/romanization spans so it doesn't pollute lyric lines.
        if any((attrs.get("ttm:role") or "").lower() in ("x-translation", "x-roman") for attrs, _ in self._span_stack):
            return
        self._p_chunks.append(data)
        if self._span_stack:
            for _attrs, chunks in self._span_stack:
                chunks.append(data)
        elif any(ch.isspace() for ch in data):
            self._gap_has_ws = True

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "span" and self._in_p and self._span_stack:
            span_attrs, span_chunks = self._span_stack.pop()
            # Record top-level spans AND inner spans of background vocals (ttm:role="x-bg"),
            # while ignoring nested ruby/translation/romanization spans.
            parent_roles = [(attrs.get("ttm:role") or "").lower() for attrs, _ in self._span_stack]
            allow_span = (not self._span_stack) or all(r == "x-bg" for r in parent_roles)
            role = (span_attrs.get("ttm:role") or "").lower()
            if allow_span and role not in ("x-translation", "x-roman", "x-bg"):
                raw_span = "".join(span_chunks)
                w_text = _collapse_ws(raw_span)
                w_start = _time_to_ms(span_attrs.get("begin"))
                leading_space = self._gap_has_ws or (bool(raw_span) and raw_span[0].isspace())
                trailing_space = bool(raw_span) and raw_span[-1].isspace()
                if w_text and w_start is not None:
                    w_end = _time_to_ms(span_attrs.get("end"))
                    self._span_tokens.append({
                        "text": w_text,
                        "start": w_start,
                        "end": w_end if w_end is not None else w_start,
                        "leading_space": leading_space,
                    })
                    self._gap_has_ws = trailing_space
                elif trailing_space:
                    self._gap_has_ws = True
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
                    if self._span_tokens:
                        words: list[dict] = []
                        current: list[dict] = []
                        for tok in self._span_tokens:
                            if current and not tok["leading_space"]:
                                current.append(tok)
                            else:
                                if current:
                                    words.append(_group_to_word(current))
                                current = [tok]
                        if current:
                            words.append(_group_to_word(current))
                        entry["words"] = words
                    self.timed.append(entry)
            self._in_p = False
            self._span_stack = []
            self._p_chunks = []
            self._span_tokens = []
            self._gap_has_ws = True


def parse_ttml(ttml: str) -> tuple[str | None, list[dict] | None]:
    if not ttml or len(ttml) > _MAX_TTML_CHARS:
        return None, None

    scanner = _TTMLScanner()
    scanner.feed(ttml)
    scanner.close()

    plain = "\n".join(scanner.plain_lines) if scanner.plain_lines else None
    return plain, (scanner.timed or None)
