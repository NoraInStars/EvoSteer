"""Property 12: Mutator parsing is total and noise-tolerant.

**Validates: Requirements 17.4, 17.5**
"""

from __future__ import annotations

import json

from hypothesis import given, strategies as st

from evosteer.genome import GenomeLimits
from evosteer.mutator import extract_json_object, validate_mutator_payload

LIMITS = GenomeLimits()
MAX_RATIONALE = 1000

# ---- generators ------------------------------------------------------------

_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | _text,
    lambda c: st.lists(c, max_size=4) | st.dictionaries(_text, c, max_size=4),
    max_leaves=12,
)

entry = st.fixed_dictionaries(
    {"text": _text},
    optional={"keep_id": st.none() | st.sampled_from(["a", "b"]) | _text},
)
payloads = st.fixed_dictionaries(
    {"rules": st.lists(entry, min_size=1, max_size=5)},
    optional={"rationale": _text},
)

# Noise: no "{" anywhere, no raw ESC except well-formed sequences.
_prose = st.text(
    alphabet=st.characters(blacklist_characters="{\x1b`", blacklist_categories=("Cs",)), max_size=30
)
_csi = st.sampled_from(["\x1b[0m", "\x1b[31;1m", "\x1b[2K", "\x1b[?25h"])
_osc = st.sampled_from(["\x1b]0;title\x07", "\x1b]8;;http://x\x1b\\"])
noise = st.lists(st.one_of(_prose, _csi, _osc), max_size=5).map("".join)
wrap = st.sampled_from(["plain", "json_fence", "bare_fence"])


def embed(a: str, body: str, b: str, kind: str) -> str:
    if kind == "json_fence":
        return f"{a}```json\n{body}\n```{b}"
    if kind == "bare_fence":
        return f"{a}```\n{body}\n```{b}"
    return a + body + b


# ---- totality --------------------------------------------------------------


@given(st.text())
def test_extract_never_raises_on_text(s: str) -> None:
    out = extract_json_object(s)
    assert out is None or (isinstance(out, dict) and "rules" in out)


@given(json_values)
def test_extract_never_raises_on_serialized_values(v: object) -> None:
    out = extract_json_object(json.dumps(v))
    assert out is None or (isinstance(out, dict) and "rules" in out)


@given(json_values)
def test_validate_never_raises(v: object) -> None:
    errs = validate_mutator_payload(v, LIMITS)
    assert isinstance(errs, list)
    errs = validate_mutator_payload(v, LIMITS, parent_ids=["a"])
    assert isinstance(errs, list)


@given(st.one_of(st.none(), st.integers(), st.text(), st.binary(), st.just(object())))
def test_validate_never_raises_on_non_json_objects(v: object) -> None:
    assert isinstance(validate_mutator_payload(v, LIMITS), list)


# ---- noise tolerance -------------------------------------------------------


@given(payloads, noise, noise, wrap)
def test_embedded_payload_recovered_exactly(p: dict, a: str, b: str, kind: str) -> None:
    text = embed(a, json.dumps(p), b, kind)
    assert extract_json_object(text) == p


@given(json_values, noise, noise)
def test_no_rules_dict_returns_none(v: object, a: str, b: str) -> None:
    if isinstance(v, dict):
        v = {k: x for k, x in v.items() if k != "rules"}
    # Nested dicts could still hold "rules"; only assert when none does.
    s = json.dumps(v)
    if '"rules"' in s:
        return
    assert extract_json_object(a + s + b) is None


@given(noise)
def test_noise_only_returns_none(a: str) -> None:
    assert extract_json_object(a) is None


# ---- validation oracle -----------------------------------------------------


def oracle_valid(obj: object, limits: GenomeLimits, parent_ids: set[str] | None) -> bool:
    if not isinstance(obj, dict):
        return False
    rules = obj.get("rules")
    if not isinstance(rules, list) or not 1 <= len(rules) <= limits.max_rules:
        return False
    for e in rules:
        if not isinstance(e, dict):
            return False
        t = e.get("text")
        if not isinstance(t, str) or not 1 <= len(t.strip()) <= limits.max_rule_chars:
            return False
        k = e.get("keep_id")
        if k is not None:
            if not isinstance(k, str):
                return False
            if parent_ids is not None and k not in parent_ids:
                return False
    if "rationale" in obj:
        r = obj["rationale"]
        if not isinstance(r, str) or len(r) > MAX_RATIONALE:
            return False
    return True


mutated_entry = st.one_of(
    entry,
    st.fixed_dictionaries(
        {"text": st.one_of(_text, st.just("   "), st.just("x" * (LIMITS.max_rule_chars + 1)), st.integers())},
        optional={"keep_id": json_values},
    ),
    json_values,
)
candidate = st.one_of(
    json_values,
    st.fixed_dictionaries(
        {"rules": st.one_of(st.lists(mutated_entry, max_size=LIMITS.max_rules + 2), json_values)},
        optional={"rationale": st.one_of(_text, st.just("r" * (MAX_RATIONALE + 1)), json_values)},
    ),
    payloads,
)
parent_sets = st.one_of(st.none(), st.just({"a", "b"}))


@given(candidate, parent_sets)
def test_validate_empty_iff_schema_valid(obj: object, parents: set[str] | None) -> None:
    errs = validate_mutator_payload(obj, LIMITS, parents)
    assert (errs == []) == oracle_valid(obj, LIMITS, parents)


@given(payloads)
def test_generated_payloads_with_known_ids_validate(p: dict) -> None:
    for e in p["rules"]:
        if "keep_id" in e and e["keep_id"] is not None:
            e["keep_id"] = "a"
    p["rules"] = [e for e in p["rules"] if 1 <= len(e["text"].strip()) <= LIMITS.max_rule_chars]
    if not p["rules"]:
        return
    assert validate_mutator_payload(p, LIMITS, ["a"]) == []
