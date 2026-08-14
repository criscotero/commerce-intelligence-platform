"""Classification evaluation.

Accuracy alone is not reported anywhere in this project, by policy. The review
corpus is heavily imbalanced - roughly three fifths of real Olist reviews are
5-star - so a model that predicts "positive" unconditionally scores well on
accuracy while being useless for the task that matters, which is finding
dissatisfied customers. Macro F1, per-class recall and the confusion matrix are
what expose that failure, so they are always computed together.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    f1_score,
    precision_recall_fscore_support,
)


@dataclass(frozen=True, slots=True)
class ClassMetrics:
    """Per-class precision, recall, F1 and support."""

    label: str
    precision: float
    recall: float
    f1: float
    support: int


@dataclass
class EvaluationResult:
    """Full evaluation of one classifier on one dataset."""

    model_name: str
    dataset: str
    label_scheme: str
    n_samples: int
    accuracy: float
    balanced_accuracy: float
    macro_f1: float
    weighted_f1: float
    per_class: list[ClassMetrics] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    confusion_matrix: list[list[int]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True), encoding="utf-8")
        return path

    def headline(self) -> str:
        return (
            f"{self.model_name} [{self.label_scheme}] n={self.n_samples} "
            f"accuracy={self.accuracy:.3f} macro_f1={self.macro_f1:.3f} "
            f"weighted_f1={self.weighted_f1:.3f} balanced_accuracy={self.balanced_accuracy:.3f}"
        )

    def confusion_table(self) -> str:
        """Render the confusion matrix as text (rows = true, columns = predicted)."""
        width = max(len(label) for label in self.labels) + 2
        header = " " * width + "".join(f"{label:>{width}}" for label in self.labels)
        rows = [
            f"{label:<{width}}" + "".join(f"{count:>{width}}" for count in row)
            for label, row in zip(self.labels, self.confusion_matrix, strict=True)
        ]
        return "\n".join(["true \\ pred", header, *rows])

    def worst_class(self) -> ClassMetrics | None:
        """The class with the lowest recall - usually where the model is failing."""
        return min(self.per_class, key=lambda c: c.recall) if self.per_class else None


def evaluate_classification(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    *,
    labels: Sequence[str],
    model_name: str,
    dataset: str,
    label_scheme: str,
    notes: Sequence[str] = (),
) -> EvaluationResult:
    """Compute the full metric set for one set of predictions.

    ``labels`` fixes the class order so that confusion matrices from different
    runs line up. ``zero_division=0`` makes a class the model never predicts
    score 0 precision rather than raising - that is a real result, not an error.
    """
    if len(y_true) != len(y_pred):
        raise ValueError(f"y_true has {len(y_true)} rows but y_pred has {len(y_pred)}")
    if not y_true:
        raise ValueError("Cannot evaluate an empty prediction set")

    label_list = list(labels)
    precision, recall, f1, support = precision_recall_fscore_support(
        y_true, y_pred, labels=label_list, zero_division=0
    )
    matrix = confusion_matrix(y_true, y_pred, labels=label_list)

    return EvaluationResult(
        model_name=model_name,
        dataset=dataset,
        label_scheme=label_scheme,
        n_samples=len(y_true),
        accuracy=float(accuracy_score(y_true, y_pred)),
        balanced_accuracy=float(balanced_accuracy_score(y_true, y_pred)),
        macro_f1=float(
            f1_score(y_true, y_pred, labels=label_list, average="macro", zero_division=0)
        ),
        weighted_f1=float(
            f1_score(y_true, y_pred, labels=label_list, average="weighted", zero_division=0)
        ),
        per_class=[
            ClassMetrics(
                label=label,
                precision=float(p),
                recall=float(r),
                f1=float(f),
                support=int(s),
            )
            for label, p, r, f, s in zip(label_list, precision, recall, f1, support, strict=True)
        ],
        labels=label_list,
        confusion_matrix=np.asarray(matrix, dtype=int).tolist(),
        notes=list(notes),
    )


def majority_class_baseline(
    y_true: Sequence[str],
    *,
    labels: Sequence[str],
    dataset: str,
    label_scheme: str,
) -> EvaluationResult:
    """Evaluate the "always predict the most common class" baseline.

    Every model result should be read against this. On an imbalanced corpus it
    is the number that makes an 80%-accuracy classifier look like what it is.
    """
    values, counts = np.unique(np.asarray(y_true), return_counts=True)
    majority = str(values[int(np.argmax(counts))])
    return evaluate_classification(
        y_true,
        [majority] * len(y_true),
        labels=labels,
        model_name=f"majority_class[{majority}]",
        dataset=dataset,
        label_scheme=label_scheme,
        notes=["Trivial reference point: predicts the most frequent training class for every row."],
    )
