"""Read-only transcript access: windowing, header split, search and sibling attempts.

Pure standard library. Files are opened in binary read mode only, and the
Mask_String is never altered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

HEAD_BYTES = 102_400
TAIL_BYTES = 102_400
MAX_SEARCH_CHARS = 200

_BODY_MARKER = "--- stdout ---"
_SIBLING_RE = re.compile(r"^(?P<digest>.+)-a(?P<attempt>\d+)\.txt$")


def _decode(raw: bytes) -> str:
    """UTF-8 decode with replacement; strip a BOM; normalise CRLF/CR to LF."""
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass(frozen=True)
class TranscriptWindow:
    """Result of reading a transcript.

    ``head`` holds the whole text when ``omitted_bytes`` is None; otherwise it
    holds the first bytes and ``tail`` the last bytes. ``error`` is set (and the
    text fields are empty) when the file is missing or unreadable.
    """

    head: str
    tail: str = ""
    omitted_bytes: int | None = None
    size: int = 0
    error: str | None = None

    @property
    def truncated(self) -> bool:
        return self.omitted_bytes is not None

    @property
    def empty(self) -> bool:
        return self.error is None and self.size == 0


def read_transcript_window(
    path: Path, *, head: int = HEAD_BYTES, tail: int = TAIL_BYTES
) -> TranscriptWindow:
    """Return the file whole when size <= head + tail, else head and tail windows."""
    try:
        with Path(path).open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(0)
            if size <= head + tail:
                return TranscriptWindow(_decode(f.read()), size=size)
            head_bytes = f.read(head)
            f.seek(size - tail)
            tail_bytes = f.read(tail)
    except FileNotFoundError:
        return TranscriptWindow("", error="missing")
    except OSError as e:
        return TranscriptWindow("", error=f"unreadable: {type(e).__name__}")
    return TranscriptWindow(
        _decode(head_bytes),
        _decode(tail_bytes),
        omitted_bytes=size - head - tail,
        size=size,
    )


def split_header(text: str) -> tuple[str | None, str]:
    """Split ``# key: value`` header lines from the stdout/stderr body.

    Returns (None, text) when the text has no header.
    """
    if not text.startswith("# "):
        return None, text
    idx = text.find("\n" + _BODY_MARKER)
    if idx < 0:
        # Header lines only, no body marker: take the leading "# " lines.
        lines = text.split("\n")
        n = 0
        while n < len(lines) and lines[n].startswith("# "):
            n += 1
        return "\n".join(lines[:n]), "\n".join(lines[n:])
    return text[:idx], text[idx + 1 :]


def valid_search(search: str | None) -> bool:
    return search is not None and 1 <= len(search) <= MAX_SEARCH_CHARS


def find_matches(text: str, search: str | None) -> list[tuple[int, int]]:
    """Non-overlapping case-insensitive match spans (start, end) in ``text``."""
    if not valid_search(search):
        return []
    return [m.span() for m in re.finditer(re.escape(search), text, re.IGNORECASE)]


def count_matches(text: str, search: str | None) -> int:
    return len(find_matches(text, search))


def sibling_attempts(path: Path) -> tuple[str, ...]:
    """File names ``<digest>-a<n>.txt`` next to ``path`` sharing its digest, ascending by n."""
    path = Path(path)
    m = _SIBLING_RE.match(path.name)
    if not m:
        return ()
    digest = m.group("digest")
    found: list[tuple[int, str]] = []
    try:
        for entry in path.parent.iterdir():
            sm = _SIBLING_RE.match(entry.name)
            if sm and sm.group("digest") == digest:
                found.append((int(sm.group("attempt")), entry.name))
    except OSError:
        return ()
    return tuple(name for _, name in sorted(found))
