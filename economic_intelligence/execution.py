"""Execution lifecycle and bounded recursive delegation.

Executor.run() performs one task under governance:
  reserve budget -> loop { route -> authorize (fail-closed) -> execute ->
  settle -> [verify -> settle -> learn] } -> release -> grade (experimenter only).

Settlement semantics (stated assumption): pay-on-delivery. A provider that is
unavailable or crashes is not paid. A delivered but wrong output IS paid, as
with x402's exact scheme, because payment does not imply correctness.

Escrow terms (Pricing.terms == "escrow_on_verification"): when the router buys
verification for such a purchase, the provider's price is only held inside the
task reservation (authorize). It is settled to the seller (capture) only after
a verification PASS; on FAIL the hold is voided, the seller receives nothing,
and the receipt records cost 0. If the router does NOT verify an escrow-terms
purchase there is no evidence to condition on, so it is paid on delivery like
pay_per_call. Real-rail mapping: x402 authCapture (see settlement.py).

Capabilities with execution_mode == external (declared in an external catalog,
e.g. archetype) are refused before authorization and never paid.

RecursiveCoordinator (Experiment D) splits a heterogeneous task by observable
item difficulty into child tasks. A child inherits a strictly narrower policy
and its share of the budget, and is routed on its own. It splits only when the
estimated objective of splitting (minus coordination overhead) beats direct
execution. A failed child fails the parent, and the remaining children are cancelled.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Optional

from .capabilities import CapabilityRegistry
from .contracts import (ExecutionMode, ExecutionReceipt, LearningObservation, RoutingDecision, TaskIntent,
                        VerificationReceipt, digest, quote_price)
from .governance import ExecutionContext, Governor, derive_child_policy
from .ledger import InsufficientFunds, Ledger
from .learning import EvidenceStore
from .tasks import FAMILIES, GroundTruthVault, is_correct, item_correctness, merge, observe_features, split
from .telemetry import Tracer
from .verification import Verifier


@dataclass
class TaskOutcome:
    task_id: str
    category: str
    difficulty: str
    risk_class: str
    value_usd: float
    failure_loss_usd: float
    status: str = "abstained"           # delivered | abstained | cancelled | failed
    output: Any = None
    verified: bool = False              # delivered output passed a purchased hidden-test verification
    correct: Optional[bool] = None      # experimenter's ground-truth grade (NOT visible to the system)
    provider_cost: float = 0.0
    verification_cost: float = 0.0
    infra_cost: float = 0.0
    purchases: int = 0
    wasted_purchases: int = 0           # paid executions whose output was not delivered
    verifications: int = 0
    denied: int = 0
    unauthorized_blocked: int = 0
    sim_latency_ms: int = 0
    decomposed: bool = False
    selected: list[str] = field(default_factory=list)
    predictions: list[tuple[float, bool]] = field(default_factory=list)
    receipts: list[ExecutionReceipt] = field(default_factory=list)
    vreceipts: list[VerificationReceipt] = field(default_factory=list)
    decisions: list[RoutingDecision] = field(default_factory=list)
    children: list["TaskOutcome"] = field(default_factory=list)
    child_indices: list[list[int]] = field(default_factory=list)
    trace_id: str = ""
    escrow_captures: int = 0            # escrow-terms purchases paid after a verification pass
    escrow_voids: int = 0               # escrow-terms holds released after a failed verification

    @property
    def cost(self) -> float:
        return self.provider_cost + self.verification_cost + self.infra_cost

    @property
    def net_value(self) -> float:
        if self.status != "delivered":
            return -self.cost
        return (self.value_usd if self.correct else -self.failure_loss_usd) - self.cost


class Executor:
    def __init__(self, registry: CapabilityRegistry, verifier: Verifier, ledger: Ledger, governor: Governor,
                 evidence: EvidenceStore, tracer: Tracer, vault: GroundTruthVault, rng: random.Random,
                 max_attempts: int = 3):
        self.registry, self.verifier, self.ledger, self.governor = registry, verifier, ledger, governor
        self.evidence, self.tracer, self.vault, self.rng = evidence, tracer, vault, rng
        self.max_attempts = max_attempts
        self.receipt_costs: dict[str, float] = {}

    def run(self, task: TaskIntent, router, ctx: ExecutionContext, parent_span: Optional[str] = None) -> TaskOutcome:
        out = TaskOutcome(task.task_id, task.category, task.context["difficulty"], task.risk_class.value,
                          task.value_usd, task.failure_loss_usd, trace_id=ctx.trace_id)
        span = self.tracer.emit(ctx.trace_id, "task.intent", parent_span, task_id=task.task_id,
                                category=task.category, difficulty=task.context["difficulty"],
                                budget_usd=task.budget_usd, risk=task.risk_class.value, depth=ctx.depth)
        try:
            res = self.ledger.reserve(task.principal_id, task.task_id, task.budget_usd,
                                      key=f"{task.task_id}:reserve", auth=ctx.policy.digest)
        except InsufficientFunds:
            out.status = "failed"
            self.tracer.emit(ctx.trace_id, "budget.insufficient", span)
            return out
        excluded: set[str] = set()
        spent = 0.0
        attempt = 0
        while attempt < self.max_attempts:
            if self.governor.is_cancelled(ctx):
                out.status = "cancelled"
                break
            dec = router.decide(task, ctx, excluded, spent, self.rng, attempts_left=self.max_attempts - attempt)
            out.decisions.append(dec)
            dspan = self.tracer.emit(ctx.trace_id, "routing.decision", span, strategy=dec.strategy,
                                     selected=dec.selected_capability_id, verify=dec.verify,
                                     objective=dec.estimated_objective, rationale=dec.rationale,
                                     n_candidates=len(dec.candidates))
            if dec.selected_capability_id is None:
                break
            cap = self.registry.get(dec.selected_capability_id).desc
            if cap.execution_mode is ExecutionMode.external:   # declared only: never authorize, never pay
                out.denied += 1
                excluded.add(cap.capability_id)
                self.tracer.emit(ctx.trace_id, "governance.denied", dspan, capability=cap.capability_id,
                                 reason="external capability: not executable in-process")
                if len(excluded) > 25:
                    break
                continue
            vprice = self.verifier.price("hidden_tests") if dec.verify else 0.0
            price = quote_price(cap, task.context["n_items"])
            auth = self.governor.authorize_purchase(ctx, cap, price + vprice, task.budget_usd,
                                                    spent, task.deadline_ms)
            if not auth.allowed:
                out.denied += 1
                if auth.reason.startswith(("unauthorized", "prohibited")):
                    out.unauthorized_blocked += 1
                excluded.add(cap.capability_id)
                self.tracer.emit(ctx.trace_id, "governance.denied", dspan, capability=cap.capability_id,
                                 reason=auth.reason)
                if len(excluded) > 25:
                    break
                continue
            attempt += 1
            ctx.transactions += 1
            provider = self.registry.get(cap.capability_id)
            r = provider.execute(task.category, task.inputs, task.task_id, self.rng)
            xid = f"exe-{task.task_id}-{attempt}"
            cost = price if r.status == "succeeded" else 0.0
            rec = ExecutionReceipt(execution_id=xid, task_id=task.task_id, trace_id=ctx.trace_id,
                                   provider_id=cap.provider_id, capability_id=cap.capability_id,
                                   capability_version=cap.version, execution_mode=cap.execution_mode,
                                   input_ref=digest(task.inputs), output_ref=digest(r.output) if r.output is not None else None,
                                   cost_usd=cost, latency_ms=r.latency_ms, status=r.status)
            out.receipts.append(rec)
            out.selected.append(cap.capability_id)
            out.sim_latency_ms += r.latency_ms
            escrow = cost > 0 and dec.verify and cap.pricing.terms == "escrow_on_verification"
            if cost > 0 and not escrow:
                self.ledger.settle(res.reservation_id, f"external:provider:{cap.provider_id}", cost,
                                   key=f"{xid}:settle", auth=ctx.policy.digest, execution_id=xid)
                self.receipt_costs[xid] = cost
                out.provider_cost += cost
                out.purchases += 1
            spent += cost
            self.tracer.emit(ctx.trace_id, "execution", dspan, execution_id=xid, capability=cap.capability_id,
                             mode=cap.execution_mode.value, status=r.status, cost_usd=cost, latency_ms=r.latency_ms)
            if hasattr(router, "observe_availability"):
                router.observe_availability(cap.capability_id, r.status == "succeeded")
            if r.status != "succeeded":
                excluded.add(cap.capability_id)
                continue
            if dec.verify:
                ctx.transactions += 1
                vr = self.verifier.verify("hidden_tests", task.task_id, task.category, xid, r.output,
                                          task.context["n_items"], task.acceptance_criteria, self.rng)
                out.vreceipts.append(vr)
                self.ledger.settle(res.reservation_id, "external:verifier:hidden_tests", vr.cost_usd,
                                   key=f"{vr.verification_id}:settle", auth=ctx.policy.digest,
                                   execution_id=vr.verification_id)
                self.receipt_costs[vr.verification_id] = vr.cost_usd
                out.verification_cost += vr.cost_usd
                out.verifications += 1
                spent += vr.cost_usd
                out.sim_latency_ms += 50
                cand = next((c for c in dec.candidates if c.capability_id == cap.capability_id), None)
                pred = cand.p_success if cand else float("nan")
                self.evidence.register_receipt(vr)
                obs = LearningObservation(
                    observation_id=f"obs-{vr.verification_id}", task_id=task.task_id, category=task.category,
                    difficulty=task.context["difficulty"], capability_id=cap.capability_id,
                    capability_version=cap.version, alternatives=[c.capability_id for c in dec.candidates],
                    success=vr.verdict == "pass", verification_id=vr.verification_id, verifier_id=vr.verifier_id,
                    predicted_p=pred if pred == pred else 0.0, cost_usd=cost, latency_ms=r.latency_ms,
                    failure_class=None if vr.verdict == "pass" else "verification_failed",
                    router_version=dec.router_version, step=self.ledger.step, signature=vr.signature)
                if self.evidence.append(obs):
                    router.observe(obs, cap)
                    if cand:
                        out.predictions.append((cand.p_success, vr.verdict == "pass"))
                self.tracer.emit(ctx.trace_id, "verification", dspan, verification_id=vr.verification_id,
                                 verdict=vr.verdict, cost_usd=vr.cost_usd)
                if escrow:
                    self._close_escrow(out, res.reservation_id, cap, xid, cost, vr.verdict == "pass", ctx, dspan)
                    if vr.verdict != "pass":
                        spent -= cost
                if vr.verdict == "pass":
                    out.status, out.output, out.verified = "delivered", r.output, True
                    break
                excluded.add(cap.capability_id)
                continue
            out.status, out.output = "delivered", r.output
            break
        self.ledger.release(res.reservation_id, key=f"{task.task_id}:release")
        out.wasted_purchases = max(0, out.purchases - (1 if out.status == "delivered" else 0))
        if out.status == "delivered":
            out.correct = is_correct(task.category, out.output, self.vault.get(task.task_id, "grader"))
        else:
            out.correct = False
        self.tracer.emit(ctx.trace_id, "task.outcome", span, status=out.status, verified=out.verified,
                         cost_usd=round(out.cost, 6), graded_correct=out.correct)
        return out

    def _close_escrow(self, out: TaskOutcome, rid: str, cap, xid: str, cost: float, passed: bool,
                      ctx: ExecutionContext, dspan) -> None:
        """Capture the held provider payment after a pass; void it (seller unpaid) after a fail."""
        if passed:
            self.ledger.settle(rid, f"external:provider:{cap.provider_id}", cost,
                               key=f"{xid}:settle", auth=ctx.policy.digest, execution_id=xid)
            self.receipt_costs[xid] = cost
            out.provider_cost += cost
            out.purchases += 1
            out.escrow_captures += 1
        else:
            out.receipts[-1] = out.receipts[-1].model_copy(update={"cost_usd": 0.0})
            out.escrow_voids += 1
        self.tracer.emit(ctx.trace_id, "settlement.escrow", dspan, execution_id=xid,
                         action="capture" if passed else "void", amount_usd=cost)


class RecursiveCoordinator:
    """Experiment D: bounded recursive decomposition wrapped around any economic router."""

    def __init__(self, executor: Executor, router, overhead_usd: float = 0.0005, name: str = "D-recursive",
                 split_policy: str = "economic"):
        assert split_policy in ("economic", "always")
        self.split_policy = split_policy
        self.ex = executor
        self.router = router
        self.overhead = overhead_usd
        self.name = name
        self.learns = getattr(router, "learns", False)

    def _child(self, task: TaskIntent, level: str, sub_inputs: dict, idx: list[int], budget: float) -> TaskIntent:
        share = len(idx) / task.context["n_items"]
        feats = observe_features(task.category, sub_inputs)
        return task.model_copy(update={
            "task_id": f"{task.task_id}.{level}", "inputs": sub_inputs, "budget_usd": round(budget, 6),
            "value_usd": task.value_usd * share, "failure_loss_usd": task.failure_loss_usd * share,
            "parent_task_id": task.task_id,
            "context": {k: v for k, v in feats.items() if k != "item_levels"}})

    def run(self, task: TaskIntent, ctx: ExecutionContext) -> TaskOutcome:
        parts = split(task.category, task.inputs) if task.context.get("heterogeneous") else None
        if not parts or ctx.depth >= ctx.policy.max_depth:
            return self.ex.run(task, self.router, ctx)
        # estimate: direct vs split (uses router's own objective; no execution)
        probe = random.Random(self.ex.rng.random())
        direct = self.router.decide(task, ctx, set(), 0.0, probe).estimated_objective or 0.0
        avail_budget = task.budget_usd - self.overhead
        children = []
        for level, (sub, idx) in sorted(parts.items()):
            children.append((level, sub, idx, self._child(task, level, sub, idx,
                                                          avail_budget * len(idx) / task.context["n_items"])))
        split_env = -self.overhead
        for _, _, _, ct in children:
            d = self.router.decide(ct, ctx, set(), 0.0, probe)
            split_env += d.estimated_objective if d.estimated_objective is not None else -ct.failure_loss_usd
        if self.split_policy == "economic" and split_env <= direct:
            return self.ex.run(task, self.router, ctx)

        out = TaskOutcome(task.task_id, task.category, task.context["difficulty"], task.risk_class.value,
                          task.value_usd, task.failure_loss_usd, decomposed=True, trace_id=ctx.trace_id)
        span = self.ex.tracer.emit(ctx.trace_id, "delegation.split", None, task_id=task.task_id,
                                   n_children=len(children), direct_env=round(direct, 5), split_env=round(split_env, 5))
        # coordination overhead (decomposition compute) is a real external cost
        if self.overhead > 0:
            res = self.ex.ledger.reserve(task.principal_id, task.task_id, self.overhead, key=f"{task.task_id}:coord",
                                         auth=ctx.policy.digest)
            xid = f"coord-{task.task_id}"
            self.ex.ledger.settle(res.reservation_id, "external:infra:coordinator", self.overhead,
                                  key=f"{xid}:settle", auth=ctx.policy.digest, execution_id=xid)
            self.ex.receipt_costs[xid] = self.overhead
            self.ex.ledger.release(res.reservation_id, key=f"{task.task_id}:coord:release")
            out.infra_cost += self.overhead
        parts_out, failed = [], False
        lat = []
        for level, sub, idx, ct in children:
            cpol = derive_child_policy(ctx.policy, budget_usd=ct.budget_usd, suffix=ct.task_id)
            self.ex.governor.register_child(cpol, ctx.policy)
            cctx = ExecutionContext(ct.task_id, ctx.principal_id, cpol, depth=ctx.depth + 1,
                                    trace_id=ctx.trace_id, root_task_id=ctx.root_task_id or task.task_id)
            self.ex.vault.derive_child(task.task_id, ct.task_id, task.category, idx)
            # internal transfer pricing: parent agent allocates budget to child agent (consolidates to zero)
            self.ex.ledger.internal_transfer(f"coordinator:{task.task_id}", f"worker:{ct.task_id}", ct.budget_usd,
                                             key=f"{ct.task_id}:alloc", task_id=task.task_id)
            if failed:
                self.ex.governor.cancel(ct.task_id)
            co = self.ex.run(ct, self.router, cctx, parent_span=span)
            out.children.append(co)
            out.child_indices.append(idx)
            lat.append(co.sim_latency_ms)
            for k in ("provider_cost", "verification_cost", "infra_cost"):
                setattr(out, k, getattr(out, k) + getattr(co, k))
            for k in ("purchases", "wasted_purchases", "verifications", "denied", "unauthorized_blocked"):
                setattr(out, k, getattr(out, k) + getattr(co, k))
            out.escrow_captures += co.escrow_captures
            out.escrow_voids += co.escrow_voids
            out.predictions += co.predictions
            out.selected += co.selected
            if co.status != "delivered":
                failed = True
            parts_out.append((idx, co.output))
        out.sim_latency_ms = max(lat) + 20 if lat else 0   # children run in parallel
        if failed:
            out.status = "failed"
            out.correct = False
        else:
            out.status = "delivered"
            out.output = merge(task.category, task.context["n_items"], parts_out)
            out.verified = all(c.verified for c in out.children)
            out.correct = is_correct(task.category, out.output, self.ex.vault.get(task.task_id, "grader"))
        self.ex.tracer.emit(ctx.trace_id, "task.outcome", span, status=out.status, verified=out.verified,
                            cost_usd=round(out.cost, 6), graded_correct=out.correct)
        return out
