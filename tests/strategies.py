"""Shared Hypothesis strategies for evosteer property tests."""

from __future__ import annotations

from dataclasses import dataclass

from hypothesis import strategies as st

from evosteer.genome import Genome, GenomeLimits, Rule, RulePool, _normalize_ws

try:  # evosteer/evaluate.py may not exist yet
    from evosteer.evaluate import Fitness  # type: ignore
except ImportError:  # pragma: no cover - local stand-in with the design's fields

    @dataclass(frozen=True)
    class Fitness:  # type: ignore[no-redef]
        mean: float | None
        n: int
        std: float = 0.0
        harness_errors: int = 0
        eliminated: bool = False


_LINE_ALPHABET = st.characters(
    whitelist_categories=("Lu", "Ll", "Nd", "Zs", "Po", "Pd"),
    blacklist_characters="\r\n",
    max_codepoint=0x2FF,
)
_line = st.text(_LINE_ALPHABET, min_size=0, max_size=60)


@st.composite
def rule_texts(draw, max_chars: int = 600) -> str:
    """Texts as load_pool normalizes them: stripped, \\n only, no '---' line."""
    n_lines = draw(st.sampled_from([1, 1, 1, 2, 3, 4]))
    lines = draw(st.lists(_line, min_size=n_lines, max_size=n_lines))
    text = "\n".join(lines).strip()
    if not text or len(text) > max_chars:
        text = "Rule " + draw(st.text("abcdefghij", min_size=1, max_size=20))
    if any(ln.strip() == "---" for ln in text.split("\n")):
        text = text.replace("---", "-+-")
    return text


_ids = st.from_regex(r"[a-z0-9][a-z0-9-]{0,15}", fullmatch=True)


@st.composite
def pools(draw, min_rules: int = 5, max_rules: int = 40, max_rule_chars: int = 600) -> RulePool:
    ids = draw(st.lists(_ids, min_size=min_rules, max_size=max_rules, unique=True))
    rules: dict[str, Rule] = {}
    seen: set[str] = set()
    for i, rid in enumerate(ids):
        text = draw(rule_texts(max_rule_chars))
        norm = _normalize_ws(text)
        if norm in seen:  # keep texts unique as load_pool requires
            text = f"{text} #{i}"
            norm = _normalize_ws(text)
        seen.add(norm)
        rules[rid] = Rule(id=rid, text=text, category=draw(st.sampled_from(["style", "tests", "docs"])))
    return RulePool(rules)


@st.composite
def genomes(draw, pool: RulePool, limits: GenomeLimits | None = None) -> Genome:
    """A valid genome over `pool`: distinct ids, size and char limits respected."""
    limits = limits or GenomeLimits()
    ids = sorted(pool.rules)
    k = draw(st.integers(limits.min_rules, min(limits.max_rules, len(ids))))
    chosen = draw(st.permutations(ids))
    picked: list[str] = []
    total = 0
    for rid in chosen:
        if len(picked) == k:
            break
        n = len(pool.rules[rid].text)
        if total + n > limits.max_total_chars:
            continue
        picked.append(rid)
        total += n
    if not picked:  # limits too tight for any rule; fall back to shortest
        picked = [min(ids, key=lambda r: len(pool.rules[r].text))]
    return Genome(rule_ids=tuple(picked), origin="init")


seeds = lambda: st.integers(min_value=0, max_value=2**32 - 1)  # noqa: E731


@st.composite
def fitness_maps(draw, pop) -> dict[str, Fitness]:
    """Map genome_id -> Fitness for each genome in `pop`; mean may be None."""
    out: dict[str, Fitness] = {}
    for g in pop:
        mean = draw(st.one_of(st.none(), st.floats(0.0, 1.0, allow_nan=False)))
        n = 0 if mean is None else draw(st.integers(1, 20))
        out[g.genome_id] = Fitness(
            mean=mean,
            n=n,
            std=draw(st.floats(0.0, 1.0, allow_nan=False)),
            harness_errors=draw(st.integers(0, 5)),
            eliminated=draw(st.booleans()),
        )
    return out


# ---- experiment config (raw mapping as found in experiment.yaml / inline JSON) ------------

_STEERING_GLOB = "file://.kiro/steering/**/*.md"
_token = st.from_regex(r"[a-z][a-z0-9-]{0,11}", fullmatch=True)
_rel_path = st.from_regex(r"[a-z][a-z0-9_]{0,8}(/[a-z][a-z0-9_]{0,8}){0,2}", fullmatch=True)


@st.composite
def experiment_config_dicts(draw) -> dict:
    """A valid raw Experiment_Config mapping (parse with check_files=False)."""
    pop = draw(st.integers(2, 20))
    raw: dict = {
        "name": draw(st.from_regex(r"[A-Za-z0-9._-]{1,24}", fullmatch=True).filter(lambda s: s not in (".", ".."))),
        "seed": draw(st.integers(-(2**31), 2**32)),
        "tasks_dir": draw(_rel_path),
        "pool_path": draw(_rel_path) + ".yaml",
        "population_size": pop,
        "elite_k": draw(st.integers(1, pop - 1)),
        "generations": draw(st.integers(1, 12)),
        "repeats": draw(st.integers(1, 5)),
        "heldout_repeats": draw(st.integers(1, 5)),
        "p_crossover": draw(st.floats(0.0, 1.0, allow_nan=False)),
        "p_llm": draw(st.floats(0.0, 1.0, allow_nan=False)),
        "tournament_size": draw(st.integers(1, 5)),
        "budget_max_runs": draw(st.integers(1, 1000)),
        "budget_max_credits": draw(st.one_of(st.none(), st.floats(0.01, 1e6, allow_nan=False))),
        "hand_written": draw(st.lists(_token, max_size=5, unique=True)),
        "limits": {
            "min_rules": draw(st.integers(1, 3)),
            "max_rules": draw(st.integers(3, 20)),
            "max_rule_chars": draw(st.integers(50, 2000)),
            "max_total_chars": draw(st.integers(500, 10000)),
        },
        "runner": {
            "engine_flag": draw(st.sampled_from(["--v3", "--engine", "--v2"])),
            "output_format": draw(st.sampled_from(["text", "stream-json"])),
            "model": draw(st.one_of(st.none(), _token)),
            "extra_args": draw(st.lists(_token, max_size=3)),
            "credit_regex": draw(st.sampled_from([None, r"credits?: (\d+)", r"\d+\.\d+"])),
        },
        "isolation": {
            "isolate_home": draw(st.booleans()),
            "allow_global_steering": draw(st.booleans()),
            "guard_hook": draw(st.booleans()),
        },
        "eval": {
            "workers": draw(st.integers(1, 8)),
            "max_retries": draw(st.integers(0, 10)),
            "backoff_s": draw(st.floats(0.0, 120.0, allow_nan=False)),
            "racing": draw(st.booleans()),
        },
        "evaluated_agent": {
            "name": "evaluated",
            "prompt": draw(st.text("abc xyz.", min_size=1, max_size=40)),
            "tools": draw(st.sampled_from([["*"], ["read", "write"]])),
            "allowedTools": ["*"],
            "resources": [_STEERING_GLOB] + draw(st.lists(_token.map(lambda t: f"file://{t}.md"), max_size=2)),
        },
        "mutator_agent": {
            "name": "mutator",
            "prompt": draw(st.text("abc xyz.", min_size=1, max_size=40)),
            "tools": draw(st.sampled_from([[], ["read"]])),
            "allowedTools": ["read"],
            "resources": [],
        },
    }
    raw["limits"]["max_rules"] = max(raw["limits"]["max_rules"], raw["limits"]["min_rules"])
    return raw
