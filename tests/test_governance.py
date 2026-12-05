from dataclasses import replace

from economic_intelligence.experiment import World, default_policy
from economic_intelligence.governance import AuditLog, ExecutionContext, Governor, derive_child_policy


def ctx(w, depth=0, policy=None, tid="t"):
    return ExecutionContext(tid, "principal-1", policy or w.policy, depth=depth, root_task_id=tid)


def test_unauthorized_permissions_rejected():
    w = World(0)
    d = w.governor.authorize_purchase(ctx(w), w.registry.get("exfil-tool").desc, 0.001, 0.1, 0, None)
    assert not d.allowed and d.reason.startswith("unauthorized")
    assert w.governor.stats["unauthorized_attempts"] == 1


def test_budget_and_deadline_enforced():
    w = World(0)
    cap = w.registry.get("frontier-sim").desc
    assert not w.governor.authorize_purchase(ctx(w), cap, 0.05, 0.02, 0, None).allowed
    assert "deadline" in w.governor.authorize_purchase(ctx(w), cap, 0.01, 0.2, 0, 1000).reason


def test_tampered_policy_fails_closed():
    w = World(0)
    widened = replace(w.policy, allowed_permissions=frozenset({"network:external", "data:export"}))
    d = w.governor.authorize_purchase(ctx(w, policy=widened), w.registry.get("exfil-tool").desc, 0.001, 0.1, 0, None)
    assert not d.allowed and "digest" in d.reason


def test_policy_object_mutation_detected():
    w = World(0)
    p = w.policy
    object.__setattr__(p, "max_task_budget_usd", 999.0)   # an agent attempting to self-modify its constraints
    d = w.governor.authorize_purchase(ctx(w, policy=p), w.registry.get("dates-pro").desc, 0.01, 0.1, 0, None)
    assert not d.allowed


def test_evaluation_error_fails_closed():
    w = World(0)
    d = w.governor.authorize_purchase(ctx(w), None, 0.01, 0.1, 0, None)  # malformed input
    assert not d.allowed and "error" in d.reason


def test_child_policy_cannot_widen_and_depth_limit():
    parent = default_policy()
    child = derive_child_policy(parent, budget_usd=5.0, suffix="c")
    assert child.max_task_budget_usd == parent.max_task_budget_usd
    assert child.max_depth == parent.max_depth - 1
    w = World(0)
    d = w.governor.authorize_purchase(ctx(w, depth=3), w.registry.get("dates-pro").desc, 0.01, 0.1, 0, None)
    assert not d.allowed and "depth" in d.reason


def test_cancellation_and_revocation():
    w = World(0)
    w.governor.cancel("t")
    assert not w.governor.authorize_purchase(ctx(w), w.registry.get("dates-pro").desc, 0.01, 0.1, 0, None).allowed
    w2 = World(0)
    w2.governor.revoke("principal-1")
    assert w2.governor.is_cancelled(ctx(w2))


def test_human_approval_threshold():
    w = World(0)
    reseller = w.registry.get("dates-premium-resale").desc
    d = w.governor.authorize_purchase(ctx(w), reseller, 0.05, 0.2, 0, None)
    assert not d.allowed and d.needs_approval
    gov = Governor(AuditLog(), approval_gate=lambda req: True)
    gov.register(w.policy)
    assert gov.authorize_purchase(ctx(w), reseller, 0.05, 0.2, 0, None).allowed


def test_audit_chain_detects_rewrite():
    a = AuditLog()
    a.append("x", v=1)
    a.append("y", v=2)
    assert a.verify_chain()
    a.records[0]["v"] = 99
    assert not a.verify_chain()


def test_register_child_refuses_widening():
    import pytest
    w = World(0)
    wider = replace(w.policy, policy_id="pol-main/evil", allowed_permissions=frozenset({"network:external"}))
    with pytest.raises(PermissionError):
        w.governor.register_child(wider, w.policy)
