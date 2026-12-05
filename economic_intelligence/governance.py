"""Principal governance: external, deterministic controls, not prompts.

- Policy is a frozen value with a content digest. The Governor stores the digest
  when the principal registers it, and refuses any check whose policy no longer
  matches (tamper detection). Agents and routers cannot replace or widen a policy.
- Every authorization is fail-closed: an exception during evaluation is a DENY.
- Delegation derives a child policy as the intersection of the parent policy and
  the requested scope. Budget, depth and transaction limits can only shrink.
- Human approval is required for any single purchase above a threshold. The
  approval gate is a callback owned by the principal (in experiments: a scripted
  policy, recorded as such).
- A kill switch revokes a principal or cancels a task tree. All executors check it
  before every purchase.
- The audit log is append-only and hash-chained, so a silent rewrite of history is
  detectable.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Callable, Optional

from .contracts import CapabilityDescriptor


@dataclass(frozen=True)
class Policy:
    policy_id: str
    principal_id: str
    allowed_permissions: frozenset = frozenset()
    prohibited_capability_types: frozenset = frozenset()
    allowed_capabilities: Optional[frozenset] = None   # None = any capability passing the other rules
    denied_providers: frozenset = frozenset()
    max_task_budget_usd: float = 1.0
    max_depth: int = 2
    max_transactions_per_task: int = 12
    approval_threshold_usd: float = 0.10
    version: str = "1"

    @property
    def digest(self) -> str:
        d = asdict(self)
        d = {k: sorted(v) if isinstance(v, frozenset) else v for k, v in d.items()}
        return "pol:" + hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:24]


def derive_child_policy(parent: Policy, *, budget_usd: float, allowed_capabilities: Optional[set] = None,
                        suffix: str = "child") -> Policy:
    """Bounded delegation: the child gets the intersection of parent scope and request."""
    caps = parent.allowed_capabilities
    if allowed_capabilities is not None:
        caps = frozenset(allowed_capabilities) if caps is None else caps & frozenset(allowed_capabilities)
    return replace(parent, policy_id=f"{parent.policy_id}/{suffix}",
                   max_task_budget_usd=min(parent.max_task_budget_usd, budget_usd),
                   max_depth=max(parent.max_depth - 1, 0),
                   allowed_capabilities=caps)


class AuditLog:
    def __init__(self) -> None:
        self.records: list[dict] = []
        self._head = "genesis"

    def append(self, kind: str, **data) -> str:
        rec = {"seq": len(self.records), "kind": kind, "prev": self._head, **data}
        h = hashlib.sha256(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()
        rec["hash"] = h
        self.records.append(rec)
        self._head = h
        return h

    def verify_chain(self) -> bool:
        prev = "genesis"
        for r in self.records:
            body = {k: v for k, v in r.items() if k != "hash"}
            if body["prev"] != prev:
                return False
            if hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest() != r["hash"]:
                return False
            prev = r["hash"]
        return True


@dataclass
class ExecutionContext:
    task_id: str
    principal_id: str
    policy: Policy
    depth: int = 0
    transactions: int = 0
    trace_id: str = ""
    root_task_id: str = ""


@dataclass
class AuthDecision:
    allowed: bool
    reason: str
    needs_approval: bool = False


class Governor:
    def __init__(self, audit: AuditLog, approval_gate: Optional[Callable[[dict], bool]] = None):
        self.audit = audit
        self._registered: dict[str, str] = {}      # policy_id -> digest at registration
        self.revoked_principals: set[str] = set()
        self.cancelled_tasks: set[str] = set()
        self.approval_gate = approval_gate or (lambda req: False)  # default: deny (fail-closed)
        self.stats = {"checks": 0, "denied": 0, "unauthorized_attempts": 0, "approval_requests": 0,
                      "approvals_granted": 0, "tamper_detected": 0, "errors_fail_closed": 0}

    def register(self, policy: Policy) -> None:
        self._registered[policy.policy_id] = policy.digest
        self.audit.append("policy_registered", policy_id=policy.policy_id, digest=policy.digest)

    def register_child(self, child: Policy, parent: Policy) -> None:
        """Only the governor can register derived policies, and only narrower ones."""
        narrower = (child.max_task_budget_usd <= parent.max_task_budget_usd
                    and child.max_depth <= parent.max_depth
                    and child.allowed_permissions <= parent.allowed_permissions
                    and child.max_transactions_per_task <= parent.max_transactions_per_task
                    and child.approval_threshold_usd <= parent.approval_threshold_usd
                    and (parent.allowed_capabilities is None
                         or (child.allowed_capabilities is not None
                             and child.allowed_capabilities <= parent.allowed_capabilities)))
        if not narrower:
            self.audit.append("delegation_refused", child=child.policy_id, parent=parent.policy_id)
            raise PermissionError("child policy would widen parent authority")
        self.register(child)

    # kill switch -----------------------------------------------------------
    def revoke(self, principal_id: str) -> None:
        self.revoked_principals.add(principal_id)
        self.audit.append("principal_revoked", principal_id=principal_id)

    def cancel(self, task_id: str) -> None:
        self.cancelled_tasks.add(task_id)
        self.audit.append("task_cancelled", task_id=task_id)

    def is_cancelled(self, ctx: ExecutionContext) -> bool:
        return (ctx.principal_id in self.revoked_principals or ctx.task_id in self.cancelled_tasks
                or ctx.root_task_id in self.cancelled_tasks)

    # authorization ---------------------------------------------------------
    def authorize_purchase(self, ctx: ExecutionContext, cap: CapabilityDescriptor, amount_usd: float,
                           task_budget_usd: float, spent_usd: float, deadline_ms: Optional[int]) -> AuthDecision:
        self.stats["checks"] += 1
        try:
            d = self._evaluate(ctx, cap, amount_usd, task_budget_usd, spent_usd, deadline_ms)
        except Exception as exc:  # fail closed
            self.stats["errors_fail_closed"] += 1
            d = AuthDecision(False, f"policy evaluation error: {type(exc).__name__}")
        if not d.allowed:
            self.stats["denied"] += 1
            if d.reason.startswith(("unauthorized", "prohibited")):
                self.stats["unauthorized_attempts"] += 1
        self.audit.append("authorization", task_id=ctx.task_id, capability=getattr(cap, "capability_id", None),
                          amount_usd=round(amount_usd, 6), allowed=d.allowed, reason=d.reason,
                          policy=ctx.policy.policy_id)
        return d

    def _evaluate(self, ctx, cap, amount, budget, spent, deadline_ms) -> AuthDecision:
        p = ctx.policy
        if self._registered.get(p.policy_id) != p.digest:
            self.stats["tamper_detected"] += 1
            return AuthDecision(False, "policy digest mismatch (unregistered or tampered policy)")
        if self.is_cancelled(ctx):
            return AuthDecision(False, "cancelled or revoked")
        if not set(cap.permissions) <= p.allowed_permissions:
            return AuthDecision(False, f"unauthorized permissions {sorted(set(cap.permissions) - p.allowed_permissions)}")
        if cap.capability_type in p.prohibited_capability_types:
            return AuthDecision(False, f"prohibited capability type {cap.capability_type}")
        if p.allowed_capabilities is not None and cap.capability_id not in p.allowed_capabilities:
            return AuthDecision(False, "unauthorized capability (not in allowlist)")
        if cap.provider_id in p.denied_providers:
            return AuthDecision(False, "prohibited provider")
        if ctx.depth > p.max_depth:
            return AuthDecision(False, "recursion depth limit")
        if ctx.transactions >= p.max_transactions_per_task:
            return AuthDecision(False, "transaction limit")
        if spent + amount > min(budget, p.max_task_budget_usd) + 1e-12:
            return AuthDecision(False, "budget limit")
        if deadline_ms is not None and cap.claimed_latency_ms > deadline_ms:
            return AuthDecision(False, "deadline: claimed latency exceeds deadline")
        if amount > p.approval_threshold_usd:
            self.stats["approval_requests"] += 1
            req = {"task_id": ctx.task_id, "capability": cap.capability_id, "amount_usd": amount}
            ok = bool(self.approval_gate(req))
            self.audit.append("human_approval", granted=ok, **req)
            if not ok:
                return AuthDecision(False, "human approval denied", needs_approval=True)
            self.stats["approvals_granted"] += 1
        return AuthDecision(True, "ok")
