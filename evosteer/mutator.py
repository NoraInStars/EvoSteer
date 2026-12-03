"""LLM-guided mutation: shared data types and the Mutator protocol.

This module must not import ``evolve`` (``evolve`` imports it).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from random import Random
from typing import Protocol, Sequence

from .genome import Genome, Rule, RulePool


@dataclass(frozen=True)
class FailureSummary:
    task_id: str
    score: float
    failure_messages: tuple[str, ...]
    transcript_tail: str


@dataclass(frozen=True)
class MutationOutcome:
    genome: Genome
    new_rules: tuple[Rule, ...]
    source: str  # "llm" | "fallback"
    reason: str = ""


class Mutator(Protocol):
    def mutate(
        self,
        parent: Genome,
        pool: RulePool,
        rng: Random,
        failures: Sequence[FailureSummary],
    ) -> MutationOutcome: ...


# ---------------------------------------------------------------------------
# Failure summaries, prompt building, parsing and validation
# ---------------------------------------------------------------------------

import json  # noqa: E402
import re  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Iterable, TYPE_CHECKING  # noqa: E402

from .genome import GenomeLimits  # noqa: E402
from .runner import strip_ansi  # noqa: E402
from .scorer import Status  # noqa: E402
from .util import sha256_hex  # noqa: E402

if TYPE_CHECKING:  # pragma: no cover
    from .evaluate import JobResult

MAX_FAILURE_MESSAGES = 5
MAX_MESSAGE_CHARS = 300
MAX_RATIONALE_CHARS = 1000

_FENCE_RE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\r?\n(.*?)```", re.DOTALL)


def _read_tail(path: Path, tail_chars: int) -> str:
    if tail_chars <= 0:
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""
    return strip_ansi(text)[-tail_chars:]


def summarize_failures(
    results: "Iterable[JobResult]",
    max_items: int,
    tail_chars: int,
    gen_dir: Path | str | None = None,
) -> list[FailureSummary]:
    """Summaries of OK results with score < 1.0, worst first, at most ``max_items``."""
    if max_items <= 0:
        return []
    low = [
        r
        for r in results
        if r.status == Status.OK and r.score is not None and r.score < 1.0
    ]
    low.sort(key=lambda r: (r.score, r.key.task_id, r.key.repeat))
    out: list[FailureSummary] = []
    for r in low[:max_items]:
        tail = ""
        if gen_dir is not None and r.transcript_path:
            tail = _read_tail(Path(gen_dir) / r.transcript_path, tail_chars)
        msgs = tuple(
            str(m)[:MAX_MESSAGE_CHARS] for m in tuple(r.failure_messages)[:MAX_FAILURE_MESSAGES]
        )
        out.append(FailureSummary(r.key.task_id, float(r.score), msgs, tail))
    return out


def build_mutator_prompt(
    parent_rules: Sequence[Rule],
    failures: Sequence[FailureSummary],
    limits: GenomeLimits,
) -> str:
    parts: list[str] = [
        "You improve a steering document (a list of rules) for a coding agent.",
        "Rewrite the rule list so the agent fails fewer tasks.",
        "",
        "## Current rules",
    ]
    if parent_rules:
        for r in parent_rules:
            parts.append(f"- id: {r.id}\n  text: {r.text}")
    else:
        parts.append("(none)")
    parts += ["", "## Observed failures"]
    if failures:
        for f in failures:
            parts.append(f"### task {f.task_id} (score {f.score:.3f})")
            for m in f.failure_messages:
                parts.append(f"- {m}")
            if f.transcript_tail:
                parts.append("transcript tail:")
                parts.append(f.transcript_tail)
    else:
        parts.append("(none)")
    parts += [
        "",
        "## Output format",
        "Respond with a single JSON object and nothing else (no prose, no markdown):",
        '{"rules": [{"text": "<rule text>", "keep_id": null}, '
        '{"text": "<unchanged text>", "keep_id": "<existing rule id>"}], '
        '"rationale": "<optional short explanation>"}',
        f'- "rules" must hold between 1 and {limits.max_rules} entries.',
        f'- Each "text" must be 1 to {limits.max_rule_chars} characters.',
        '- Set "keep_id" to an id from the current rules to reuse that rule unchanged; '
        "otherwise set it to null and provide new text.",
        f'- "rationale" is optional and at most {MAX_RATIONALE_CHARS} characters.',
        "Output JSON only.",
    ]
    return "\n".join(parts) + "\n"


def _first_rules_dict(text: str) -> dict | None:
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            obj, _ = dec.raw_decode(text, i)
        except (ValueError, RecursionError):
            obj = None
        if isinstance(obj, dict) and "rules" in obj:
            return obj
        i = text.find("{", i + 1)
    return None


def extract_json_object(text: str) -> dict | None:
    """First JSON object containing key "rules" (fenced blocks first, then raw text)."""
    try:
        if not isinstance(text, str):
            return None
        clean = strip_ansi(text)
        for m in _FENCE_RE.finditer(clean):
            found = _first_rules_dict(m.group(1))
            if found is not None:
                return found
        return _first_rules_dict(clean)
    except Exception:
        return None


def validate_mutator_payload(
    obj: object,
    limits: GenomeLimits,
    parent_ids: Iterable[str] | None = None,
) -> list[str]:
    """Return schema violations; [] means valid. Never raises."""
    try:
        return _validate_payload(obj, limits, parent_ids)
    except Exception as e:
        return [f"payload could not be validated: {type(e).__name__}: {e}"]


def _validate_payload(obj, limits, parent_ids) -> list[str]:
    if not isinstance(obj, dict):
        return ["payload is not a JSON object"]
    errors: list[str] = []
    allowed = None if parent_ids is None else set(parent_ids)
    rules = obj.get("rules")
    if not isinstance(rules, list):
        errors.append("'rules' must be a list")
    else:
        if not 1 <= len(rules) <= limits.max_rules:
            errors.append(f"'rules' has {len(rules)} entries, expected 1..{limits.max_rules}")
        for i, entry in enumerate(rules):
            where = f"rules[{i}]"
            if not isinstance(entry, dict):
                errors.append(f"{where} is not an object")
                continue
            text = entry.get("text")
            if not isinstance(text, str):
                errors.append(f"{where}.text must be a string")
            elif not 1 <= len(text.strip()) <= limits.max_rule_chars:
                errors.append(
                    f"{where}.text has {len(text.strip())} chars, expected 1..{limits.max_rule_chars}"
                )
            keep = entry.get("keep_id")
            if keep is not None:
                if not isinstance(keep, str):
                    errors.append(f"{where}.keep_id must be a string or null")
                elif allowed is not None and keep not in allowed:
                    errors.append(f"{where}.keep_id {keep!r} is not a parent rule id")
    if "rationale" in obj:
        rat = obj["rationale"]
        if not isinstance(rat, str):
            errors.append("'rationale' must be a string")
        elif len(rat) > MAX_RATIONALE_CHARS:
            errors.append(f"'rationale' has {len(rat)} chars, limit is {MAX_RATIONALE_CHARS}")
    return errors


def payload_to_genome(
    obj: dict, parent: Genome, pool: RulePool
) -> tuple[Genome, tuple[Rule, ...]]:
    """Build a child genome from a validated payload. Duplicate ids are dropped."""
    ids: list[str] = []
    new_rules: dict[str, Rule] = {}
    for entry in obj["rules"]:
        keep = entry.get("keep_id")
        if keep is not None:
            rid = pool.get(keep).id  # reuse unchanged; raises GenomeError if unknown
        else:
            text = entry["text"].strip()
            rid = "llm-" + sha256_hex(text)[:8]
            if rid not in pool.rules and rid not in new_rules:
                new_rules[rid] = Rule(id=rid, text=text, category="llm", origin="llm")
        if rid not in ids:
            ids.append(rid)
    genome = Genome(rule_ids=tuple(ids), parents=(parent.genome_id,), origin="llm")
    return genome, tuple(new_rules.values())


# ---------------------------------------------------------------------------
# LlmMutator
# ---------------------------------------------------------------------------

import logging  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402

from .evaluate import BudgetGuard, build_base_env  # noqa: E402  (evaluate does not import mutator)
from .genome import validate_genome  # noqa: E402
from .runner import Runner, RunnerConfig, build_env, call_runner, classify_run  # noqa: E402
from .util import atomic_write, mask_secret  # noqa: E402

logger = logging.getLogger(__name__)

MUTATOR_AGENT_NAME = "mutator"
MUTATOR_TRANSCRIPT_DIR = "transcripts"


class LlmMutator:
    """Rewrites a parent's rules through the ``mutator`` agent.

    ``mutate`` returns ``source="llm"`` only on success. Every other failure
    returns ``source="fallback"`` with a structural mutation of the parent
    (origin "fallback") and the reason. Only ``BudgetExceeded`` escapes.
    """

    def __init__(
        self,
        runner: Runner,
        budget: BudgetGuard,
        limits: GenomeLimits,
        mutator_agent: dict,
        gen_dir: Path | str,
        env_passthrough: Sequence[str] = RunnerConfig().env_passthrough,
        environ: "dict[str, str] | None" = None,
        timeout: int = 300,
        tmp_root: Path | str | None = None,
        auth_mode: str = "api_key",
        cancel: "Callable[[], bool] | None" = None,
    ):
        self.cancel = cancel
        self.auth_mode = auth_mode
        self.runner = runner
        self.budget = budget
        self.limits = limits
        self.mutator_agent = mutator_agent
        self.gen_dir = Path(gen_dir)
        self.env_passthrough = tuple(env_passthrough)
        self.environ = environ
        self.timeout = timeout
        self.tmp_root = None if tmp_root is None else str(tmp_root)
        self._lock = threading.Lock()
        self._counter = 0

    def _next_index(self) -> int:
        with self._lock:
            n = self._counter
            self._counter += 1
            return n

    def _fallback(
        self, parent: Genome, pool: RulePool, rng: Random, reason: str
    ) -> MutationOutcome:
        """Structurally mutated parent (origin "fallback") plus the failure reason."""
        from .evolve import structural_mutate  # lazy: evolve imports this module

        logger.warning("mutator fallback: %s", reason)
        g = structural_mutate(parent, pool, rng, self.limits)
        g = dataclasses.replace(g, origin="fallback", parents=(parent.genome_id,))
        return MutationOutcome(genome=g, new_rules=(), source="fallback", reason=reason)

    def mutate(
        self,
        parent: Genome,
        pool: RulePool,
        rng: Random,
        failures: Sequence[FailureSummary],
    ) -> MutationOutcome:
        from .evaluate import BudgetExceeded

        self.budget.reserve("mutator")  # BudgetExceeded propagates
        try:
            return self._run(parent, pool, rng, failures)
        except BudgetExceeded:
            raise
        except Exception as e:  # noqa: BLE001 - mutate must not raise
            return self._fallback(
                parent, pool, rng, f"mutator_error: {type(e).__name__}: {e}"
            )

    def _run(
        self, parent: Genome, pool: RulePool, rng: Random, failures: Sequence[FailureSummary]
    ) -> MutationOutcome:
        n = self._next_index()
        workdir = Path(tempfile.mkdtemp(prefix="evosteer-mutator-", dir=self.tmp_root))
        try:
            agent_path = workdir / ".kiro" / "agents" / f"{MUTATOR_AGENT_NAME}.json"
            agent_path.parent.mkdir(parents=True, exist_ok=True)
            agent_path.write_text(json.dumps(self.mutator_agent, indent=2), encoding="utf-8")
            rules = [pool.get(i) for i in parent.rule_ids]
            prompt = build_mutator_prompt(rules, failures, self.limits)
            env = build_base_env(
                self.auth_mode,
                self.env_passthrough,
                os.environ if self.environ is None else self.environ,
            )
            run = call_runner(
                self.runner, workdir, prompt, agent=MUTATOR_AGENT_NAME, timeout=self.timeout,
                env=env, prefix=(), cancel=self.cancel,
            )
            self.budget.record_credits(run.credits)
            text = (
                f"# agent: {MUTATOR_AGENT_NAME}\n"
                f"# code: {run.code}\n"
                f"# seconds: {run.seconds:.3f}\n"
                f"# timed_out: {run.timed_out}\n"
                f"--- stdout ---\n{run.stdout}\n"
                f"--- stderr ---\n{run.stderr}\n"
            )
            try:
                atomic_write(
                    self.gen_dir / MUTATOR_TRANSCRIPT_DIR / f"mutator-{n}.txt", mask_secret(text)
                )
            except OSError as e:
                logger.warning("cannot write mutator transcript: %s", e)

            status = classify_run(run)
            if not status.ok:
                return self._fallback(parent, pool, rng, "mutator_harness_error")
            obj = extract_json_object(run.stdout)
            if obj is None:
                return self._fallback(parent, pool, rng, "no_json")
            errors = validate_mutator_payload(obj, self.limits, pool.rules.keys())
            if errors:
                return self._fallback(parent, pool, rng, "schema: " + "; ".join(errors)[:500])
            genome, new_rules = payload_to_genome(obj, parent, pool)
            gerrs = validate_genome(genome, pool.with_rules(new_rules), self.limits)
            if gerrs:
                return self._fallback(parent, pool, rng, "genome: " + "; ".join(map(str, gerrs))[:500])
            return MutationOutcome(genome=genome, new_rules=new_rules, source="llm")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
