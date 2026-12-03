"""Shared I/O helpers: atomic writes, JSONL, hashing, canonical JSON, secret masking."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SECRET_ENV_VAR = "KIRO_API_KEY"
SECRET_MASK = "***KIRO_API_KEY***"

_jsonl_lock = threading.Lock()


def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def atomic_write(path: str | Path, text: str) -> None:
    """Write text via a temp file in the same directory, then os.replace. Uses \\n newlines."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_jsonl(path: str | Path, obj: Any, mask: bool = False) -> None:
    """Append one complete canonical-JSON line, serialized under a process-local lock.

    With mask=True the serialized text goes through mask_secret (the mask is JSON-safe).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = canonical_json(obj) + "\n"
    if mask:
        line = mask_secret(line)
    with _jsonl_lock:
        with open(path, "ab+") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":  # a crash left a partial line; don't glue onto it
                    f.write(b"\n")
                f.seek(0, os.SEEK_END)
            f.write(line.encode("utf-8"))
            f.flush()


def read_jsonl(path: str | Path, strict: bool = False) -> list[Any]:
    """Read a JSONL file, skipping unparseable lines with a warning naming file and line number.

    With strict=True an unparseable line raises, except an unparseable last line (a torn write),
    which is always skipped.
    """
    path = Path(path)
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    numbered = [(i, ln) for i, ln in enumerate(text.split("\n"), start=1) if ln.strip()]
    out: list[Any] = []
    for pos, (lineno, ln) in enumerate(numbered):
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            if strict and pos != len(numbered) - 1:
                raise
            logger.warning("skipping unparseable line %d in %s", lineno, path)
    return out


def mask_secret(text: str) -> str:
    """Replace every occurrence of the KIRO_API_KEY value with a fixed mask. No-op if unset."""
    key = os.environ.get(SECRET_ENV_VAR)
    if not key:
        return text
    text = text.replace(key, SECRET_MASK)
    escaped = json.dumps(key, ensure_ascii=True)[1:-1]
    if escaped != key:  # key as it appears inside serialized JSON strings
        text = text.replace(escaped, SECRET_MASK)
    return text


class SecretMaskingFilter(logging.Filter):
    """Masks the KIRO_API_KEY value in a log record's msg and args."""

    @staticmethod
    def _m(v: Any) -> Any:
        if isinstance(v, str):
            return mask_secret(v)
        if isinstance(v, dict):
            return {k: SecretMaskingFilter._m(x) for k, x in v.items()}
        if isinstance(v, tuple):
            return tuple(SecretMaskingFilter._m(x) for x in v)
        if isinstance(v, list):
            return [SecretMaskingFilter._m(x) for x in v]
        if isinstance(v, BaseException):
            return mask_secret(str(v))
        return v

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_secret(record.msg)
        if record.args:
            record.args = self._m(record.args)
        return True


_masking_filter = SecretMaskingFilter()


def install_log_masking() -> None:
    """Idempotently attach the masking filter to root/evosteer loggers and root handlers."""
    targets: list[Any] = [logging.getLogger(), logging.getLogger("evosteer")]
    targets += list(logging.getLogger().handlers)
    for t in targets:
        if not any(isinstance(f, SecretMaskingFilter) for f in t.filters):
            t.addFilter(_masking_filter)
