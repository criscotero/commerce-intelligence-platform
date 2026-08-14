"""Retrieval metrics: Recall@k, Precision@k, MRR, nDCG@k, hit rate.

Retrieval is scored separately from generation because the two failures need
different fixes and an end-to-end number cannot tell them apart. If Recall@5 is
0.6, no amount of prompt work will fix the 40% of questions whose answer was
never in the context.

Which metric matters depends on what the retrieved set is for. Here it is
"context handed to a model with a 12,000-character budget", so:

  * **Recall@k is the primary metric.** A missing document makes the question
    unanswerable. An extra one costs a few hundred tokens.
  * **Precision@k is secondary** and is reported to keep an eye on cost, not
    correctness.
  * **MRR and nDCG** capture ordering, which matters because the context is
    assembled with the strongest document nearest the question.

Out-of-scope cases - those with an empty relevant set - are scored on refusal
instead, and are excluded from the ranking metrics entirely. Averaging a
recall of 0 for a question that *should* retrieve nothing would make the
headline number a function of how many refusal cases the file happens to
contain.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RetrievalMetrics:
    """Scores for one query."""

    case_id: str
    recall: float
    precision: float
    reciprocal_rank: float
    ndcg: float
    hit: bool
    retrieved: tuple[str, ...]
    relevant: tuple[str, ...]
    missed: tuple[str, ...]

    @property
    def perfect(self) -> bool:
        return self.recall == 1.0


def score_retrieval(
    *, case_id: str, retrieved: list[str], relevant: list[str], k: int
) -> RetrievalMetrics:
    """Score one query's ranked results against its labelled relevant set.

    Args:
        retrieved: Document ids in rank order, best first.
        relevant: Labelled relevant ids, unordered.
        k: Cutoff.
    """
    top_k = retrieved[:k]
    relevant_set = set(relevant)

    if not relevant_set:
        # Out-of-scope case. Ranking metrics are undefined; the runner scores
        # these on whether retrieval refused. Returning zeros here and letting
        # the aggregator exclude them keeps the shape uniform.
        return RetrievalMetrics(
            case_id=case_id,
            recall=0.0,
            precision=0.0,
            reciprocal_rank=0.0,
            ndcg=0.0,
            hit=False,
            retrieved=tuple(top_k),
            relevant=(),
            missed=(),
        )

    found = [doc for doc in top_k if doc in relevant_set]
    recall = len(found) / len(relevant_set)
    precision = len(found) / len(top_k) if top_k else 0.0

    reciprocal_rank = 0.0
    for rank, doc in enumerate(top_k, start=1):
        if doc in relevant_set:
            reciprocal_rank = 1.0 / rank
            break

    return RetrievalMetrics(
        case_id=case_id,
        recall=recall,
        precision=precision,
        reciprocal_rank=reciprocal_rank,
        ndcg=_ndcg(top_k, relevant_set),
        hit=bool(found),
        retrieved=tuple(top_k),
        relevant=tuple(sorted(relevant_set)),
        missed=tuple(sorted(relevant_set - set(top_k))),
    )


def _ndcg(retrieved: list[str], relevant: set[str]) -> float:
    """Normalised discounted cumulative gain.

    Binary relevance - a document either is or is not needed to answer the
    question, and inventing a graded scale would be assigning precision the
    labels do not have. The ideal ranking puts every relevant document first,
    so the denominator is the DCG of ``min(len(relevant), len(retrieved))``
    hits in the top positions.
    """
    if not relevant or not retrieved:
        return 0.0
    dcg = sum(
        1.0 / math.log2(rank + 1) for rank, doc in enumerate(retrieved, start=1) if doc in relevant
    )
    ideal_hits = min(len(relevant), len(retrieved))
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg else 0.0


def aggregate_retrieval(scores: list[RetrievalMetrics]) -> dict[str, float | int]:
    """Corpus-level averages over in-scope cases only.

    Macro-averaged - each question counts once regardless of how many documents
    it needs. Micro-averaging would let the three-document questions dominate
    the headline number.
    """
    in_scope = [s for s in scores if s.relevant]
    n = len(in_scope)
    if not n:
        return {"cases": 0}

    return {
        "cases": n,
        "recall_at_k": round(sum(s.recall for s in in_scope) / n, 4),
        "precision_at_k": round(sum(s.precision for s in in_scope) / n, 4),
        "mrr": round(sum(s.reciprocal_rank for s in in_scope) / n, 4),
        "ndcg_at_k": round(sum(s.ndcg for s in in_scope) / n, 4),
        "hit_rate": round(sum(1 for s in in_scope if s.hit) / n, 4),
        "perfect_recall_rate": round(sum(1 for s in in_scope if s.perfect) / n, 4),
    }


# ---------------------------------------------------------------------------
# Classification metrics, for the triage routing suite
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BinaryOutcome:
    """Confusion-matrix counts for a binary decision."""

    true_positive: int = 0
    false_positive: int = 0
    true_negative: int = 0
    false_negative: int = 0

    @property
    def total(self) -> int:
        return self.true_positive + self.false_positive + self.true_negative + self.false_negative

    @property
    def precision(self) -> float:
        denominator = self.true_positive + self.false_positive
        return self.true_positive / denominator if denominator else 0.0

    @property
    def recall(self) -> float:
        denominator = self.true_positive + self.false_negative
        return self.true_positive / denominator if denominator else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0

    @property
    def accuracy(self) -> float:
        return (self.true_positive + self.true_negative) / self.total if self.total else 0.0

    def as_dict(self) -> dict[str, float | int]:
        """Both the counts and the derived rates.

        The raw counts are reported alongside the rates on purpose: an F1 of
        0.8 over five cases and over five hundred are different claims, and a
        report that shows only the rate hides which one it is.
        """
        return {
            "true_positive": self.true_positive,
            "false_positive": self.false_positive,
            "true_negative": self.true_negative,
            "false_negative": self.false_negative,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
            "accuracy": round(self.accuracy, 4),
        }


def score_binary(predictions: list[tuple[bool, bool]]) -> BinaryOutcome:
    """Confusion matrix from ``(predicted, expected)`` pairs."""
    counts = {"tp": 0, "fp": 0, "tn": 0, "fn": 0}
    for predicted, expected in predictions:
        if predicted and expected:
            counts["tp"] += 1
        elif predicted and not expected:
            counts["fp"] += 1
        elif not predicted and not expected:
            counts["tn"] += 1
        else:
            counts["fn"] += 1
    return BinaryOutcome(
        true_positive=counts["tp"],
        false_positive=counts["fp"],
        true_negative=counts["tn"],
        false_negative=counts["fn"],
    )
