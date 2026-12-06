"""ce_bridge: economic execution records -> paper CE metrics (via evaluator.evaluate)."""

import json
import os
import subprocess
import sys

import pytest

from economic_intelligence.ce_bridge import ce_from_outcomes, ce_table, to_workflow_run
from economic_intelligence.execution import TaskOutcome
from evaluator import WorkflowRun, evaluate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def out(tid, status, correct, value, loss, pc=0.0, vc=0.0, infra=0.0, verified=False, verifications=0):
    return TaskOutcome(task_id=tid, category="dates", difficulty="easy", risk_class="medium",
                       value_usd=value, failure_loss_usd=loss, status=status, correct=correct,
                       verified=verified, provider_cost=pc, verification_cost=vc, infra_cost=infra,
                       verifications=verifications)


def arm():
    return [
        out("t1", "delivered", True, 1.0, 3.0, pc=0.010, vc=0.002, verified=True, verifications=1),
        out("t2", "delivered", False, 0.2, 0.2, pc=0.004),
        out("t3", "abstained", None, 0.2, 0.2),
        out("t4", "delivered", True, 0.2, 0.2, pc=0.004, infra=0.0005),
    ]


def baseline():
    return [
        out("t1", "delivered", True, 1.0, 3.0, pc=0.012),
        out("t2", "delivered", False, 0.2, 0.2, pc=0.004),
        out("t3", "abstained", None, 0.2, 0.2),
        out("t4", "delivered", False, 0.2, 0.2, pc=0.004),
    ]


A = pytest.approx


def test_no_work_baseline_hand_calculation():
    r = ce_from_outcomes(arm())
    # value = 1.0 + 0.2 (t1, t4) ; risk = 0.2 (t2) ; M = .010+.002+.004+.004+.0005
    assert r["baseline"] == "no-work"
    assert r["ai_value_usd"] == A(1.2)
    assert r["risk_cost_usd"] == A(0.2)
    assert r["m_usd"] == A(0.0205)
    assert r["delta_v_usd"] == A(1.2)
    assert r["cognitive_efficiency"] == A(1.2 / 0.0205, abs=0.01)
    assert r["c_ai_usd"] == A(0.2205)
    assert r["delta_n_usd"] == A(1.2 - 0.2205)
    assert r["outcome_adjusted_value_usd"] == A(1.2 - 0.2)        # q = d = 1
    assert r["overuse_penalty_usd"] is None
    assert r["human_ai_leverage_usd_per_hour"] is None
    assert r["cost_per_verified_success_usd"] == A(0.0205 / 2)
    assert r["cost_per_receipt_verified_success_usd"] == A(0.0205 / 1)
    assert r["verified_share"] == A(1 / 3)
    assert r["delivery_rate"] == A(3 / 4)
    assert r["verification_pass_rate"] == A(1.0)
    assert r["verified_value_usd"] == A(1.0)
    assert r["harmful_deliveries"] == 1


def test_reference_baseline_and_overuse():
    r = ce_from_outcomes(arm(), baseline_outs=baseline(), min_sufficient_cost_usd=0.1)
    # baseline: value 1.0, cost 0.020, risk 0.4  -> dV = 0.2, CE = 0.2 / 0.0205
    assert r["delta_v_usd"] == A(0.2)
    assert r["cognitive_efficiency"] == A(0.2 / 0.0205, abs=0.01)
    assert r["delta_n_usd"] == A((1.2 - 0.2205) - (1.0 - 0.42))
    assert r["nonuse_penalty_usd"] == A(0.3995)
    assert r["overuse_penalty_usd"] == A(0.2205 - 0.1)
    assert r["overuse_penalty"] == r["overuse_penalty_usd"]


def test_sub_cent_amounts_are_not_rounded_away():
    tiny = [out("t", "delivered", True, 0.05, 0.02, pc=0.0004)]
    r = ce_from_outcomes(tiny, min_sufficient_cost_usd=0.0001)
    assert r["m_usd"] == A(0.0004)
    assert r["overuse_penalty_usd"] == A(0.0003)
    assert r["cognitive_efficiency"] == A(125.0)


def test_mapping_agrees_with_evaluator_on_hand_made_run():
    # dollar-scale outcomes so the evaluator's cent rounding is exact in both paths
    outs = [out("a", "delivered", True, 300.0, 50.0, pc=4.0, vc=1.5, infra=0.5, verified=True, verifications=1),
            out("b", "delivered", False, 100.0, 40.0, pc=2.0)]
    base = [out("a", "delivered", True, 300.0, 50.0, pc=10.0),
            out("b", "abstained", None, 100.0, 40.0)]
    hand = WorkflowRun(baseline_value_usd=300.0, ai_value_usd=300.0, baseline_human_hours=0.0,
                       baseline_loaded_wage=75.0, baseline_other_cost_usd=10.0, baseline_risk_cost_usd=0.0,
                       token_cost_usd=6.0, infra_cost_usd=2.0, risk_cost_usd=40.0,
                       validation_confidence=1.0, deployment_rate=1.0, min_sufficient_ai_cost_usd=20.0)
    built = to_workflow_run(outs, baseline_outs=base, min_sufficient_cost_usd=20.0)
    assert built == hand
    expected = evaluate(hand)
    got = ce_from_outcomes(outs, baseline_outs=base, min_sufficient_cost_usd=20.0)
    for k in ("delta_v_usd", "delta_n_usd", "m_usd", "c_ai_usd", "cognitive_efficiency", "token_roi_machine",
              "token_roi_total", "nonuse_penalty_usd", "overuse_penalty_usd", "outcome_adjusted_value_usd", "q", "d"):
        assert got[k] == A(expected[k], abs=1e-6), k


def test_human_hours_flow_through():
    r = ce_from_outcomes(arm(), human_hours=0.5, loaded_wage_usd=60.0)
    assert r["c_ai_usd"] == A(0.2205 + 30.0)
    assert r["human_ai_leverage_usd_per_hour"] == A(1.2 / 0.5)


def test_ce_table_rows():
    orc = [out("t1", "delivered", True, 1.0, 3.0, pc=0.010),
           out("t2", "abstained", None, 0.2, 0.2),
           out("t3", "abstained", None, 0.2, 0.2),
           out("t4", "delivered", True, 0.2, 0.2, pc=0.004)]
    rows = {r["strategy"]: r for r in ce_table({"ref": baseline(), "arm": arm(), "ORACLE": orc}, "ref", "ORACLE")}
    assert rows["ref"]["delta_v_vs_reference_usd"] == A(0.0)
    assert rows["arm"]["delta_v_vs_reference_usd"] == A(0.2)
    assert rows["arm"]["ce_vs_no_work"] == A(1.2 / 0.0205, abs=0.01)
    assert rows["ORACLE"]["overuse_penalty_usd"] == A(0.0)
    assert rows["arm"]["overuse_penalty_usd"] == A(0.2205 - 0.014)
    assert rows["ref"]["overuse_penalty_usd"] == A(0.42 - 0.014)


def _cli(*args, timeout=300):
    env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    return subprocess.run([sys.executable, "-m", "economic_intelligence", *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=timeout)


def test_cli_run_quick(tmp_path):
    p = _cli("run", "--quick", "--out", str(tmp_path))
    assert p.returncode == 0, p.stderr[-2000:]
    assert (tmp_path / "summary.json").exists()


def test_cli_evaluate_and_ce(tmp_path):
    p = _cli("evaluate", "--input", os.path.join(ROOT, "evaluator", "examples", "paper-section-6.json"))
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["cognitive_efficiency"] == A(33.33)
    p = _cli("ce", "--n-dev", "40", "--n-eval", "20", "--strategies", "A-static-pro", "E-C-learning", "--json")
    assert p.returncode == 0, p.stderr
    rows = json.loads(p.stdout)
    assert [r["strategy"] for r in rows] == ["A-static-pro", "E-C-learning"]
