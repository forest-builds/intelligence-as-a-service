"""Economic memory and success-probability estimators.

The EvidenceStore is append-only. It accepts an observation only if it points at
a verification receipt whose signature checks out. Self-reported reputation,
seller claims and unsigned "reviews" are never evidence.

Estimators expose `estimate(cap, ctx) -> (mean, uncertainty, n)` and optionally
`sample(...)` for Thompson sampling:
  * ClaimsEstimator: trusts the provider's claimed_quality (what static
    capability-aware routing does in practice).
  * BetaEstimator: Beta-Bernoulli posterior per (capability, version, category,
    difficulty). Its prior has two parts: (a) pooled evidence for the same capability
    and category at other difficulties, down-weighted, and (b) the provider claim
    with very small pseudo-count weight. It applies exponential forgetting (gamma)
    for drift, and a version change discounts old-version evidence (staleness).
  * OracleEstimator: true success rates measured offline on a large calibration
    sample. Used ONLY to compute regret, never available to evaluated routers.
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from .contracts import CapabilityDescriptor, LearningObservation
from .verification import Verifier


class EvidenceStore:
    def __init__(self, verifier: Verifier):
        self._verifier = verifier
        self.observations: list[LearningObservation] = []
        self.rejected: int = 0
        self._receipts: dict[str, object] = {}

    def register_receipt(self, receipt) -> None:
        self._receipts[receipt.verification_id] = receipt

    def append(self, obs: LearningObservation) -> bool:
        r = self._receipts.get(obs.verification_id)
        if r is None or not self._verifier.check_receipt(r) or r.signature != obs.signature:
            self.rejected += 1
            return False
        if (r.verdict == "pass") != obs.success or r.method != "hidden_tests":
            self.rejected += 1
            return False
        self.observations.append(obs)
        return True


@dataclass
class _Cell:
    a: float = 0.0   # discounted successes
    b: float = 0.0   # discounted failures
    version: str = ""


class ClaimsEstimator:
    name = "claims"

    def availability(self, cap):
        return cap.availability

    def update_availability(self, cap_id, delivered):
        pass

    def estimate(self, cap: CapabilityDescriptor, ctx: dict) -> tuple[float, float, float]:
        return cap.claimed_quality, 0.0, 0.0

    def sample(self, cap, ctx, rng):
        return cap.claimed_quality

    def update(self, obs: LearningObservation, cap: CapabilityDescriptor) -> None:
        pass


class OracleEstimator:
    """Table values already fold in availability (an unavailable call counts as a failure)."""
    name = "oracle"

    def availability(self, cap):
        return 1.0

    def update_availability(self, cap_id, delivered):
        pass

    def __init__(self, table: dict[tuple[str, str, str], float]):
        self.table = table

    def estimate(self, cap, ctx):
        return self.table.get((cap.capability_id, ctx["category"], ctx["difficulty"]), 0.0), 0.0, math.inf

    def sample(self, cap, ctx, rng):
        return self.estimate(cap, ctx)[0]

    def update(self, obs, cap):
        pass


class BetaEstimator:
    name = "beta"

    def __init__(self, gamma: float = 1.0, claim_weight: float = 1.0, pool_weight: float = 0.25,
                 version_discount: float = 0.1):
        self.gamma = gamma
        self.claim_weight = claim_weight
        self.pool_weight = pool_weight
        self.version_discount = version_discount
        self.cells: dict[tuple[str, str, str], _Cell] = defaultdict(_Cell)
        self.avail: dict[str, list[float]] = {}   # capability -> [delivered, unavailable] (system-observed)
        self.frozen = False

    def availability(self, cap: CapabilityDescriptor) -> float:
        d, u = self.avail.get(cap.capability_id, [0.0, 0.0])
        a0 = 1.0 + self.claim_weight * cap.availability
        b0 = 1.0 + self.claim_weight * (1 - cap.availability)
        return (a0 + d) / (a0 + b0 + d + u)

    def update_availability(self, cap_id: str, delivered: bool) -> None:
        if self.frozen:
            return
        c = self.avail.setdefault(cap_id, [0.0, 0.0])
        c[0] = self.gamma * c[0] + (1.0 if delivered else 0.0)
        c[1] = self.gamma * c[1] + (0.0 if delivered else 1.0)

    def _prior(self, cap: CapabilityDescriptor, ctx: dict) -> tuple[float, float]:
        a = 1.0 + self.claim_weight * cap.claimed_quality
        b = 1.0 + self.claim_weight * (1 - cap.claimed_quality)
        for (cid, cat, diff), c in self.cells.items():
            if cid == cap.capability_id and cat == ctx["category"] and diff != ctx["difficulty"]:
                a += self.pool_weight * c.a
                b += self.pool_weight * c.b
        return a, b

    def _posterior(self, cap, ctx) -> tuple[float, float, float]:
        a0, b0 = self._prior(cap, ctx)
        c = self.cells.get((cap.capability_id, ctx["category"], ctx["difficulty"]))
        if c is None:
            return a0, b0, 0.0
        w = 1.0 if c.version == cap.version else self.version_discount  # stale-version evidence
        return a0 + w * c.a, b0 + w * c.b, w * (c.a + c.b)

    def estimate(self, cap, ctx):
        a, b, n = self._posterior(cap, ctx)
        mean = a / (a + b)
        sd = math.sqrt(a * b / ((a + b) ** 2 * (a + b + 1)))
        return mean, sd, n

    def sample(self, cap, ctx, rng: random.Random) -> float:
        a, b, _ = self._posterior(cap, ctx)
        return rng.betavariate(a, b)

    def update(self, obs: LearningObservation, cap: CapabilityDescriptor) -> None:
        if self.frozen:
            return
        key = (obs.capability_id, obs.category, obs.difficulty)
        c = self.cells[key]
        if c.version and c.version != obs.capability_version:
            c.a *= self.version_discount   # carry forward a faint memory of the old version
            c.b *= self.version_discount
        c.version = obs.capability_version
        c.a = self.gamma * c.a + (1.0 if obs.success else 0.0)
        c.b = self.gamma * c.b + (0.0 if obs.success else 1.0)

    # ---- additive helpers for durable memory (memory.SQLiteEvidenceStore.replay_into) ----
    def snapshot(self) -> dict[tuple[str, str, str], tuple[float, float, str]]:
        """Plain copy of the quality cells: key -> (a, b, version). For tests and diagnostics."""
        return {k: (c.a, c.b, c.version) for k, c in self.cells.items()}

    def decay_all(self, factor: float) -> None:
        """Multiply every quality cell's pseudo-counts by `factor` (session-level staleness)."""
        for c in self.cells.values():
            c.a *= factor
            c.b *= factor

    def rebase_versions(self, current_versions: dict[str, str]) -> None:
        """Discount cells whose evidence is for a version other than the currently advertised one,
        and relabel them to the current version. Same discount as a version change in update(),
        but applied eagerly, so stale evidence also stops entering the pooled cross-difficulty prior."""
        for (cid, _, _), c in self.cells.items():
            cur = current_versions.get(cid)
            if cur is not None and c.version and c.version != cur:
                c.a *= self.version_discount
                c.b *= self.version_discount
                c.version = cur


def brier(preds: list[float], outcomes: list[bool]) -> Optional[float]:
    if not preds:
        return None
    return sum((p - float(o)) ** 2 for p, o in zip(preds, outcomes)) / len(preds)


def ece(preds: list[float], outcomes: list[bool], bins: int = 10) -> Optional[float]:
    if not preds:
        return None
    buckets: dict[int, list[tuple[float, bool]]] = defaultdict(list)
    for p, o in zip(preds, outcomes):
        buckets[min(int(p * bins), bins - 1)].append((p, o))
    n = len(preds)
    return sum(len(v) / n * abs(sum(p for p, _ in v) / len(v) - sum(o for _, o in v) / len(v))
               for v in buckets.values())
