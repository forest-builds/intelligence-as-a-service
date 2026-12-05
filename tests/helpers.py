import random

from economic_intelligence.contracts import RiskClass, TaskIntent
from economic_intelligence.experiment import World
from economic_intelligence.tasks import FAMILIES, generate, observe_features


def make_task(w: World, cat="dates", level="easy", risk="medium", budget=0.06, seed=0, tid=None, deadline=None,
              value=0.2, loss=0.2):
    rng = random.Random(seed)
    spec = generate(cat, level, rng)
    feats = observe_features(cat, spec.inputs)
    t = TaskIntent(task_id=tid or f"t-{cat}-{level}-{seed}", principal_id="principal-1",
                   objective=FAMILIES[cat].objective, category=cat, inputs=spec.inputs,
                   expected_output=FAMILIES[cat].expected_output, acceptance_criteria=["hidden_tests"],
                   budget_usd=budget, deadline_ms=deadline, risk_class=RiskClass(risk), value_usd=value,
                   failure_loss_usd=loss, policy_ref="pol-main",
                   context={k: v for k, v in feats.items() if k != "item_levels"})
    return t, spec
