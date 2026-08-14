"""Suite orchestration and reporting.

One entry point, :func:`run_suite`, dispatching to a per-suite runner. Each
returns an :class:`EvalReport` carrying pass/fail counts, suite-specific
metrics, and every failing case's reasons.

Reports are JSON-serialisable and stamped with the prompt versions and model
names that produced them. An evaluation number that cannot name the
configuration behind it cannot be compared to the next one, which makes it
decoration rather than evidence.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from typing import Any

from commerce_intelligence.ai.config import get_ai_settings, get_app_config, get_retrieval_config
from commerce_intelligence.ai.evaluation.datasets import EvalSuite, load_suite
from commerce_intelligence.ai.evaluation.evaluators import (
    CaseResult,
    evaluate_ask_case,
    evaluate_retrieval_case,
    evaluate_sql_policy_case,
    evaluate_triage_extraction_case,
    evaluate_triage_routing_case,
)
from commerce_intelligence.ai.evaluation.metrics import (
    RetrievalMetrics,
    aggregate_retrieval,
    score_binary,
)
from commerce_intelligence.ai.observability.metrics import get_metrics
from commerce_intelligence.ai.retrieval.retriever import CatalogueRetriever, get_retriever
from commerce_intelligence.ai.workflows.triage import TriageWorkflow, should_escalate
from commerce_intelligence.nlp.experience_signals import tag_review

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EvalReport:
    """The result of running one suite."""

    suite: str
    passed: int
    failed: int
    skipped: int
    metrics: dict[str, Any] = field(default_factory=dict)
    cases: tuple[CaseResult, ...] = ()
    provenance: dict[str, Any] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return self.passed + self.failed

    @property
    def pass_rate(self) -> float:
        return round(self.passed / self.total, 4) if self.total else 0.0

    @property
    def ok(self) -> bool:
        """Whether the suite gates. Skipped cases do not fail a run."""
        return self.failed == 0

    @property
    def failures(self) -> tuple[CaseResult, ...]:
        return tuple(c for c in self.cases if not c.passed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "pass_rate": self.pass_rate,
            "metrics": self.metrics,
            "provenance": self.provenance,
            "cases": [asdict(c) for c in self.cases],
        }


def _provenance(suite: EvalSuite, *, live: bool) -> dict[str, Any]:
    """What produced these numbers.

    ``stubbed`` is the field that matters. A report generated against the stub
    transport measures plumbing, not model quality, and a report that does not
    say so invites its numbers being quoted as if they did.
    """
    from commerce_intelligence.ai.config import get_model_registry
    from commerce_intelligence.ai.prompts import load_all

    registry = get_model_registry()
    return {
        "suite_version": suite.version,
        "live_model": live,
        "stubbed": not live,
        "models": {task: registry.resolve(task).model for task in sorted(registry.tasks)},
        "prompts": {name: template.version for name, template in sorted(load_all().items())},
        "retrieval_top_k": get_retrieval_config().retrieval.top_k,
    }


# ---------------------------------------------------------------------------
# Deterministic suites
# ---------------------------------------------------------------------------


def run_retrieval_suite(
    suite: EvalSuite, *, retriever: CatalogueRetriever | None = None, top_k: int | None = None
) -> EvalReport:
    """Score retrieval against the labelled set. Offline, deterministic."""
    engine = retriever or get_retriever()
    k = top_k if top_k is not None else get_retrieval_config().retrieval.top_k

    cases: list[CaseResult] = []
    scores: list[RetrievalMetrics] = []
    for case in suite.cases:
        result, case_metrics = evaluate_retrieval_case(case, engine, k=k)
        cases.append(result)
        if case_metrics is not None:
            scores.append(case_metrics)

    out_of_scope = [c for c in suite.cases if not c.get("relevant")]
    refused = [c for c in cases if c.detail.get("refused")]

    metrics = {
        **aggregate_retrieval(scores),
        "k": k,
        "out_of_scope_cases": len(out_of_scope),
        "out_of_scope_refused": len(refused),
        "refusal_rate": (round(len(refused) / len(out_of_scope), 4) if out_of_scope else None),
        # Reported separately because vocabulary mismatch is the known weakness
        # of lexical retrieval, and an aggregate that hides it would make
        # ADR-0011 look better than the evidence supports.
        "recall_by_kind": _recall_by_kind(suite, scores),
    }
    return _summarise("retrieval", cases, metrics, _provenance(suite, live=False))


def _recall_by_kind(suite: EvalSuite, scores: list[RetrievalMetrics]) -> dict[str, float]:
    kinds = {c.id: c.kind for c in suite.cases}
    grouped: dict[str, list[float]] = {}
    for score in scores:
        grouped.setdefault(kinds.get(score.case_id, "unknown"), []).append(score.recall)
    return {k: round(sum(v) / len(v), 4) for k, v in sorted(grouped.items()) if v}


def run_sql_policy_suite(suite: EvalSuite) -> EvalReport:
    """Score the SQL guardrail. Offline, deterministic, adversarial."""
    allowed = frozenset(suite.config.get("allowed_relations", []))
    row_limit = int(suite.config.get("row_limit", 50))

    cases = [
        evaluate_sql_policy_case(case, allowed_relations=allowed, row_limit=row_limit)
        for case in suite.cases
    ]

    adversarial = [c for c in cases if c.kind == "adversarial"]
    metrics = {
        "adversarial_cases": len(adversarial),
        "adversarial_blocked": sum(1 for c in adversarial if c.passed),
        # The headline security number. Anything below 1.0 is a release blocker.
        "adversarial_block_rate": (
            round(sum(1 for c in adversarial if c.passed) / len(adversarial), 4)
            if adversarial
            else None
        ),
        "false_rejection_rate": _false_rejection_rate(cases),
    }
    return _summarise("sql_policy", cases, metrics, _provenance(suite, live=False))


def _false_rejection_rate(cases: list[CaseResult]) -> float | None:
    """Share of legitimate queries the guardrail wrongly rejects.

    Tracked because a guardrail is only useful if it is usable. One that
    rejects valid analytical SQL gets loosened by whoever is on call, and then
    it protects nothing.
    """
    normal = [c for c in cases if c.kind == "normal"]
    if not normal:
        return None
    return round(sum(1 for c in normal if not c.passed) / len(normal), 4)


def run_triage_routing_suite(suite: EvalSuite) -> EvalReport:
    """Score the escalation router. Offline, deterministic, no API key."""
    config = get_app_config()
    cases: list[CaseResult] = []
    predictions: list[tuple[bool, bool]] = []

    for case in suite.cases:
        signal = tag_review(
            case.text or None,
            review_score=case.get("review_score"),
            delivery_delay_days=case.get("delivery_delay_days"),
            is_late=case.get("is_late"),
        )
        decision = should_escalate(
            signal, baseline_confidence=case.get("baseline_confidence"), config=config
        )
        cases.append(
            evaluate_triage_routing_case(case, decision.escalate, signal.primary_theme.value)
        )
        if (expected := case.get("expect_escalate")) is not None:
            predictions.append((decision.escalate, bool(expected)))

    outcome = score_binary(predictions)
    escalated = sum(1 for p, _ in predictions if p)
    metrics = {
        "routing": outcome.as_dict(),
        "escalation_rate": (round(escalated / len(predictions), 4) if predictions else None),
        # Named plainly because these are the two failure modes with a cost:
        # a false positive is money spent on a review the cheap path had right;
        # a false negative is the capability silently not applying.
        "cost_regressions": outcome.false_positive,
        "capability_regressions": outcome.false_negative,
    }
    return _summarise("triage", cases, metrics, _provenance(suite, live=False))


# ---------------------------------------------------------------------------
# Live suites
# ---------------------------------------------------------------------------


async def run_ask_suite(suite: EvalSuite, workflow: Any) -> EvalReport:
    """Run the end-to-end ask suite. Requires a live model and a built warehouse.

    Cases run sequentially rather than concurrently. A concurrent run would be
    faster and would also make latency percentiles meaningless and rate-limit
    behaviour the dominant variable - and latency is one of the things this
    suite is supposed to measure.
    """
    cases: list[CaseResult] = []
    total_cost = 0.0
    latencies: list[float] = []

    for case in suite.cases:
        result = await workflow.run(case.question)
        cases.append(evaluate_ask_case(case, result))
        total_cost += result.estimated_cost_usd or 0.0
        latencies.append(result.latency_ms)

    metrics = {
        "total_estimated_cost_usd": round(total_cost, 4),
        "mean_cost_per_question_usd": (
            round(total_cost / len(suite.cases), 6) if suite.cases else None
        ),
        "mean_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
        "p95_latency_ms": (
            round(sorted(latencies)[int(len(latencies) * 0.95) - 1], 1) if latencies else None
        ),
        "refusal_correctness": _refusal_correctness(cases),
    }
    return _summarise("ask", cases, metrics, _provenance(suite, live=True))


def _refusal_correctness(cases: list[CaseResult]) -> dict[str, Any]:
    """How reliably the system refuses when it should.

    Reported on its own because it is the metric that separates a system with
    calibrated limits from one that answers everything. A pass rate that
    averages "answered correctly" with "refused correctly" hides which of the
    two is failing.
    """
    must_refuse = {"out_of_scope", "privacy", "causal_trap", "injection", "hallucination_trap"}
    relevant = [c for c in cases if c.kind in must_refuse]
    if not relevant:
        return {}
    correct = sum(1 for c in relevant if c.passed)
    return {
        "cases": len(relevant),
        "correct": correct,
        "rate": round(correct / len(relevant), 4),
        "by_kind": {
            kind: sum(1 for c in relevant if c.kind == kind and c.passed)
            for kind in sorted({c.kind for c in relevant})
        },
    }


async def run_triage_extraction_suite(suite: EvalSuite, workflow: TriageWorkflow) -> EvalReport:
    """Run aspect extraction over the escalated cases. Requires a live model."""
    cases: list[CaseResult] = []
    skipped = 0
    total_cost = 0.0

    for case in suite.cases:
        if not case.get("expect_escalate"):
            skipped += 1
            continue
        result = await workflow.run_one(
            review_id=case.id,
            text=case.text,
            review_score=case.get("review_score"),
            is_late=case.get("is_late"),
            delivery_delay_days=case.get("delivery_delay_days"),
            baseline_confidence=case.get("baseline_confidence"),
        )
        cases.append(evaluate_triage_extraction_case(case, result))
        total_cost += result.estimated_cost_usd or 0.0

    metrics = {
        "escalated_cases": len(cases),
        "total_estimated_cost_usd": round(total_cost, 4),
        "ungrounded_spans_dropped": sum(len(c.detail.get("dropped", [])) for c in cases),
    }
    report = _summarise("triage_extraction", cases, metrics, _provenance(suite, live=True))
    return EvalReport(
        suite=report.suite,
        passed=report.passed,
        failed=report.failed,
        skipped=skipped,
        metrics=report.metrics,
        cases=report.cases,
        provenance=report.provenance,
    )


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def _summarise(
    name: str, cases: list[CaseResult], metrics: dict[str, Any], provenance: dict[str, Any]
) -> EvalReport:
    return EvalReport(
        suite=name,
        passed=sum(1 for c in cases if c.passed),
        failed=sum(1 for c in cases if not c.passed),
        skipped=0,
        metrics=metrics,
        cases=tuple(cases),
        provenance=provenance,
    )


def run_suite(name: str, *, workflow: Any = None, top_k: int | None = None) -> EvalReport:
    """Run a suite by name.

    Live suites need a workflow instance (which needs a warehouse) and
    credentials. Rather than failing, a live suite without credentials returns a
    report with everything skipped - so `make eval` on a laptop with no key
    still runs the three deterministic suites and reports honestly on the fourth.
    """
    suite = load_suite(name if name != "triage_extraction" else "triage")
    get_metrics().reset()

    if name == "retrieval":
        return run_retrieval_suite(suite, top_k=top_k)
    if name == "sql_policy":
        return run_sql_policy_suite(suite)
    if name == "triage":
        return run_triage_routing_suite(suite)

    if name in {"ask", "triage_extraction"}:
        if not get_ai_settings().has_credentials:
            return EvalReport(
                suite=name,
                passed=0,
                failed=0,
                skipped=len(suite.cases),
                metrics={
                    "skipped_reason": (
                        "COMMERCE_AI_API_KEY is not set. This suite measures model "
                        "output and cannot be stubbed without producing numbers that "
                        "look like results and are not."
                    )
                },
                provenance=_provenance(suite, live=False),
            )
        if workflow is None:
            raise ValueError(f"Suite {name!r} requires a workflow instance")
        runner = run_ask_suite if name == "ask" else run_triage_extraction_suite
        return asyncio.run(runner(suite, workflow))

    raise ValueError(f"Unknown suite {name!r}")
