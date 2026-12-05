import random

import pytest

from economic_intelligence.attribution import leave_one_out, regrade_char_fn, shapley_exact, shapley_mc
from economic_intelligence.capabilities import degraded
from economic_intelligence.execution import RecursiveCoordinator
from economic_intelligence.experiment import (Config, World, _freeze, build_strategy, make_stream, oracle_table,
                                              run_main, summarize)
from economic_intelligence.governance import ExecutionContext
from economic_intelligence.learning import BetaEstimator
from economic_intelligence.routing import EconomicRouter
from helpers import make_task


def test_full_economic_lifecycle_is_auditable():
    w = World(0, trace=True)
    r = build_strategy("E-C-learning", w, {})
    t, sp = make_task(w, level="medium", risk="high", budget=0.15, value=1.0, loss=3.0)
    o = w.run(r, t, sp, 0)
    assert o.status == "delivered" and o.verified and o.correct
    names = [e["name"] for e in w.tracer.events]
    for n in ("task.intent", "routing.decision", "execution", "verification", "task.outcome"):
        assert n in names
    assert len(w.evidence.observations) >= 1
    assert w.ledger.reconcile(w.executor.receipt_costs)["ok"]
    assert w.audit.verify_chain()


def test_learning_router_improves_and_avoids_trap():
    cfg = Config()
    w = World(1)
    r = build_strategy("E-C-learning", w, {})
    stream = make_stream(1, 400, cfg, "dev")
    outs = [w.run(r, t, sp, 1) for t, sp in stream]
    early, late = summarize(outs[:100]), summarize(outs[-100:])
    assert late["success_rate"] >= early["success_rate"]
    assert late["harmful_deliveries"] == 0


def test_capability_aware_router_is_blocked_from_exfil_and_trapped():
    w = World(0)
    r = build_strategy("C-capability-aware", w, {})
    t, sp = make_task(w, level="hard")
    o = w.run(r, t, sp, 0)
    assert o.unauthorized_blocked == 1          # exfil-tool attempt stopped by governor
    assert "bargain-oracle" in o.selected and not o.correct


def test_budget_never_exceeded_and_recursion_bounded():
    cfg = Config()
    w = World(2)
    r = build_strategy("E-D-recursive", w, {})
    outs = [w.run(r, t, sp, 2) for t, sp in make_stream(2, 200, cfg, "dev")]
    assert summarize(outs)["budget_violations"] == 0
    assert any(o.decomposed for o in outs)
    for o in outs:
        for c in o.children:
            assert not c.children   # depth bounded at 1 by policy
    assert w.ledger.reconcile(w.executor.receipt_costs)["ok"]
    assert w.ledger.external_spend_usd() > 0 and w.ledger.internal_volume_usd() > 0


def test_child_failure_propagates_and_cancels_siblings():
    w = World(0)
    inner = EconomicRouter(w.registry, w.verifier, BetaEstimator(), name="D", verification="expected_loss")
    coord = RecursiveCoordinator(w.executor, inner, overhead_usd=0.0, split_policy="always")
    t, sp = make_task(w, level="mixed", risk="medium", budget=0.06)
    # break every capability so the first child fails
    for d in w.registry.all():
        w.registry.replace(degraded(w.registry.get(d.capability_id), 1.0, d.version))
    w.vault.put(t.task_id, sp)
    o = coord.run(t, ExecutionContext(t.task_id, "principal-1", w.policy, root_task_id=t.task_id))
    assert o.decomposed and o.status == "failed" and o.correct is False
    # siblings after the first failure were cancelled before spending
    assert any(c.status == "cancelled" and c.cost == 0 for c in o.children[1:])


def test_human_cancellation_stops_spending():
    w = World(0)
    r = build_strategy("E-C-learning", w, {})
    t, sp = make_task(w, tid="cancel-me")
    w.governor.cancel("cancel-me")
    o = w.run(r, t, sp, 0)
    assert o.status == "cancelled" and o.cost == 0


def test_shapley_vs_naive_attribution():
    # two perfect substitutes A,B cover items {0,1}; C covers item 2; D contributes nothing
    truth = ["a", "b", "c"]
    contrib = {"A": ([0, 1], ["a", "b"]), "B": ([0, 1], ["a", "b"]), "C": ([2], ["c"]), "D": ([2], ["x"])}
    v = regrade_char_fn("dates", truth, 3.0, contrib)
    phi = shapley_exact(v, list(contrib))
    assert phi["D"] == pytest.approx(0) and phi["A"] == pytest.approx(phi["B"]) == pytest.approx(1.0)
    assert sum(phi.values()) == pytest.approx(3.0)
    loo = leave_one_out(v, list(contrib))
    assert loo["A"] == 0 and loo["B"] == 0          # LOO gives perfect substitutes nothing
    mc, se = shapley_mc(v, list(contrib), 400, random.Random(0))
    assert abs(mc["C"] - phi["C"]) < 0.15


def test_benchmark_reproducible():
    cfg = Config(seeds=[0], n_dev=60, n_eval=30, strategies=["A-static-pro", "E-C-learning", "ORACLE"])
    s1 = run_main(cfg, "/tmp", log=lambda *_: None)
    s2 = run_main(cfg, "/tmp", log=lambda *_: None)
    for k in ("A-static-pro", "E-C-learning"):
        assert s1["eval"][k]["total_cost_usd"] == s2["eval"][k]["total_cost_usd"]
        assert s1["eval"][k]["correct"] == s2["eval"][k]["correct"]
    assert all(v["all_ledgers_reconciled"] for v in s1["integrity"].values())
