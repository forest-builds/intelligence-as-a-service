"""Routing strategies, from controls to the learning economic router.

All routers implement:
    decide(task, ctx, excluded, spent_usd, rng) -> RoutingDecision
    observe(observation, descriptor)            (learning routers only)

Economic objective for candidate c (one-step, interpretable):
    no verification:  ENV0 = p*V - (1-p)*L - price
    verification:     ENV1 = p*V - price - c_v + (1-p)*R
where V is the task value, L the loss if a wrong output is accepted, c_v the
verification price, and R the value of retrying with the best remaining
candidate (a one-step lookahead using posterior means, floored at 0). The
router picks the (candidate, verify?) pair with the highest ENV among those
that pass the hard constraints. If nothing beats 0 it abstains. Hard
constraints are never traded off against money.

When exploring, the learning router also verifies purely for information: the
first `info_n` uses of a (capability, context) cell, plus a random `audit_rate`
of the rest. An unverified outcome yields no evidence, so verification is the
price of learning.

Imperfect verification (v0.2, opt-in with assume_perfect_verifier=False)
------------------------------------------------------------------------
A spot-checking verifier (coverage c < 1) passes a wrong output with probability
phi (the false-pass rate). ENV1 then becomes
    ENV1 = p*V - price - c_v - (1-p)*phi*L + (1-p)*(1-phi)*R
because a wrong output that slips through is delivered (loss L) and only a caught
one triggers the retry. phi comes from the verifier: phi = Verifier.phi(n, m).
Approximation: the router does not know how many items W of a wrong output are
wrong. By default (wrong_items_mean=None) it assumes the adversarial case W=1,
giving the exact hypergeometric phi = (n-k)/n with k = max(1, round(c*n)) items
inspected; with wrong_items_mean=m it uses W = 1 + Poisson(m-1) and
phi ~= E[(1-k/n)^W] = (1-k/n)*exp(-(m-1)*k/n). W=1 is conservative for honest
noisy suppliers (they usually get several items wrong) and exact for a seller that
corrupts a single item. The retry lookahead uses the same phi.

Learning weighting. Under imperfect verification a "pass" is weaker evidence than
a "fail" (fails are never false; passes are false with prob phi), so a learner fed
raw verdicts converges to the OBSERVED pass rate q = p + (1-p)*phi, not to p.
learning.py is unchanged, so the correction lives in EconomicRouter.observe
(option pass_evidence; the signed evidence store always keeps the true verdicts,
only the router's own estimator input is adjusted):
  * "reweight" (default for the aware router): moment-matching relabel. Of N
    verified outcomes, F fails imply F/(1-phi) wrong outputs, so each fail adds a
    per-cell "debt" of phi/(1-phi) and the next passes in that cell are fed to the
    estimator as fails while the debt is >= 1. In expectation the estimator then
    counts N*p successes and N*(1-p) failures, while its claim/pooled prior keeps
    meaning a prior on p. Exact for a one-item corrupter (phi is W=1); conservative
    for suppliers whose wrong outputs have several wrong items. Deterministic.
  * "thin": a pass with receipt confidence k/n is forwarded to the estimator only
    with probability k/n (seeded RNG; fails always forwarded). Heuristic down-weighting.
  * "none": ENV1 false-pass term only.
The receipt confidence and phi are recorded in each decision's constraint_evaluation
and rationale. TODO(learning.py): a proper likelihood-weighted update (a pass has
likelihood ratio 1/phi), carrying the receipt confidence on LearningObservation.
With assume_perfect_verifier=True (default) all of this is off and decisions are
exactly v0.1.
"""
from __future__ import annotations

import random
import uuid
from typing import Optional

from .capabilities import CapabilityRegistry
from .contracts import CandidateEvaluation, CapabilityDescriptor, RoutingDecision, TaskIntent, quote_price
from .governance import ExecutionContext
from .verification import Verifier

ROUTER_VERSION = "0.1.0"


def _did(rng: random.Random) -> str:
    return "dec-" + uuid.UUID(int=rng.getrandbits(128)).hex[:12]


class Router:
    name = "router"
    learns = False

    def __init__(self, registry: CapabilityRegistry, verifier: Verifier):
        self.registry = registry
        self.verifier = verifier

    def observe(self, obs, cap) -> None:
        pass

    def observe_availability(self, cap_id: str, delivered: bool) -> None:
        pass

    def _decision(self, task, rng, cands, sel, verify, obj, cons, why, method="hidden_tests"):
        return RoutingDecision(decision_id=_did(rng), task_id=task.task_id, strategy=self.name,
                               router_version=ROUTER_VERSION, candidates=cands, selected_capability_id=sel,
                               verify=verify, verifier_id=f"verifier:{method}" if verify else None,
                               estimated_objective=obj, constraint_evaluation=cons, rationale=why)


class StaticRouter(Router):
    """Control A: a predetermined capability per category. No verification, no retry."""

    def __init__(self, registry, verifier, mapping: dict[str, str] | str, name: str):
        super().__init__(registry, verifier)
        self.mapping = mapping
        self.name = name

    def decide(self, task, ctx, excluded, spent, rng, attempts_left: int = 3):
        cid = self.mapping if isinstance(self.mapping, str) else self.mapping[task.category]
        if cid in excluded:
            return self._decision(task, rng, [], None, False, None, {}, "static: no fallback")
        return self._decision(task, rng, [], cid, False, None, {}, "static assignment")


class FixedWorkflowRouter(Router):
    """Control B: a conventional cascade (FrugalGPT-style). Always verify; escalate on failure."""

    def __init__(self, registry, verifier, cascade: list[str], name="B-fixed-cascade"):
        super().__init__(registry, verifier)
        self.cascade = cascade
        self.name = name

    def decide(self, task, ctx, excluded, spent, rng, attempts_left: int = 3):
        for cid in self.cascade:
            if cid not in excluded:
                return self._decision(task, rng, [], cid, True, None, {}, f"cascade step {cid}")
        return self._decision(task, rng, [], None, False, None, {}, "cascade exhausted")


class CapabilityAwareRouter(Router):
    """Control C: route by static metadata (claimed quality, then price). Trusts claims; no verification."""
    name = "C-capability-aware"

    def decide(self, task, ctx, excluded, spent, rng, attempts_left: int = 3):
        cands = [c for c in self.registry.discover(task.category) if c.capability_id not in excluded]
        if not cands:
            return self._decision(task, rng, [], None, False, None, {}, "no candidates")
        best = max(cands, key=lambda c: (c.claimed_quality, -quote_price(c, task.context["n_items"])))
        return self._decision(task, rng, [], best.capability_id, False, best.claimed_quality, {},
                              "highest claimed quality")


class EconomicRouter(Router):
    """Experiments A/B/C: economic routing with optional verification-awareness and learning."""
    learns = True

    def __init__(self, registry, verifier, estimator, *, name: str, verification: str = "expected_loss",
                 explore: bool = False, info_n: int = 3, audit_rate: float = 0.05, lookahead: bool = True,
                 assume_perfect_verifier: bool = True, wrong_items_mean: Optional[float] = None,
                 pass_evidence: str = "reweight", learning_seed: int = 0):
        super().__init__(registry, verifier)
        self.assume_perfect_verifier = assume_perfect_verifier
        self.wrong_items_mean = wrong_items_mean
        assert pass_evidence in ("reweight", "thin", "none")
        self._debt: dict[tuple, float] = {}
        self.passes_relabelled = 0
        self.pass_evidence = pass_evidence
        self._thin_rng = random.Random(f"pass-thinning:{learning_seed}")
        self._task_n: dict[str, int] = {}
        self.passes_skipped = 0
        assert verification in ("none", "expected_loss", "always")
        self.estimator = estimator
        self.name = name
        self.verification = verification
        self.explore = explore
        self.info_n = info_n
        self.audit_rate = audit_rate
        self.lookahead = lookahead

    # --------------------------------------------------------------- constraints
    def constraint_check(self, cap: CapabilityDescriptor, task: TaskIntent, ctx: ExecutionContext,
                         spent: float, extra: float) -> list[str]:
        p = ctx.policy
        why = []
        if not set(cap.permissions) <= p.allowed_permissions:
            why.append("permissions")
        if cap.capability_type in p.prohibited_capability_types:
            why.append("prohibited_type")
        if p.allowed_capabilities is not None and cap.capability_id not in p.allowed_capabilities:
            why.append("not_allowlisted")
        if cap.provider_id in p.denied_providers:
            why.append("denied_provider")
        price = quote_price(cap, task.context["n_items"])
        if spent + price + extra > min(task.budget_usd, p.max_task_budget_usd) + 1e-12:
            why.append("budget")
        if task.deadline_ms is not None and cap.claimed_latency_ms > task.deadline_ms:
            why.append("deadline")
        if price + self.verifier.price("hidden_tests") > p.approval_threshold_usd:
            why.append("requires_human_approval")  # conservative: avoid unnecessary approval requests
        return why

    def observe(self, obs, cap) -> None:
        if self.assume_perfect_verifier or self.pass_evidence == "none" or self.verifier.is_perfect:
            self.estimator.update(obs, cap)
            return
        n = self._task_n.get(obs.task_id)
        if self.pass_evidence == "thin":
            conf = self.verifier.confidence(n) if n else self.verifier.coverage_for("hidden_tests")
            if obs.success and self._thin_rng.random() >= conf:
                self.passes_skipped += 1
                return
            self.estimator.update(obs, cap)
            return
        # "reweight": moment-matching relabel of passes as fails (see module docstring)
        key = (obs.capability_id, obs.capability_version, obs.category, obs.difficulty)
        phi = self.verifier.phi(n, self.wrong_items_mean) if n else self.verifier.phi(6, self.wrong_items_mean)
        if not obs.success:
            self._debt[key] = self._debt.get(key, 0.0) + phi / (1 - phi)
        elif self._debt.get(key, 0.0) >= 1.0 - 1e-9:
            self._debt[key] -= 1.0
            self.passes_relabelled += 1
            obs = obs.model_copy(update={"success": False, "failure_class": "relabelled_false_pass_estimate"})
        self.estimator.update(obs, cap)

    def phi(self, n_items: int) -> float:
        """False-pass rate assumed in ENV1 (0 when the router assumes a perfect verifier)."""
        if self.assume_perfect_verifier:
            return 0.0
        return self.verifier.phi(n_items, self.wrong_items_mean)

    # --------------------------------------------------------------- objective
    def _env(self, p, V, L, price, cv, R, phi: float = 0.0):
        env0 = p * V - (1 - p) * L - price
        if self.assume_perfect_verifier:
            env1 = p * V - price - cv + (1 - p) * R
        else:
            env1 = p * V - price - cv - (1 - p) * phi * L + (1 - p) * (1 - phi) * R
        return env0, env1

    def observe_availability(self, cap_id: str, delivered: bool) -> None:
        self.estimator.update_availability(cap_id, delivered)

    def decide(self, task, ctx, excluded, spent, rng, attempts_left: int = 3):
        V, L = task.value_usd, task.failure_loss_usd
        cv = self.verifier.price("hidden_tests")
        fctx = {"category": task.category, "difficulty": task.context["difficulty"]}
        pool = [c for c in self.registry.discover(task.category) if c.capability_id not in excluded]
        n_items = task.context["n_items"]
        phi = self.phi(n_items)
        if not self.assume_perfect_verifier:
            self._task_n[task.task_id] = n_items
        infos = []
        for c in pool:
            rej = self.constraint_check(c, task, ctx, spent, 0.0)
            mean, sd, n = self.estimator.estimate(c, fctx)
            p_sel = self.estimator.sample(c, fctx, rng) if self.explore else mean
            av = self.estimator.availability(c)          # P(delivery) is learned separately from quality
            mean, p_sel = mean * av, p_sel * av
            infos.append((c, rej, mean, sd, n, p_sel))
        feasible = [i for i in infos if not i[1]]


        def retry_value(exclude_id: str, budget_left: float) -> float:
            if not self.lookahead or attempts_left <= 1:
                return 0.0
            best = 0.0
            for c, _, mean, _, _, _ in feasible:
                pr = quote_price(c, n_items)
                if c.capability_id == exclude_id or pr > budget_left:
                    continue
                e0 = mean * V - (1 - mean) * L - pr
                e1 = mean * V - pr - cv - (1 - mean) * phi * L
                best = max(best, e0, e1 if pr + cv <= budget_left else -1e9)
            return best

        cands, best = [], (0.0, None, False)
        budget_cap = min(task.budget_usd, ctx.policy.max_task_budget_usd)
        for c, rej, mean, sd, n, p in infos:
            price = quote_price(c, n_items)
            can_verify = not rej and spent + price + cv <= budget_cap + 1e-12
            R = retry_value(c.capability_id, budget_cap - spent - price - cv) if can_verify else 0.0
            env0, env1 = self._env(p, V, L, price, cv, R, phi)
            if self.verification == "none" or not can_verify:
                verify, env = False, env0
            elif self.verification == "always":
                verify, env = True, env1
            else:
                verify, env = (env1 > env0), max(env0, env1)
                if self.explore and not getattr(self.estimator, "frozen", False):
                    if n < self.info_n or rng.random() < self.audit_rate:
                        verify, env = True, env1   # paying for information
            if self.verification == "always" and not can_verify:
                rej = rej + ["cannot_afford_verification"]
            cands.append(CandidateEvaluation(capability_id=c.capability_id, price_usd=price, p_success=round(p, 4),
                                             p_uncertainty=round(sd, 4), evidence_n=round(n, 2), verify=verify,
                                             expected_net_value=round(env, 6), feasible=not rej, rejections=rej))
            if not rej and env > best[0]:
                best = (env, c.capability_id, verify)
        env, sel, verify = best
        cons = {"n_candidates": len(infos), "n_feasible": sum(1 for c in cands if c.feasible),
                "budget_remaining_usd": round(budget_cap - spent, 6)}
        why = (f"max ENV={env:.4f} via {sel} (verify={verify})" if sel else
               "abstain: no feasible candidate with positive expected net value")
        if not self.assume_perfect_verifier:
            conf = self.verifier.confidence(n_items)
            cons.update(verifier_coverage=self.verifier.coverage_for("hidden_tests"),
                        verifier_confidence=round(conf, 4), false_pass_phi=round(phi, 4))
            why += f"; verifier coverage={self.verifier.coverage_for('hidden_tests'):.2f} confidence={conf:.2f} phi={phi:.2f}"
        return self._decision(task, rng, cands, sel, verify, env if sel else None, cons, why)
