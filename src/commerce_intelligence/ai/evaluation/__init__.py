"""Evaluation infrastructure.

    datasets.py    loads and validates the YAML suites in evals/
    metrics.py     retrieval metrics (Recall@k, Precision@k, MRR, nDCG, hit rate)
    evaluators.py  per-suite scoring
    runners.py     orchestration, reporting, exit codes

The organising principle is the split between what can be checked exactly and
what cannot. Three of the four suites - retrieval, sql_policy, and the routing
half of triage - are fully deterministic: they need no API key, they produce the
same numbers on every run, and they gate CI. Only answer quality needs a live
model, and it is quarantined behind an explicit flag.

That split is not a compromise forced by cost. It reflects where the real risk
in this system sits: a retrieval regression or a guardrail regression is a
correctness or security failure that must never merge, while a small drift in
prose quality is a thing to notice and investigate.
"""

from __future__ import annotations

from commerce_intelligence.ai.evaluation.datasets import EvalCase, EvalSuite, load_suite
from commerce_intelligence.ai.evaluation.metrics import (
    RetrievalMetrics,
    aggregate_retrieval,
    score_retrieval,
)
from commerce_intelligence.ai.evaluation.runners import EvalReport, run_suite

__all__ = [
    "EvalCase",
    "EvalReport",
    "EvalSuite",
    "RetrievalMetrics",
    "aggregate_retrieval",
    "load_suite",
    "run_suite",
    "score_retrieval",
]
