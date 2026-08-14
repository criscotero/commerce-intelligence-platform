"""Model evaluation: metrics, baselines and result serialisation."""

from commerce_intelligence.evaluation.classification import (
    ClassMetrics,
    EvaluationResult,
    evaluate_classification,
    majority_class_baseline,
)

__all__ = [
    "ClassMetrics",
    "EvaluationResult",
    "evaluate_classification",
    "majority_class_baseline",
]
