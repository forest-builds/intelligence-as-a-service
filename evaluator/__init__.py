"""Cognitive Efficiency Evaluator (paper §4-6).

    from evaluator import WorkflowRun, evaluate

Note: the package attribute ``evaluator.evaluate`` is the *function*; import the
module explicitly with ``from evaluator.evaluate import ...`` if you need it.
"""

from .evaluate import WorkflowRun, estimate_qd_from_log, evaluate

__all__ = ["WorkflowRun", "evaluate", "estimate_qd_from_log"]
