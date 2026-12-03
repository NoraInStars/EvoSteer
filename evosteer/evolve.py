"""Pure evolutionary operators: selection and initialization.

No I/O, no clock, no global RNG. All randomness comes from an injected
``random.Random``.
"""

from __future__ import annotations

import hashlib
from random import Random
from typing import Mapping, Sequence

import dataclasses

from .evaluate import BudgetExceeded, Fitness
from .genome import Genome, GenomeLimits, RulePool, validate_genome
from .mutator import FailureSummary, MutationOutcome, Mutator


def generation_rng(seed: int, gen: int) -> Random:
    """Random seeded from SHA-256 of ``"<seed>:<gen>"``."""
    digest = hashlib.sha256(f"{seed}:{gen}".encode("utf-8")).digest()
    return Random(int.from_bytes(digest, "big"))


def _total_chars(g: Genome, pool: RulePool) -> int:
    return sum(len(pool.rules[r].text) for r in g.rule_ids if r in pool.rules)


def sort_key(
    g: Genome, scores: Mapping[str, Fitness], pool: RulePool
) -> tuple[int, float, int, str]:
    """Ascending sort key: numeric mean desc, null/unevaluated last, shorter, then id."""
    gid = g.genome_id
    f = scores.get(gid)
    mean = f.mean if f is not None else None
    if mean is None:
        return (1, 0.0, _total_chars(g, pool), gid)
    return (0, -float(mean), _total_chars(g, pool), gid)


def rank(
    pop: Sequence[Genome], scores: Mapping[str, Fitness], pool: RulePool
) -> list[Genome]:
    """Every input genome exactly once, best first."""
    return sorted(pop, key=lambda g: sort_key(g, scores, pool))


def select_elites(
    pop: Sequence[Genome],
    scores: Mapping[str, Fitness],
    k: int,
    pool: RulePool,
) -> list[Genome]:
    """First ``k`` genomes of the ranking with distinct genome ids."""
    out: list[Genome] = []
    seen: set[str] = set()
    for g in rank(pop, scores, pool):
        if len(out) >= k:
            break
        if g.genome_id in seen:
            continue
        seen.add(g.genome_id)
        out.append(g)
    return out


def pick_best(
    pop: Sequence[Genome], scores: Mapping[str, Fitness], pool: RulePool
) -> Genome:
    """First genome in the ranking."""
    if not pop:
        raise ValueError("cannot pick best of an empty population")
    return min(pop, key=lambda g: sort_key(g, scores, pool))


def tournament(
    pop: Sequence[Genome],
    scores: Mapping[str, Fitness],
    rng: Random,
    size: int,
    pool: RulePool,
) -> Genome:
    """Draw ``size`` genomes (with replacement) and return the best-ranked."""
    if not pop:
        raise ValueError("cannot run a tournament on an empty population")
    drawn = [pop[rng.randrange(len(pop))] for _ in range(max(1, size))]
    return pick_best(drawn, scores, pool)


def _random_genome(
    ids: Sequence[str], rng: Random, pool: RulePool, limits: GenomeLimits
) -> Genome | None:
    hi = min(limits.max_rules, len(ids))
    lo = min(max(limits.min_rules, 1), hi)
    if hi < 1:
        return None
    n = rng.randint(lo, hi)
    g = Genome(rule_ids=tuple(rng.sample(list(ids), n)), origin="init")
    return g if not validate_genome(g, pool, limits) else None


def init_population(
    pool: RulePool,
    rng: Random,
    size: int,
    limits: GenomeLimits,
    seeds: Sequence[Genome] = (),
) -> list[Genome]:
    """Seeds first in order, then distinct valid random genomes up to ``size``."""
    pop: list[Genome] = []
    seen: set[str] = set()
    for s in seeds:
        if len(pop) >= size:
            break
        if s.genome_id in seen:
            continue
        seen.add(s.genome_id)
        pop.append(s)

    ids = sorted(pool.rules)
    attempts = 0
    max_attempts = 200 * max(size, 1)
    while len(pop) < size:
        if attempts >= max_attempts:
            raise ValueError(
                f"could not build {size} distinct valid genomes from the rule pool "
                f"(got {len(pop)})"
            )
        attempts += 1
        g = _random_genome(ids, rng, pool, limits)
        if g is None or g.genome_id in seen:
            continue
        seen.add(g.genome_id)
        pop.append(g)
    return pop


# ---------------------------------------------------------------------------
# Crossover, repair and structural mutation
# ---------------------------------------------------------------------------


def _usable(rid: str, pool: RulePool, limits: GenomeLimits) -> bool:
    rule = pool.rules.get(rid)
    return rule is not None and len(rule.text) <= limits.max_rule_chars


def repair(
    ids: Sequence[str],
    donors: Sequence[str],
    rng: Random,
    limits: GenomeLimits,
    pool: RulePool,
) -> tuple[str, ...]:
    """Dedupe, drop unknown/oversized ids, trim to limits, top up from donors.

    Order of the surviving ids is preserved. Donors are tried in a random order
    and only added until ``min_rules`` is reached.
    """
    out: list[str] = []
    seen: set[str] = set()
    total = 0
    for rid in ids:
        if rid in seen or not _usable(rid, pool, limits):
            continue
        seen.add(rid)
        if len(out) >= limits.max_rules:
            break
        size = len(pool.rules[rid].text)
        if total + size > limits.max_total_chars:
            continue
        out.append(rid)
        total += size

    if len(out) < limits.min_rules:
        candidates: list[str] = []
        cand_seen: set[str] = set()
        for rid in donors:
            if rid in seen or rid in cand_seen or not _usable(rid, pool, limits):
                continue
            cand_seen.add(rid)
            candidates.append(rid)
        rng.shuffle(candidates)
        for rid in candidates:
            if len(out) >= limits.min_rules:
                break
            size = len(pool.rules[rid].text)
            if len(out) >= limits.max_rules or total + size > limits.max_total_chars:
                continue
            out.append(rid)
            total += size
    return tuple(out)


def crossover(
    a: Genome, b: Genome, rng: Random, limits: GenomeLimits, pool: RulePool
) -> Genome:
    """One-point crossover (prefix of ``a`` + suffix of ``b``), repaired to validity."""
    cut_a = rng.randint(0, len(a.rule_ids))
    cut_b = rng.randint(0, len(b.rule_ids))
    combined = list(a.rule_ids[:cut_a]) + list(b.rule_ids[cut_b:])
    donors = list(a.rule_ids) + list(b.rule_ids)
    ids = repair(combined, donors, rng, limits, pool)
    return Genome(
        rule_ids=ids, parents=(a.genome_id, b.genome_id), origin="crossover"
    )


def structural_mutate(
    g: Genome, pool: RulePool, rng: Random, limits: GenomeLimits
) -> Genome:
    """Apply exactly one legal operator among add/remove/swap/move.

    Returns an identity mutant (same ids, origin ``mutation``) if none is legal.
    """
    ids = list(g.rule_ids)
    n = len(ids)
    sizes = {r: len(pool.rules[r].text) for r in ids if r in pool.rules}
    total = sum(sizes.values())
    used = set(ids)
    unused = [r for r in sorted(pool.rules) if r not in used and _usable(r, pool, limits)]

    legal: list[str] = []
    add_cands: list[str] = []
    if n < limits.max_rules:
        add_cands = [
            r for r in unused if total + len(pool.rules[r].text) <= limits.max_total_chars
        ]
        if add_cands:
            legal.append("add")
    if n > limits.min_rules and n >= 1:
        legal.append("remove")
    swap_pairs: list[tuple[int, str]] = []
    for i, old in enumerate(ids):
        base = total - sizes.get(old, 0)
        for r in unused:
            if base + len(pool.rules[r].text) <= limits.max_total_chars:
                swap_pairs.append((i, r))
    if swap_pairs:
        legal.append("swap")
    if n >= 2:
        legal.append("move")

    if not legal:
        return Genome(rule_ids=g.rule_ids, parents=(g.genome_id,), origin="mutation")

    op = legal[rng.randrange(len(legal))]
    if op == "add":
        rid = add_cands[rng.randrange(len(add_cands))]
        ids.insert(rng.randint(0, n), rid)
    elif op == "remove":
        del ids[rng.randrange(n)]
    elif op == "swap":
        i, rid = swap_pairs[rng.randrange(len(swap_pairs))]
        ids[i] = rid
    else:  # move
        i = rng.randrange(n)
        item = ids.pop(i)
        j = rng.randrange(n - 1)
        if j >= i:
            j += 1
        ids.insert(j, item)
    return Genome(rule_ids=tuple(ids), parents=(g.genome_id,), origin="mutation")


# ---------------------------------------------------------------------------
# Breeding
# ---------------------------------------------------------------------------


def breed(
    elites: Sequence[Genome],
    scores: Mapping[str, Fitness],
    rng: Random,
    n_children: int,
    pool: RulePool,
    limits: GenomeLimits,
    mutator: Mutator | None,
    p_llm: float,
    p_crossover: float,
    tournament_size: int = 2,
    failures: Mapping[str, Sequence[FailureSummary]] | None = None,
) -> tuple[list[Genome], RulePool, list[MutationOutcome]]:
    """Produce exactly ``n_children`` children.

    Returns ``(children, pool, outcomes)``: the children in order, the input
    pool extended by every rule added by the mutator, and one MutationOutcome
    per mutator-routed child (LLM or fallback), in breed order.

    Per child the main ``rng`` is consumed as: tournament draws for parent 1,
    one ``random()`` for crossover, tournament draws for parent 2 and the
    crossover draws (only if crossing over), one ``random()`` for the LLM
    choice, then either structural mutation on the main rng (non-LLM child) or
    exactly one ``getrandbits(64)`` seeding ``sub_rng`` (LLM child). Everything
    the mutator or the fallback needs comes from ``sub_rng`` (fallback uses a
    fresh ``Random`` with the same seed), so main-rng consumption never depends
    on the mutator's outcome.

    ``failures`` maps a parent genome_id to its FailureSummaries; the child's
    own id is tried first, then its parents' ids in order.
    """
    children: list[Genome] = []
    outcomes: list[MutationOutcome] = []
    if n_children <= 0:
        return children, pool, outcomes
    if not elites:
        raise ValueError("cannot breed from an empty elite set")

    for _ in range(n_children):
        p1 = tournament(elites, scores, rng, tournament_size, pool)
        if rng.random() < p_crossover:
            p2 = tournament(elites, scores, rng, tournament_size, pool)
            base = crossover(p1, p2, rng, limits, pool)
        else:
            base = p1

        if rng.random() < p_llm:
            seed = rng.getrandbits(64)
            sub_rng = Random(seed)
            reason = "no mutator"
            outcome: MutationOutcome | None = None
            if mutator is not None:
                fl: Sequence[FailureSummary] = ()
                if failures:
                    for gid in (base.genome_id, *base.parents):
                        if gid in failures:
                            fl = failures[gid]
                            break
                try:
                    outcome = mutator.mutate(base, pool, sub_rng, fl)
                except BudgetExceeded:
                    reason = "budget"
                    outcome = None
                if outcome is not None:
                    cand_pool = pool.with_rules(outcome.new_rules)
                    if outcome.source == "llm" and not validate_genome(
                        outcome.genome, cand_pool, limits
                    ):
                        g = outcome.genome
                        if g.origin != "llm":
                            g = dataclasses.replace(g, origin="llm")
                        outcome = dataclasses.replace(outcome, genome=g)
                        pool = cand_pool
                    elif outcome.source == "fallback" and not validate_genome(
                        outcome.genome, cand_pool, limits
                    ):
                        g = outcome.genome
                        if g.origin != "fallback":
                            g = dataclasses.replace(g, origin="fallback")
                        outcome = dataclasses.replace(outcome, genome=g)
                        pool = cand_pool
                    else:
                        reason = "invalid mutator outcome"
                        outcome = None
            if outcome is None:
                mutant = structural_mutate(base, pool, Random(seed), limits)
                mutant = dataclasses.replace(mutant, origin="fallback")
                outcome = MutationOutcome(
                    genome=mutant, new_rules=(), source="fallback", reason=reason
                )
            outcomes.append(outcome)
            children.append(outcome.genome)
        else:
            children.append(structural_mutate(base, pool, rng, limits))
    return children, pool, outcomes
