"""Tolerant low-level parsing for the dashboard reader.

Stdlib only. Files are opened read-only. Nothing here raises for any file
content (empty, BOM, CRLF, invalid UTF-8, truncated JSONL).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ParseWarning:
    file: str
    message: str
    line: int | None = None


@dataclass(frozen=True)
class JsonFileResult:
    value: dict | list | None
    warnings: tuple[ParseWarning, ...] = ()


@dataclass(frozen=True)
class JsonlResult:
    records: tuple[dict, ...]
    skipped_lines: tuple[int, ...]
    warnings: tuple[ParseWarning, ...] = ()


def decode_text(raw: bytes) -> str:
    """Decode UTF-8 with replacement, strip a BOM, normalise CRLF/CR to LF."""
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_file_bytes(path: Path, *, retry_delay_s: float = 0.1) -> bytes | None:
    """Read a file read-only. On OSError retry once after ``retry_delay_s``.

    Returns None when the file is missing or still unreadable after the retry.
    """
    path = Path(path)
    for attempt in (0, 1):
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return None
        except OSError:
            if attempt == 0:
                time.sleep(retry_delay_s)
    return None


def _display_name(path: Path) -> str:
    return Path(path).name


def _unavailable_reason(path: Path) -> str:
    try:
        exists = Path(path).exists()
    except OSError:
        exists = False
    return "file is unreadable" if exists else "file is missing"


def parse_json_file(path: Path, *, required_keys: tuple[str, ...] = ()) -> JsonFileResult:
    """Parse a JSON file holding an object or array. Never raises.

    The value is None (with a warning) when the file is missing, unreadable,
    empty, not valid JSON, or not an object/array. Missing ``required_keys``
    keep the value but add one warning per missing key.
    """
    name = _display_name(path)
    raw = read_file_bytes(path)
    if raw is None:
        return JsonFileResult(None, (ParseWarning(name, _unavailable_reason(path)),))
    text = decode_text(raw)
    if not text.strip():
        return JsonFileResult(None, (ParseWarning(name, "file is empty"),))
    try:
        value = json.loads(text)
    except (ValueError, RecursionError) as exc:
        return JsonFileResult(None, (ParseWarning(name, f"invalid JSON: {exc}"),))
    if not isinstance(value, (dict, list)):
        return JsonFileResult(None, (ParseWarning(name, "JSON value is not an object or array"),))
    warnings: list[ParseWarning] = []
    if required_keys:
        if isinstance(value, dict):
            for key in required_keys:
                if key not in value:
                    warnings.append(ParseWarning(name, f"missing required field '{key}'"))
        else:
            warnings.extend(
                ParseWarning(name, f"missing required field '{key}'") for key in required_keys
            )
    return JsonFileResult(value, tuple(warnings))


def parse_jsonl_text(text: str) -> tuple[tuple[dict, ...], tuple[int, ...]]:
    """Split decoded text into JSON object records and skipped line numbers.

    Every non-empty (non-whitespace) line lands in exactly one of the two
    results. Line numbers are 1-based. Never raises.
    """
    records: list[dict] = []
    skipped: list[int] = []
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            skipped.append(number)
            continue
        if isinstance(value, dict):
            records.append(value)
        else:
            skipped.append(number)
    return tuple(records), tuple(skipped)


def parse_jsonl_file(path: Path) -> JsonlResult:
    """Parse a JSONL file tolerantly. Never raises."""
    name = _display_name(path)
    raw = read_file_bytes(path)
    if raw is None:
        return JsonlResult((), (), (ParseWarning(name, _unavailable_reason(path)),))
    text = decode_text(raw)
    records, skipped = parse_jsonl_text(text)
    warnings: list[ParseWarning] = []
    if skipped:
        last_nonempty = 0
        for number, line in enumerate(text.split("\n"), start=1):
            if line.strip():
                last_nonempty = number
        for number in skipped:
            if number == last_nonempty:
                warnings.append(
                    ParseWarning(name, "skipped incomplete last line", number)
                )
            else:
                warnings.append(
                    ParseWarning(name, "skipped line that is not a complete JSON record", number)
                )
    return JsonlResult(records, skipped, tuple(warnings))
