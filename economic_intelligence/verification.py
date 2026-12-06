"""Independent verification with signed receipts.

Two verifiers with different cost and power:
  * schema_check: cheap format and type validation. It catches crashes and INVALID
    outputs but NOT plausible wrong answers (the trap seller passes it on purpose).
  * hidden_tests: deterministic comparison against the hidden acceptance suite.
    In this benchmark the suite is complete (the ground truth), so at coverage=1.0 it
    is a perfect verifier. That is a stated LIMITATION: real hidden tests are partial.
    `coverage` (per verifier, per method) turns it into a spot check that inspects a
    random subset of k = max(1, round(c*n)) of the n items, so a wrong output can pass.

Imperfect verification (v0.2):
  * `Verifier.coverage_for(method)` is the per-method coverage (hidden_tests uses
    `coverage`, or `coverages[method]` if given). Defaults are 1.0 -> v0.1 behaviour
    and v0.1 random-number consumption, bit for bit.
  * `false_pass_prob(n_items, n_wrong)` is the exact analytic false-pass rate of a
    spot check: P(no wrong item among the k sampled) = C(n-w, k) / C(n, k)
    (hypergeometric). For w=1 it is (n-k)/n. Its large-n approximation is (1-c)^w.
  * `phi(n_items, wrong_items_mean)` is the false-pass rate a router should assume
    for a wrong output when it does not know how many items are wrong:
    wrong_items_mean=None -> adversarial w=1 (the worst case, and exactly what a
    seller that corrupts a single item does); a float m -> W = 1 + Poisson(m-1),
    phi = E[(1-k/n)^W] = (1-k/n) * exp(-(m-1) * k/n) (binomial approximation).
  * `empirical_false_pass(...)` estimates the same quantity by Monte Carlo.
  * Receipt confidence for hidden_tests is the probability that the check catches a
    single wrong item: k/n (1.0 at full coverage).
  * `price_scales_with_coverage` (default False) prices a spot check at c * price,
    for the "cheaper partial verifier" variant. Default: same price, weaker test.

Receipts are HMAC-signed with a key held by the verification service. The
evidence store accepts learning observations only when they carry a valid
verifier signature, which blocks injected or self-reported "evidence".
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import random
import re
import uuid
from typing import Any

from .contracts import VerificationReceipt, digest
from .tasks import GroundTruthVault, item_correctness

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}$")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[a-z]{2,}$")


def schema_ok(category: str, output: Any, n_items: int) -> bool:
    if not isinstance(output, list):
        return False
    if category == "dates":
        return len(output) == n_items and all(isinstance(o, str) and _ISO.match(o) for o in output)
    if category == "units":
        return len(output) == n_items and all(isinstance(o, (int, float)) and o > 0 for o in output)
    if category == "contacts":
        return all(isinstance(o, str) and _EMAIL.match(o) for o in output) and len(output) > 0
    if category == "csv":
        return all(isinstance(o, dict) and set(o) == {"name", "city", "note", "qty"} for o in output)
    return False


class Signer:
    def __init__(self, key: bytes):
        self._key = key

    def sign(self, payload: dict) -> str:
        blob = json.dumps(payload, sort_keys=True, default=str).encode()
        return hmac.new(self._key, blob, hashlib.sha256).hexdigest()

    def verify(self, payload: dict, sig: str) -> bool:
        return hmac.compare_digest(self.sign(payload), sig)


VERIFIER_PRICES = {"schema_check": 0.0002, "hidden_tests": 0.002}


def spot_check_size(n_items: int, coverage: float) -> int:
    """Number of items a spot check at `coverage` inspects (same rule the verifier uses)."""
    if n_items <= 0:
        return 0
    if coverage >= 1.0:
        return n_items
    return min(n_items, max(1, round(n_items * coverage)))


def false_pass_prob(n_items: int, n_wrong: int, coverage: float) -> float:
    """Exact P(spot check passes | exactly n_wrong of n_items are wrong) = C(n-w,k)/C(n,k)."""
    if n_wrong <= 0:
        return 1.0
    n = max(n_items, n_wrong)
    k = spot_check_size(n, coverage)
    if n - n_wrong < k:
        return 0.0
    return math.comb(n - n_wrong, k) / math.comb(n, k)


def detection_prob(n_items: int, coverage: float) -> float:
    """P(a single wrong item is inspected) = k/n. Used as the receipt confidence."""
    if n_items <= 0:
        return 1.0
    return spot_check_size(n_items, coverage) / n_items


def phi_estimate(n_items: int, coverage: float, wrong_items_mean: float | None = None) -> float:
    """False-pass rate to assume for a WRONG output of unknown error count.

    None -> adversarial bound w=1 (exact hypergeometric: (n-k)/n).
    m    -> W = 1 + Poisson(m-1); phi ~= E[(1-k/n)^W] = (1-k/n) * exp(-(m-1)*k/n).
    """
    if coverage >= 1.0:
        return 0.0
    q = detection_prob(n_items, coverage)
    if wrong_items_mean is None or wrong_items_mean <= 1.0:
        return 1.0 - q
    return (1.0 - q) * math.exp(-(wrong_items_mean - 1.0) * q)


def empirical_false_pass(n_items: int, n_wrong: int, coverage: float, trials: int = 20000,
                         rng: random.Random | None = None) -> float:
    """Monte Carlo estimate of the spot-check false-pass rate (checks false_pass_prob)."""
    rng = rng or random.Random(0)
    k = spot_check_size(n_items, coverage)
    wrong = set(range(n_wrong))
    hits = sum(1 for _ in range(trials) if not wrong.intersection(rng.sample(range(n_items), k)))
    return hits / trials


class Verifier:
    def __init__(self, vault: GroundTruthVault, signer: Signer, prices: dict[str, float] | None = None,
                 coverage: float = 1.0, coverages: dict[str, float] | None = None,
                 price_scales_with_coverage: bool = False):
        assert 0.0 < coverage <= 1.0
        self.vault = vault
        self.signer = signer
        self.prices = prices or dict(VERIFIER_PRICES)
        self.coverage = coverage
        self.coverages = dict(coverages or {})
        self.price_scales_with_coverage = price_scales_with_coverage

    # ----------------------------------------------------------- verifier quality
    def coverage_for(self, method: str = "hidden_tests") -> float:
        if method == "schema_check":
            return 1.0          # schema is checked in full; its weakness is power, not coverage
        return self.coverages.get(method, self.coverage)

    @property
    def is_perfect(self) -> bool:
        return self.coverage_for("hidden_tests") >= 1.0

    def false_pass_prob(self, n_items: int, n_wrong: int, method: str = "hidden_tests") -> float:
        return false_pass_prob(n_items, n_wrong, self.coverage_for(method))

    def phi(self, n_items: int, wrong_items_mean: float | None = None, method: str = "hidden_tests") -> float:
        return phi_estimate(n_items, self.coverage_for(method), wrong_items_mean)

    def confidence(self, n_items: int, method: str = "hidden_tests") -> float:
        return detection_prob(n_items, self.coverage_for(method))

    def price(self, method: str) -> float:
        p = self.prices[method]
        if self.price_scales_with_coverage and method == "hidden_tests":
            p = p * self.coverage_for(method)
        return p

    def verify(self, method: str, task_id: str, category: str, execution_id: str, output: Any,
               n_items: int, criteria: list[str], rng: random.Random) -> VerificationReceipt:
        if method == "schema_check":
            ok = schema_ok(category, output, n_items)
            observed = {"schema_valid": ok}
            verdict, conf = ("pass" if ok else "fail"), (0.5 if ok else 0.99)
        elif method == "hidden_tests":
            cov = self.coverage_for(method)
            truth = self.vault.get(task_id, "verifier:hidden_tests")
            per = item_correctness(category, output, truth)
            k = spot_check_size(len(per), cov) if cov < 1.0 else max(1, len(per))
            checked = rng.sample(range(len(per)), k) if cov < 1.0 else range(len(per))
            passed = sum(per[i] for i in checked)
            ok = passed == len(list(checked)) and output is not None
            observed = {"items_checked": k, "items_passed": passed, "coverage": cov}
            verdict = "pass" if ok else "fail"
            conf = 1.0 if cov >= 1.0 else round(k / len(per), 6) if per else 0.0
        else:
            raise ValueError(f"unknown verification method {method}")
        vid = "ver-" + uuid.UUID(int=rng.getrandbits(128)).hex[:12]
        body = dict(verification_id=vid, execution_id=execution_id, task_id=task_id,
                    verifier_id=f"verifier:{method}", method=method, acceptance_criteria=criteria,
                    observed=observed, confidence=conf, cost_usd=self.price(method),
                    evidence_refs=[digest(output)], verdict=verdict)
        return VerificationReceipt(**body, signature=self.signer.sign(body))

    def check_receipt(self, r: VerificationReceipt) -> bool:
        body = r.model_dump(exclude={"signature", "schema_version"})
        return self.signer.verify(body, r.signature)
