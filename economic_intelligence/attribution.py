"""Economic credit assignment over a set of contributions.

Contributions are scored with a characteristic function v(S): the outcome
value obtained when only the contributions in coalition S are used. In this
benchmark v(S) is computed by actually re-grading the merged output of S
against the hidden truth (counterfactual re-assembly, with no re-execution
needed because the outputs are recorded). That is an ablation, not an
inference from the trace.

Methods compared:
  equal_split        participation-based (the naive baseline: rewards showing up)
  cost_proportional  rewards spending
  leave_one_out      v(N) - v(N \\ {i}); gives perfect substitutes zero each
  shapley_exact      exact Shapley (n <= 12)
  shapley_mc         permutation-sampling Shapley with a standard-error estimate
"""
from __future__ import annotations

import itertools
import math
import random
from typing import Callable, Sequence

from .contracts import AttributionRecord
from .tasks import item_correctness

CharFn = Callable[[frozenset], float]


def equal_split(players: Sequence[str], total: float) -> dict[str, float]:
    return {p: total / len(players) for p in players}


def cost_proportional(costs: dict[str, float], total: float) -> dict[str, float]:
    s = sum(costs.values())
    return {p: (c / s * total if s else 0.0) for p, c in costs.items()}


def leave_one_out(v: CharFn, players: Sequence[str]) -> dict[str, float]:
    full = frozenset(players)
    vn = v(full)
    return {p: vn - v(full - {p}) for p in players}


def shapley_exact(v: CharFn, players: Sequence[str]) -> dict[str, float]:
    n = len(players)
    if n > 12:
        raise ValueError("exact Shapley limited to 12 players; use shapley_mc")
    cache: dict[frozenset, float] = {}

    def val(s):
        if s not in cache:
            cache[s] = v(s)
        return cache[s]
    phi = {p: 0.0 for p in players}
    for p in players:
        others = [q for q in players if q != p]
        for k in range(len(others) + 1):
            w = math.factorial(k) * math.factorial(n - k - 1) / math.factorial(n)
            for S in itertools.combinations(others, k):
                s = frozenset(S)
                phi[p] += w * (val(s | {p}) - val(s))
    return phi


def shapley_mc(v: CharFn, players: Sequence[str], samples: int, rng: random.Random) -> tuple[dict, dict]:
    contrib = {p: [] for p in players}
    for _ in range(samples):
        order = list(players)
        rng.shuffle(order)
        s: frozenset = frozenset()
        prev = v(s)
        for p in order:
            s = s | {p}
            cur = v(s)
            contrib[p].append(cur - prev)
            prev = cur
    mean = {p: sum(x) / len(x) for p, x in contrib.items()}
    se = {p: (math.sqrt(sum((y - mean[p]) ** 2 for y in x) / max(len(x) - 1, 1)) / math.sqrt(len(x)))
          for p, x in contrib.items()}
    return mean, se


def regrade_char_fn(category: str, truth_items: list, value: float,
                    contributions: dict[str, tuple[list[int], list]]) -> CharFn:
    """v(S) = value x fraction of parent items correct when only S's recorded outputs are merged.

    contributions: player -> (parent item indices it covered, its output for those items).
    An item counts as correct if ANY player in S produced a correct answer for it.
    """
    n = len(truth_items)
    per_player: dict[str, set[int]] = {}
    for p, (idx, outp) in contributions.items():
        if category == "contacts":
            sub_truth = sorted({truth_items[i] for i in idx})
            ok = item_correctness(category, outp, sub_truth)
            good_emails = {e for e, c in zip(sub_truth, ok) if c}
            per_player[p] = {i for i in idx if truth_items[i] in good_emails}
        else:
            ok = item_correctness(category, outp, [truth_items[i] for i in idx])
            per_player[p] = {i for i, c in zip(idx, ok) if c}

    def v(S: frozenset) -> float:
        covered = set().union(*(per_player[p] for p in S)) if S else set()
        return value * len(covered) / n
    return v


def attribute(outcome_id: str, method: str, players: list[str], costs: dict[str, float], v: CharFn,
              total_reward: float, rng: random.Random | None = None) -> AttributionRecord:
    unc = None
    if method == "equal_split":
        m = equal_split(players, total_reward)
    elif method == "cost_proportional":
        m = cost_proportional(costs, total_reward)
    elif method == "leave_one_out":
        m = leave_one_out(v, players)
    elif method == "shapley_exact":
        m = shapley_exact(v, players)
    elif method == "shapley_mc":
        m, se = shapley_mc(v, players, 200, rng or random.Random(0))
        unc = max(se.values()) if se else 0.0
    else:
        raise ValueError(method)
    return AttributionRecord(outcome_id=outcome_id, contributing_execution_ids=players, direct_costs=costs,
                             marginal_contributions={k: round(x, 6) for k, x in m.items()}, method=method,
                             uncertainty=unc)
