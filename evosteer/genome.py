"""Rule pool, genome representation and steering rendering."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

import yaml

from .util import atomic_write, canonical_json, mask_secret, sha256_hex

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
FRONT_MATTER = ("---", "inclusion: always", "---")
HEADING = "# Project rules"


class GenomeError(ValueError):
    """Raised for invalid rule pools and rendering/parsing failures."""


@dataclass(frozen=True)
class Rule:
    id: str
    text: str
    category: str
    origin: str = "pool"


@dataclass(frozen=True)
class RulePool:
    rules: Mapping[str, Rule] = field(default_factory=dict)

    def get(self, rule_id: str) -> Rule:
        try:
            return self.rules[rule_id]
        except KeyError:
            raise GenomeError(f"unknown rule id: {rule_id!r}") from None

    def with_rules(self, new: Iterable[Rule]) -> "RulePool":
        merged = dict(self.rules)
        for r in new:
            merged[r.id] = r
        return RulePool(merged)


@dataclass(frozen=True)
class GenomeLimits:
    min_rules: int = 1
    max_rules: int = 12
    max_rule_chars: int = 600
    max_total_chars: int = 4000


@dataclass(frozen=True)
class Genome:
    rule_ids: tuple[str, ...]
    parents: tuple[str, ...] = ()
    origin: str = "init"

    @property
    def genome_id(self) -> str:
        return sha256_hex(canonical_json(list(self.rule_ids)))


def baseline_genome() -> Genome:
    return Genome(rule_ids=(), origin="baseline")


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def load_pool(path: Path, limits: GenomeLimits | None = None) -> RulePool:
    """Load and validate rules.yaml. Raises GenomeError; never returns a partial pool."""
    limits = limits or GenomeLimits()
    path = Path(path)
    if not path.is_file():
        raise GenomeError(f"{path}: rule pool file does not exist")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise GenomeError(f"{path}: cannot parse YAML: {e}") from e
    if not isinstance(data, list):
        raise GenomeError(f"{path}: expected a list of rule entries")
    if not data:
        raise GenomeError(f"{path}: contains zero entries")

    rules: dict[str, Rule] = {}
    seen_text: dict[str, str] = {}
    for pos, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise GenomeError(f"{path}: entry at position {pos} is not a mapping")
        for key in ("id", "text", "category"):
            if key not in entry or entry[key] is None:
                raise GenomeError(f"{path}: entry at position {pos} is missing '{key}'")
            if not isinstance(entry[key], str):
                raise GenomeError(f"{path}: entry at position {pos} has non-string '{key}'")
        rid = entry["id"]
        if not ID_RE.match(rid):
            raise GenomeError(f"{path}: invalid rule id {rid!r} at position {pos}")
        if rid in rules:
            raise GenomeError(f"{path}: duplicate rule id {rid!r} at position {pos}")
        text = entry["text"].replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            raise GenomeError(f"{path}: rule {rid!r} has empty text")
        if len(text) > limits.max_rule_chars:
            raise GenomeError(
                f"{path}: rule {rid!r} text has {len(text)} chars, "
                f"limit is {limits.max_rule_chars}"
            )
        if any(line.strip() == "---" for line in text.split("\n")):
            raise GenomeError(f"{path}: rule {rid!r} text contains a '---' line")
        norm = _normalize_ws(text)
        if norm in seen_text:
            raise GenomeError(
                f"{path}: rule {rid!r} has the same text as rule {seen_text[norm]!r}"
            )
        seen_text[norm] = rid
        rules[rid] = Rule(id=rid, text=text, category=entry["category"], origin="pool")
    return RulePool(rules)


def render_steering(g: Genome, pool: RulePool) -> str:
    lines = list(FRONT_MATTER) + [HEADING]
    for rid in g.rule_ids:
        text = pool.get(rid).text  # raises GenomeError naming the id
        first, *rest = text.split("\n")
        lines.append(f"- {first}")
        lines.extend(f"  {ln}" for ln in rest)
    return "\n".join(lines) + "\n"


def parse_rendered(md: str) -> list[str]:
    lines = md.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if tuple(lines[:3]) != FRONT_MATTER:
        raise GenomeError("front matter is missing or malformed")
    body = lines[3:]
    if body and body[0] == HEADING:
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


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_genome(g: Genome, pool: RulePool, limits: GenomeLimits) -> list[str]:
    """Return one error string per violated condition; [] means valid. Never raises."""
    try:
        return _validate_genome(g, pool, limits)
    except Exception as e:  # totality: report instead of raising
        return [f"genome could not be validated: {type(e).__name__}: {e}"]


def _validate_genome(g: Genome, pool: RulePool, limits: GenomeLimits) -> list[str]:
    errors: list[str] = []
    ids = list(g.rule_ids)
    rules = pool.rules

    unknown: list[str] = []
    for rid in ids:
        if rid not in rules and rid not in unknown:
            unknown.append(rid)
    if unknown:
        errors.append("unknown rule ids: " + ", ".join(repr(u) for u in unknown))

    dups: list[str] = []
    seen: set = set()
    for rid in ids:
        if rid in seen and rid not in dups:
            dups.append(rid)
        seen.add(rid)
    if dups:
        errors.append("repeated rule ids: " + ", ".join(repr(d) for d in dups))

    n = len(ids)
    min_rules = 0 if g.origin == "baseline" else limits.min_rules
    if n < min_rules:
        errors.append(f"rule count {n} is below min_rules {min_rules}")
    if n > limits.max_rules:
        errors.append(f"rule count {n} exceeds max_rules {limits.max_rules}")

    total = 0
    reported: set = set()
    for rid in ids:
        rule = rules.get(rid)
        if rule is None:
            continue
        total += len(rule.text)
        if len(rule.text) > limits.max_rule_chars and rid not in reported:
            reported.add(rid)
            errors.append(
                f"rule {rid!r} text has {len(rule.text)} chars, "
                f"limit is {limits.max_rule_chars}"
            )
    if total > limits.max_total_chars:
        errors.append(
            f"total rule text is {total} chars, limit is {limits.max_total_chars}"
        )
    return errors


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

_GENOME_KEYS = ("rule_ids", "parents", "origin", "genome_id")


def genome_to_json(g: Genome) -> dict:
    return {
        "rule_ids": list(g.rule_ids),
        "parents": list(g.parents),
        "origin": g.origin,
        "genome_id": g.genome_id,
    }


def genome_from_json(d: dict) -> Genome:
    """Deserialize a genome; raises GenomeError on structural problems or id mismatch."""
    if not isinstance(d, dict):
        raise GenomeError("genome entry is not an object")
    for key in _GENOME_KEYS:
        if key not in d:
            raise GenomeError(f"genome entry is missing '{key}'")
    for key in ("rule_ids", "parents"):
        v = d[key]
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise GenomeError(f"genome field '{key}' must be a list of strings")
    for key in ("origin", "genome_id"):
        if not isinstance(d[key], str):
            raise GenomeError(f"genome field '{key}' must be a string")
    g = Genome(
        rule_ids=tuple(d["rule_ids"]), parents=tuple(d["parents"]), origin=d["origin"]
    )
    if d["genome_id"] != g.genome_id:
        raise GenomeError(
            f"genome_id mismatch: stored {d['genome_id']!r}, computed {g.genome_id!r}"
        )
    return g


# ---------------------------------------------------------------------------
# Population persistence
# ---------------------------------------------------------------------------


def population_path(directory: str | Path, generation: int) -> Path:
    return Path(directory) / f"gen_{generation:03d}" / "population.json"


def _rule_to_json(r: Rule) -> dict:
    return {"id": r.id, "text": r.text, "category": r.category, "origin": r.origin}


def save_population(
    directory: str | Path,
    generation: int,
    genomes: Iterable[Genome],
    pool_additions: Iterable[Rule] = (),
) -> Path:
    """Atomically write <directory>/gen_NNN/population.json with deterministic bytes."""
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        raise GenomeError(f"generation must be an integer >= 0, got {generation!r}")
    doc = {
        "generation": generation,
        "genomes": [genome_to_json(g) for g in genomes],
        "pool_additions": [_rule_to_json(r) for r in pool_additions],
    }
    path = population_path(directory, generation)
    atomic_write(path, mask_secret(
        json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n"))
    return path


def load_population(
    directory: str | Path, generation: int, base_pool: RulePool
) -> tuple[list[Genome], RulePool]:
    """Load gen_NNN/population.json. Returns (genomes, base_pool + additions).

    Raises GenomeError naming the file and offending entry; never returns partial results.
    """
    path = population_path(directory, generation)
    if not path.is_file():
        raise GenomeError(f"{path}: population file does not exist")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise GenomeError(f"{path}: not valid JSON: {e}") from e
    if not isinstance(doc, dict):
        raise GenomeError(f"{path}: expected a JSON object")
    gen = doc.get("generation")
    if isinstance(gen, bool) or not isinstance(gen, int) or gen < 0:
        raise GenomeError(f"{path}: missing or invalid 'generation'")
    if not isinstance(doc.get("genomes"), list):
        raise GenomeError(f"{path}: missing or invalid 'genomes' list")
    if not isinstance(doc.get("pool_additions"), list):
        raise GenomeError(f"{path}: missing or invalid 'pool_additions' list")

    additions: list[Rule] = []
    for pos, entry in enumerate(doc["pool_additions"]):
        where = f"{path}: pool_additions[{pos}]"
        if not isinstance(entry, dict):
            raise GenomeError(f"{where} is not an object")
        for key in ("id", "text", "category", "origin"):
            if not isinstance(entry.get(key), str):
                raise GenomeError(f"{where} is missing string field '{key}'")
        if not ID_RE.match(entry["id"]):
            raise GenomeError(f"{where} has invalid rule id {entry['id']!r}")
        additions.append(
            Rule(entry["id"], entry["text"], entry["category"], entry["origin"])
        )
    pool = base_pool.with_rules(additions)

    genomes: list[Genome] = []
    for pos, entry in enumerate(doc["genomes"]):
        try:
            g = genome_from_json(entry)
        except GenomeError as e:
            raise GenomeError(f"{path}: genomes[{pos}]: {e}") from e
        for rid in g.rule_ids:
            if rid not in pool.rules:
                raise GenomeError(
                    f"{path}: genomes[{pos}] references unknown rule id {rid!r}"
                )
        genomes.append(g)
    return genomes, pool
