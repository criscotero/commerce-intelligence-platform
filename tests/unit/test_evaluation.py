"""Model evaluation tests.

The point of these is that the metric set cannot silently degrade to accuracy.
"""

from __future__ import annotations

import json

import pytest

from commerce_intelligence.evaluation.classification import (
    evaluate_classification,
    majority_class_baseline,
)

pytestmark = pytest.mark.unit

LABELS = ["negative", "neutral", "positive"]


def test_perfect_predictions_score_one() -> None:
    y = ["negative", "neutral", "positive", "positive"]
    result = evaluate_classification(
        y, y, labels=LABELS, model_name="m", dataset="d", label_scheme="three_class"
    )
    assert result.accuracy == 1.0
    assert result.macro_f1 == 1.0
    assert result.weighted_f1 == 1.0
    assert all(c.recall == 1.0 for c in result.per_class)


def test_accuracy_and_macro_f1_diverge_on_imbalanced_data() -> None:
    """The exact failure mode the policy against accuracy-only reporting exists for.

    Nine positives and one negative; predicting "positive" every time scores 0.9
    accuracy while completely failing the class that matters.
    """
    y_true = ["positive"] * 9 + ["negative"]
    y_pred = ["positive"] * 10
    result = evaluate_classification(
        y_true,
        y_pred,
        labels=["negative", "positive"],
        model_name="always_positive",
        dataset="synthetic",
        label_scheme="binary_negative_vs_rest",
    )
    assert result.accuracy == pytest.approx(0.9)
    assert result.macro_f1 < 0.5
    assert result.balanced_accuracy == pytest.approx(0.5)

    negative = next(c for c in result.per_class if c.label == "negative")
    assert negative.recall == 0.0
    assert negative.support == 1


def test_unpredicted_class_scores_zero_rather_than_raising() -> None:
    result = evaluate_classification(
        ["negative", "positive"],
        ["positive", "positive"],
        labels=LABELS,
        model_name="m",
        dataset="d",
        label_scheme="three_class",
    )
    neutral = next(c for c in result.per_class if c.label == "neutral")
    assert neutral.precision == 0.0
    assert neutral.support == 0


def test_confusion_matrix_is_square_and_ordered() -> None:
    result = evaluate_classification(
        ["negative", "neutral", "positive"],
        ["negative", "positive", "positive"],
        labels=LABELS,
        model_name="m",
        dataset="d",
        label_scheme="three_class",
    )
    assert result.labels == LABELS
    assert len(result.confusion_matrix) == 3
    assert all(len(row) == 3 for row in result.confusion_matrix)
    # Row = true class, column = predicted class.
    assert result.confusion_matrix[0][0] == 1  # negative predicted negative
    assert result.confusion_matrix[1][2] == 1  # neutral predicted positive
    assert sum(sum(row) for row in result.confusion_matrix) == 3


def test_confusion_table_renders_with_labels() -> None:
    result = evaluate_classification(
        ["negative", "positive"],
        ["negative", "positive"],
        labels=["negative", "positive"],
        model_name="m",
        dataset="d",
        label_scheme="s",
    )
    table = result.confusion_table()
    assert "true \\ pred" in table
    assert "negative" in table and "positive" in table


def test_worst_class_identifies_lowest_recall() -> None:
    result = evaluate_classification(
        ["negative", "negative", "positive", "positive"],
        ["positive", "positive", "positive", "positive"],
        labels=["negative", "positive"],
        model_name="m",
        dataset="d",
        label_scheme="s",
    )
    worst = result.worst_class()
    assert worst is not None
    assert worst.label == "negative"
    assert worst.recall == 0.0


def test_majority_baseline_predicts_the_most_frequent_class() -> None:
    y_true = ["positive"] * 7 + ["negative"] * 3
    baseline = majority_class_baseline(
        y_true, labels=["negative", "positive"], dataset="d", label_scheme="s"
    )
    assert baseline.accuracy == pytest.approx(0.7)
    assert baseline.model_name == "majority_class[positive]"
    assert baseline.notes


def test_mismatched_lengths_are_rejected() -> None:
    with pytest.raises(ValueError, match="y_true has"):
        evaluate_classification(
            ["a"], ["a", "b"], labels=["a", "b"], model_name="m", dataset="d", label_scheme="s"
        )


def test_empty_predictions_are_rejected() -> None:
    with pytest.raises(ValueError, match="empty prediction set"):
        evaluate_classification([], [], labels=["a"], model_name="m", dataset="d", label_scheme="s")


def test_result_serialises_completely(tmp_path) -> None:
    """Every reported metric must survive the round trip to disk."""
    result = evaluate_classification(
        ["negative", "positive"],
        ["negative", "negative"],
        labels=["negative", "positive"],
        model_name="m",
        dataset="d",
        label_scheme="three_class",
        notes=["a note"],
    )
    path = result.save(tmp_path / "eval.json")
    payload = json.loads(path.read_text(encoding="utf-8"))

    for key in (
        "accuracy",
        "balanced_accuracy",
        "macro_f1",
        "weighted_f1",
        "per_class",
        "confusion_matrix",
        "labels",
        "notes",
        "n_samples",
    ):
        assert key in payload, f"{key} missing from the serialised result"
    assert len(payload["per_class"]) == 2
    assert payload["notes"] == ["a note"]


def test_headline_reports_more_than_accuracy() -> None:
    result = evaluate_classification(
        ["negative", "positive"],
        ["negative", "positive"],
        labels=["negative", "positive"],
        model_name="m",
        dataset="d",
        label_scheme="s",
    )
    headline = result.headline()
    for metric in ("accuracy", "macro_f1", "weighted_f1", "balanced_accuracy"):
        assert metric in headline
