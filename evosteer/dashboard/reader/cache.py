"""mtime/size caching of parsed files. No module-level state; read-only."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .parsing import JsonFileResult, JsonlResult, parse_json_file, parse_jsonl_file

if TYPE_CHECKING:  # pragma: no cover
    from .snapshot import Snapshot


@dataclass(frozen=True)
class FileStamp:
    mtime_ns: int
    size: int


@dataclass
class ReaderCache:
    """Mutable cache, one instance per experiment, owned by the caller."""

    stamps: dict[str, FileStamp] = field(default_factory=dict)
    parsed: dict[str, object] = field(default_factory=dict)
    snapshot: "Snapshot | None" = None
    snapshot_stamps: dict[str, FileStamp | None] = field(default_factory=dict)


def stat_or_none(path: Path) -> FileStamp | None:
    """Return the (mtime_ns, size) stamp of ``path``, or None if it cannot be stat'ed."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return FileStamp(mtime_ns=st.st_mtime_ns, size=st.st_size)


def _cached(path: Path, cache: ReaderCache, parse, kind: type):
    key = str(path)
    stamp = stat_or_none(path)
    if stamp is None:
        cache.stamps.pop(key, None)
        cache.parsed.pop(key, None)
        return parse(path)
    cached = cache.parsed.get(key)
    if cached is not None and isinstance(cached, kind) and cache.stamps.get(key) == stamp:
        return cached
    result = parse(path)
    cache.stamps[key] = stamp
    cache.parsed[key] = result
    return result


def cached_parse_json(path: Path, cache: ReaderCache) -> JsonFileResult:
    """Reuse the cached parse when (mtime_ns, size) match; otherwise reparse."""
    return _cached(path, cache, parse_json_file, JsonFileResult)


def cached_parse_jsonl(path: Path, cache: ReaderCache) -> JsonlResult:
    """Reuse the cached parse when (mtime_ns, size) match; otherwise reparse."""
    return _cached(path, cache, parse_jsonl_file, JsonlResult)
