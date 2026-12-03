"""Steering rendering and diffs, re-implemented against the documented file format.

Deliberately does not import ``evosteer.genome``; the only coupling to the
orchestrator is the on-disk markdown shape.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence

_FRONT_MATTER = ("---", "inclusion: always", "---")
_HEADING = "# Project rules"
_SHORT_ID_LEN = 8


def render_steering_from_pool(
    rule_ids: Sequence[str], pool: Mapping[str, dict]
) -> str | None:
    """Render the steering markdown, or None if any rule id is missing from pool."""
    lines = list(_FRONT_MATTER) + [_HEADING]
    for rid in rule_ids:
        entry = pool.get(rid)
        if not isinstance(entry, Mapping) or not isinstance(entry.get("text"), str):
            return None
        first, *rest = entry["text"].split("\n")
        lines.append(f"- {first}")
        lines.extend(f"  {ln}" for ln in rest)
    return "\n".join(lines) + "\n"


def parse_rendered(markdown: str) -> list[str]:
    """Inverse of render_steering_from_pool. Returns [] when front matter is malformed."""
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if tuple(lines[:3]) != _FRONT_MATTER:
        return []
    body = lines[3:]
    if body and body[0] == _HEADING:
        body = body[1:]
    items: list[list[str]] = []
    for ln in body:
        if ln.startswith("- "):
            items.append([ln[2:]])
        elif items and ln.startswith("  "):
            items[-1].append(ln[2:])
        elif items and ln == "":
            items[-1].append("")
    return ["\n".join(it) for it in items]


def unified_diff(from_text: str, to_text: str, *, from_label: str, to_label: str) -> str:
    """Unified diff of two texts; "" when identical. Labels use the first 8 chars of each id."""
    if from_text == to_text:
        return ""
    diff = difflib.unified_diff(
        from_text.splitlines(),
        to_text.splitlines(),
        fromfile=from_label[:_SHORT_ID_LEN],
        tofile=to_label[:_SHORT_ID_LEN],
        lineterm="",
    )
    return "\n".join(diff)
