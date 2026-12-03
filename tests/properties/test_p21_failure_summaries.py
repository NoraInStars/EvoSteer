"""Property 21: failure summaries are filtered and bounded.

**Validates: Requirements 17.3**
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st

from evosteer.evaluate import JobKey, JobResult
from evosteer.mutator import MAX_FAILURE_MESSAGES, MAX_MESSAGE_CHARS, summarize_failures
from evosteer.runner import strip_ansi
from evosteer.scorer import Status

# No "\r" so text-mode reading cannot change newlines. No bare ESC: strip_ansi only
# removes well-formed CSI/OSC sequences (Property 15), which ansi_st supplies below.
text_st = st.text(
    alphabet=st.characters(blacklist_characters="\r\x1b", blacklist_categories=("Cs",)),
    max_size=60,
)
ansi_st = st.sampled_from(["\x1b[31m", "\x1b[0m", "\x1b[2K", "\x1b]0;title\x07"])
transcript_st = st.lists(st.one_of(text_st, ansi_st), max_size=8).map("".join)

scores_st = st.one_of(
    st.just(1.0),
    st.just(0.0),
    st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
)

# (status, score, messages, transcript or None for missing file)
spec_st = st.tuples(
    st.sampled_from([Status.OK, Status.OK, Status.HARNESS_ERROR]),
    st.one_of(st.none(), scores_st),
    st.lists(st.text(max_size=700), max_size=12),
    st.one_of(st.none(), transcript_st),
)


def _build(specs, gen_dir: Path) -> list[JobResult]:
    results = []
    for i, (status, score, msgs, transcript) in enumerate(specs):
        rel = f"t{i}.log"
        if transcript is not None:
            (gen_dir / rel).write_bytes(transcript.encode("utf-8"))
        key = JobKey(f"g{i}", f"task{i}", "h", i % 3, "fp")
        results.append(
            JobResult(
                key=key,
                status=status,
                score=None if status == Status.HARNESS_ERROR and score is None else score,
                seconds=1.0,
                attempts=1,
                credits=None,
                transcript_path=rel,
                failure_messages=tuple(msgs),
            )
        )
    return results


@settings(max_examples=100, deadline=None)
@given(
    st.lists(spec_st, max_size=15),
    st.integers(min_value=0, max_value=10),
    st.integers(min_value=0, max_value=120),
)
def test_failure_summaries_filtered_and_bounded(specs, max_items, tail_chars) -> None:
    with tempfile.TemporaryDirectory() as d:
        gen_dir = Path(d)
        results = _build(specs, gen_dir)
        by_task = {r.key.task_id: (r, specs[i][3]) for i, r in enumerate(results)}

        out = summarize_failures(results, max_items, tail_chars, gen_dir)

        eligible = [
            r for r in results if r.status == Status.OK and r.score is not None and r.score < 1.0
        ]
        assert len(out) <= max_items
        assert len(out) == min(max_items, len(eligible))

        # Worst first.
        scores = [s.score for s in out]
        assert scores == sorted(scores)

        # Selected items are the worst eligible ones.
        if len(eligible) > len(out) and out:
            cutoff = max(scores)
            assert all(r.score >= cutoff for r in eligible if r.key.task_id not in {s.task_id for s in out})

        for s in out:
            r, transcript = by_task[s.task_id]
            # Only OK, imperfect results appear.
            assert r.status == Status.OK
            assert r.score is not None and r.score < 1.0
            assert s.score == r.score

            # Messages bounded and a prefix-truncation of the originals.
            assert len(s.failure_messages) <= MAX_FAILURE_MESSAGES
            assert all(len(m) <= MAX_MESSAGE_CHARS for m in s.failure_messages)
            assert s.failure_messages == tuple(
                m[:MAX_MESSAGE_CHARS] for m in r.failure_messages[:MAX_FAILURE_MESSAGES]
            )

            # Transcript tail bounded, ANSI-stripped, and the tail of the file.
            assert len(s.transcript_tail) <= tail_chars
            if transcript is None or tail_chars == 0:
                assert s.transcript_tail == ""
            else:
                assert "\x1b" not in s.transcript_tail
                assert s.transcript_tail == strip_ansi(transcript)[-tail_chars:]


def test_no_gen_dir_gives_empty_tail() -> None:
    r = JobResult(
        JobKey("g", "t", "h", 0, "fp"), Status.OK, 0.5, 1.0, 1, None, "x.log", ("boom",)
    )
    out = summarize_failures([r], 3, 100, None)
    assert len(out) == 1 and out[0].transcript_tail == "" and out[0].failure_messages == ("boom",)


def test_harness_error_and_perfect_excluded() -> None:
    k = JobKey("g", "t", "h", 0, "fp")
    results = [
        JobResult(k, Status.HARNESS_ERROR, None, 1.0, 1, None, "", ()),
        JobResult(k, Status.OK, 1.0, 1.0, 1, None, "", ()),
    ]
    assert summarize_failures(results, 5, 100) == []
