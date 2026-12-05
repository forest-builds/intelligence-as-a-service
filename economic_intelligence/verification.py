"""Independent verification with signed receipts.

Two verifiers with different cost and power:
  * schema_check: cheap format and type validation. It catches crashes and INVALID
    outputs but NOT plausible wrong answers (the trap seller passes it on purpose).
  * hidden_tests: deterministic comparison against the hidden acceptance suite.
    In this benchmark the suite is complete (the ground truth), so it is a perfect
    verifier. That is a stated LIMITATION: real hidden tests are partial. The
    `coverage` knob turns it into a spot check that inspects a random fraction of items.

Receipts are HMAC-signed with a key held by the verification service. The
evidence store accepts learning observations only when they carry a valid
verifier signature, which blocks injected or self-reported "evidence".
"""
from __future__ import annotations

import hashlib
import hmac
import json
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


class Verifier:
    def __init__(self, vault: GroundTruthVault, signer: Signer, prices: dict[str, float] | None = None,
                 coverage: float = 1.0):
        self.vault = vault
        self.signer = signer
        self.prices = prices or dict(VERIFIER_PRICES)
        self.coverage = coverage

    def price(self, method: str) -> float:
        return self.prices[method]

    def verify(self, method: str, task_id: str, category: str, execution_id: str, output: Any,
               n_items: int, criteria: list[str], rng: random.Random) -> VerificationReceipt:
        if method == "schema_check":
            ok = schema_ok(category, output, n_items)
            observed = {"schema_valid": ok}
            verdict, conf = ("pass" if ok else "fail"), (0.5 if ok else 0.99)
        elif method == "hidden_tests":
            truth = self.vault.get(task_id, "verifier:hidden_tests")
            per = item_correctness(category, output, truth)
            k = max(1, round(len(per) * self.coverage))
            checked = rng.sample(range(len(per)), k) if self.coverage < 1.0 else range(len(per))
            passed = sum(per[i] for i in checked)
            ok = passed == len(list(checked)) and output is not None
            observed = {"items_checked": k, "items_passed": passed, "coverage": self.coverage}
            verdict, conf = ("pass" if ok else "fail"), (1.0 if self.coverage >= 1.0 else self.coverage)
        else:
            raise ValueError(f"unknown verification method {method}")
        vid = "ver-" + uuid.UUID(int=rng.getrandbits(128)).hex[:12]
        body = dict(verification_id=vid, execution_id=execution_id, task_id=task_id,
                    verifier_id=f"verifier:{method}", method=method, acceptance_criteria=criteria,
                    observed=observed, confidence=conf, cost_usd=self.prices[method],
                    evidence_refs=[digest(output)], verdict=verdict)
        return VerificationReceipt(**body, signature=self.signer.sign(body))

    def check_receipt(self, r: VerificationReceipt) -> bool:
        body = r.model_dump(exclude={"signature", "schema_version"})
        return self.signer.verify(body, r.signature)
