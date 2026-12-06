"""Bridge: economic execution records -> the paper's cognitive-efficiency metrics.

This module does NOT re-implement any paper formula. It maps a list of
``TaskOutcome`` records onto an ``evaluator.evaluate.WorkflowRun`` and calls
``evaluator.evaluate.evaluate`` (the same code that reproduces paper §6).

Mapping (deliberately conservative; all money is synthetic SIM-USD)
--------------------------------------------------------------------
Arm under evaluation (``outs``):

* ``ai_value_usd``  = realized value: sum of ``value_usd`` over tasks that were
  delivered AND graded correct. Abstentions, failures and wrong deliveries add 0.
  (``correct`` is the experimenter's ground-truth grade; the system never sees it.
  The system-validated variant, value of delivered-and-verified outputs, is
  returned separately as ``verified_value_usd``.)
* ``risk_cost_usd`` = sum of ``failure_loss_usd`` over delivered-but-wrong tasks.
* ``token_cost_usd`` (paper M, first part) = provider spend (``provider_cost``).
* ``infra_cost_usd`` (paper M, second part) = verification spend + coordination
  overhead (``verification_cost + infra_cost``). Verification and decomposition
  are metered machine work too, so they belong in M; M is therefore the arm's
  ENTIRE external machine spend, i.e. sum of ``TaskOutcome.cost``.
* human hours = 0 unless ``human_hours`` is given. The principal is scripted
  (the approval gate denies automatically), so 0 is an omission, not a saving.
* ``coord_cost_usd`` = 0 (coordination is already inside M as metered work).

Baseline:

* if ``baseline_outs`` is given (e.g. the ``A-static-pro`` arm on the same
  tasks): ``baseline_value_usd`` = its realized value, ``baseline_other_cost_usd``
  = its total machine spend, ``baseline_risk_cost_usd`` = its wrong-delivery loss;
* otherwise a "no-work" baseline: value 0, cost 0, risk 0 (abstain on everything).

Overuse: ``min_sufficient_cost_usd`` is passed as the paper's
``min_sufficient_ai_cost_usd``; the evaluator computes ``C_AI - min``, where
``C_AI`` = M + human cost + risk cost. ``ce_table`` uses the ORACLE arm's
``C_AI`` as the minimum sufficient cost (the cheapest configuration known to
reach comparable outcomes in this market).

Paper quantities that do NOT map cleanly
----------------------------------------
* q (validation confidence) and d (deployment rate) are left at 1.0 in the
  evaluator call: value is already realized from graded outcomes, so applying q
  and d again would double-discount. Their nearest analogues are reported
  instead: ``verification_pass_rate`` (verified deliveries / verification calls,
  an approximation for q) and ``delivery_rate`` (delivered / tasks, for d).
* Human-AI leverage is undefined (no human hours) and comes back as ``None``.
* "Verified success" follows the v0.1 findings' headline (a delivered output the
  ground-truth grader accepts): ``cost_per_verified_success_usd`` = machine cost /
  correct deliveries. ``cost_per_receipt_verified_success_usd`` additionally
  requires a signed verification receipt; ``verified_share`` = share of delivered
  outputs carrying one.
* Nonuse penalty is relative to the chosen baseline, not to "no AI at all"
  unless the no-work baseline is used.

Precision: the evaluator rounds money to cents, which would erase SIM-USD
amounts of a few tenths of a cent. We therefore call it with every monetary
input scaled to micro-dollars and scale monetary outputs back; ratios are
scale-invariant.
"""

from __future__ import annotations

from typing import Optional

from evaluator.evaluate import WorkflowRun, evaluate

_SCALE = 1_000_000.0  # evaluate in micro-USD, report in USD
_MONEY_KEYS = ("delta_v_usd", "delta_n_usd", "m_usd", "c_ai_usd", "nonuse_penalty_usd",
               "overuse_penalty_usd", "outcome_adjusted_value_usd")


def _ok(o) -> bool:
    return o.status == "delivered" and bool(o.correct)


def _wrong(o) -> bool:
    return o.status == "delivered" and not o.correct


def realized_value(outs) -> float:
    return sum(o.value_usd for o in outs if _ok(o))


def wrong_delivery_loss(outs) -> float:
    return sum(o.failure_loss_usd for o in outs if _wrong(o))


def machine_cost(outs) -> float:
    return sum(o.provider_cost + o.verification_cost + o.infra_cost for o in outs)


def to_workflow_run(outs, *, baseline_outs=None, min_sufficient_cost_usd: Optional[float] = None,
                    human_hours: float = 0.0, loaded_wage_usd: float = 75.0, scale: float = 1.0) -> WorkflowRun:
    """Build the evaluator input for an arm (see module docstring for the mapping)."""
    b = baseline_outs or []
    return WorkflowRun(
        baseline_value_usd=realized_value(b) * scale,
        ai_value_usd=realized_value(outs) * scale,
        baseline_human_hours=0.0,
        baseline_loaded_wage=loaded_wage_usd * scale,
        baseline_other_cost_usd=machine_cost(b) * scale,
        baseline_risk_cost_usd=wrong_delivery_loss(b) * scale,
        token_cost_usd=sum(o.provider_cost for o in outs) * scale,
        infra_cost_usd=sum(o.verification_cost + o.infra_cost for o in outs) * scale,
        ai_human_hours=human_hours,
        ai_loaded_wage=loaded_wage_usd * scale,
        risk_cost_usd=wrong_delivery_loss(outs) * scale,
        validation_confidence=1.0,
        deployment_rate=1.0,
        min_sufficient_ai_cost_usd=(min_sufficient_cost_usd * scale if min_sufficient_cost_usd is not None else None),
    )


def ce_from_outcomes(outs, *, baseline_outs=None, min_sufficient_cost_usd: Optional[float] = None,
                     human_hours: float = 0.0, loaded_wage_usd: float = 75.0) -> dict:
    """Paper metrics for one arm, via ``evaluator.evaluate``. Money in USD (SIM-USD)."""
    r = evaluate(to_workflow_run(outs, baseline_outs=baseline_outs, min_sufficient_cost_usd=min_sufficient_cost_usd,
                                 human_hours=human_hours, loaded_wage_usd=loaded_wage_usd, scale=_SCALE))
    r.pop("summary", None)
    for k in _MONEY_KEYS:
        if r.get(k) is not None:
            r[k] = r[k] / _SCALE
    lev = r.get("human_ai_leverage_usd_per_hour")
    if lev is not None:
        r["human_ai_leverage_usd_per_hour"] = lev / _SCALE
    n = len(outs)
    delivered = sum(o.status == "delivered" for o in outs)
    correct = sum(_ok(o) for o in outs)
    verified = sum(1 for o in outs if o.status == "delivered" and o.verified)
    vcalls = sum(o.verifications for o in outs)
    cost = machine_cost(outs)
    r.update({
        "n": n,
        "baseline": "outcomes" if baseline_outs is not None else "no-work",
        "ai_value_usd": realized_value(outs),
        "verified_value_usd": sum(o.value_usd for o in outs if o.status == "delivered" and o.verified),
        "risk_cost_usd": wrong_delivery_loss(outs),
        "machine_cost_usd": cost,
        "verification_cost_usd": sum(o.verification_cost for o in outs),
        # headline metric of the v0.1 findings: machine cost / graded-correct deliveries
        "cost_per_verified_success_usd": cost / correct if correct else None,
        # stricter: only successes that also carry a signed verification receipt
        "cost_per_receipt_verified_success_usd": (cost / sum(1 for o in outs if _ok(o) and o.verified)
                                                  if any(_ok(o) and o.verified for o in outs) else None),
        "verified_share": verified / delivered if delivered else 0.0,
        "delivery_rate": delivered / n if n else 0.0,
        "verification_pass_rate": verified / vcalls if vcalls else None,
        "harmful_deliveries": sum(_wrong(o) for o in outs),
        "min_sufficient_cost_usd": min_sufficient_cost_usd,
    })
    r["overuse_penalty"] = r["overuse_penalty_usd"]
    return r


def ce_table(summary_outcomes: dict, reference: str, oracle: Optional[str] = None) -> list[dict]:
    """One row per strategy. ΔV and CE are vs ``reference``'s outcomes on the same tasks;
    ``ce_vs_no_work`` uses the no-work baseline; overuse is vs the ``oracle`` arm's C_AI."""
    ref = summary_outcomes[reference]
    min_cost = None
    if oracle is not None and oracle in summary_outcomes:
        min_cost = ce_from_outcomes(summary_outcomes[oracle])["c_ai_usd"]
    rows = []
    for name, outs in summary_outcomes.items():
        r = ce_from_outcomes(outs, baseline_outs=ref, min_sufficient_cost_usd=min_cost)
        r0 = ce_from_outcomes(outs)
        rows.append({
            "strategy": name,
            "n": r["n"],
            "ai_value_usd": r["ai_value_usd"],
            "m_usd": r["m_usd"],
            "risk_cost_usd": r["risk_cost_usd"],
            "delta_v_vs_reference_usd": r["delta_v_usd"],
            "delta_n_vs_reference_usd": r["delta_n_usd"],
            "ce_vs_reference": r["cognitive_efficiency"],
            "ce_vs_no_work": r0["cognitive_efficiency"],
            "oav_usd": r["outcome_adjusted_value_usd"],
            "cost_per_verified_success_usd": r["cost_per_verified_success_usd"],
            "verified_share": r["verified_share"],
            "delivery_rate": r["delivery_rate"],
            "harmful_deliveries": r["harmful_deliveries"],
            "overuse_penalty_usd": r["overuse_penalty_usd"],
        })
    return rows


def format_ce_table(rows: list[dict], reference: str) -> str:
    def f(x, nd=3):
        return "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))
    hdr = ["strategy", "M", "value", "risk", f"dV vs {reference}", "CE vs ref", "CE vs none",
           "$/verified success", "verified%", "harmful", "overuse"]
    lines = [" | ".join(hdr), " | ".join("---" for _ in hdr)]
    for r in rows:
        lines.append(" | ".join([
            r["strategy"], f(r["m_usd"], 4), f(r["ai_value_usd"], 2), f(r["risk_cost_usd"], 2),
            f(r["delta_v_vs_reference_usd"], 2), f(r["ce_vs_reference"], 2), f(r["ce_vs_no_work"], 2),
            f(r["cost_per_verified_success_usd"], 5), f(100 * r["verified_share"], 1),
            f(r["harmful_deliveries"]), f(r["overuse_penalty_usd"], 4)]))
    return "\n".join(lines)
