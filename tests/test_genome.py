"""Unit tests for rule pool loading and steering rendering."""

from __future__ import annotations

import pytest
import yaml

from evosteer.genome import (
    Genome,
    GenomeError,
    GenomeLimits,
    Rule,
    RulePool,
    baseline_genome,
    load_pool,
    parse_rendered,
    render_steering,
)


def _write(tmp_path, content):
    p = tmp_path / "rules.yaml"
    if not isinstance(content, str):
        content = yaml.safe_dump(content)
    p.write_text(content, encoding="utf-8")
    return p


def _entry(rid="a", text="Do a.", category="style"):
    return {"id": rid, "text": text, "category": category}


def test_load_valid_pool(tmp_path):
    pool = load_pool(_write(tmp_path, [_entry("a"), _entry("b", "Do b.")]))
    assert set(pool.rules) == {"a", "b"}
    assert pool.get("a") == Rule("a", "Do a.", "style", "pool")


def test_missing_file_names_file(tmp_path):
    with pytest.raises(GenomeError, match="nope.yaml"):
        load_pool(tmp_path / "nope.yaml")


def test_bad_yaml_names_file(tmp_path):
    p = _write(tmp_path, "- id: [unclosed\n")
    with pytest.raises(GenomeError, match="rules.yaml"):
        load_pool(p)


def test_not_a_list(tmp_path):
    with pytest.raises(GenomeError, match="list"):
        load_pool(_write(tmp_path, {"id": "a"}))


def test_empty_list(tmp_path):
    with pytest.raises(GenomeError, match="zero entries"):
        load_pool(_write(tmp_path, []))


@pytest.mark.parametrize("missing", ["id", "text", "category"])
def test_missing_field_names_position(tmp_path, missing):
    bad = _entry("b", "Do b.")
    del bad[missing]
    with pytest.raises(GenomeError, match=rf"position 1.*'{missing}'"):
        load_pool(_write(tmp_path, [_entry("a"), bad]))


def test_non_mapping_entry_names_position(tmp_path):
    with pytest.raises(GenomeError, match="position 1"):
        load_pool(_write(tmp_path, [_entry("a"), "oops"]))


@pytest.mark.parametrize("bad_id", ["Bad_Id", "-lead", "", "x" * 65])
def test_invalid_id_named(tmp_path, bad_id):
    with pytest.raises(GenomeError) as ei:
        load_pool(_write(tmp_path, [_entry("a"), _entry(bad_id, "Other.")]))
    assert repr(bad_id) in str(ei.value)


def test_duplicate_id_named(tmp_path):
    with pytest.raises(GenomeError, match="duplicate.*'a'"):
        load_pool(_write(tmp_path, [_entry("a"), _entry("a", "Different.")]))


def test_empty_text_names_id(tmp_path):
    with pytest.raises(GenomeError, match="'b'.*empty"):
        load_pool(_write(tmp_path, [_entry("a"), _entry("b", "   ")]))


def test_overlong_text_names_id(tmp_path):
    with pytest.raises(GenomeError, match="'b'"):
        load_pool(
            _write(tmp_path, [_entry("a"), _entry("b", "x" * 11)]),
            GenomeLimits(max_rule_chars=10),
        )


def test_text_at_limit_accepted(tmp_path):
    pool = load_pool(
        _write(tmp_path, [_entry("a", "x" * 10)]), GenomeLimits(max_rule_chars=10)
    )
    assert "a" in pool.rules


def test_separator_line_names_id(tmp_path):
    with pytest.raises(GenomeError, match="'b'.*---"):
        load_pool(_write(tmp_path, [_entry("a"), _entry("b", "one\n  ---  \ntwo")]))


def test_normalized_duplicate_text_names_both_ids(tmp_path):
    entries = [_entry("a", "Do   the\nthing."), _entry("b", " Do the thing. ")]
    with pytest.raises(GenomeError) as ei:
        load_pool(_write(tmp_path, entries))
    assert "'b'" in str(ei.value) and "'a'" in str(ei.value)


# ---- rendering ----

POOL = RulePool(
    {
        "one": Rule("one", "First rule.", "style"),
        "two": Rule("two", "Second rule,\nwith continuation.\n- not an item", "testing"),
    }
)


def test_render_snapshot():
    out = render_steering(Genome(("two", "one")), POOL)
    assert out == (
        "---\n"
        "inclusion: always\n"
        "---\n"
        "# Project rules\n"
        "- Second rule,\n"
        "  with continuation.\n"
        "  - not an item\n"
        "- First rule.\n"
    )
    assert "\r" not in out
    assert out == render_steering(Genome(("two", "one")), POOL)
    assert parse_rendered(out) == [POOL.get("two").text, POOL.get("one").text]


def test_baseline_render_has_zero_bullets():
    out = render_steering(baseline_genome(), POOL)
    assert out == "---\ninclusion: always\n---\n# Project rules\n"
    assert not any(ln.startswith("- ") for ln in out.split("\n"))
    assert parse_rendered(out) == []


def test_render_unknown_id_names_id():
    with pytest.raises(GenomeError, match="ghost"):
        render_steering(Genome(("one", "ghost")), POOL)


@pytest.mark.parametrize(
    "md",
    [
        "",
        "# Project rules\n- a\n",
        "---\ninclusion: never\n---\n# Project rules\n",
        "--\ninclusion: always\n---\n",
    ],
)
def test_parse_malformed_front_matter(md):
    with pytest.raises(GenomeError, match="front matter"):
        parse_rendered(md)
