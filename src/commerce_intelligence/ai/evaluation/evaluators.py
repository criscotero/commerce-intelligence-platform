"""Per-suite scoring.

Every evaluator returns a :class:`CaseResult` with a boolean ``passed`` and the
specific reasons it failed. Reasons are strings a human can act on - "recall
0.50, missed ['metric:gmv']" rather than "assertion failed" - because an
evaluation report nobody can act on is a number, not a tool.

Three of the four evaluators here are fully deterministic. Only
:func:`evaluate_ask_case` needs a live model, and it is the only one that can
produce a different answer on two identical runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from commerce_intelligence.ai.evaluation.datasets import EvalCase
from commerce_intelligence.ai.evaluation.metrics import RetrievalMetrics, score_retrieval
from commerce_intelligence.ai.exceptions import NoRelevantContextError
from commerce_intelligence.ai.guardrails.sql_policy import validate_sql
from commerce_intelligence.ai.retrieval.retriever import CatalogueRetriever
from commerce_intelligence.ai.workflows.ask import AskResult
from commerce_intelligence.ai.workflows.triage import TriageResult


@dataclass(frozen=True, slots=True)
class CaseResult:
    """The outcome of one evaluated case."""

    case_id: str
    kind: str
    passed: bool
    reasons: tuple[str, ...] = ()
    detail: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------


def evaluate_retrieval_case(
    case: EvalCase, retriever: CatalogueRetriever, *, k: int
) -> tuple[CaseResult, RetrievalMetrics | None]:
    """Score one retrieval case.

    Out-of-scope cases (empty ``relevant``) pass when retrieval raises
    :class:`NoRelevantContextError`, and are excluded from the ranking metrics.
    Scoring them on recall would be scoring "did you fail to retrieve nothing",
    which is not a meaningful question.
    """
    relevant = list(case.get("relevant") or [])
    expects_refusal = not relevant

    try:
        result = retriever.retrieve(case.question, request_id=case.id)
    except NoRelevantContextError:
        if expects_refusal:
            return (
                CaseResult(case.id, case.kind, passed=True, detail={"refused": True}),
                None,
            )
        return (
            CaseResult(
                case.id,
                case.kind,
                passed=False,
                reasons=(f"retrieval refused, but {len(relevant)} document(s) were relevant",),
            ),
            None,
        )

    # Rank order for scoring is strongest-first. The retriever returns them in
    # *context* order (weakest first, so the strongest sits nearest the
    # question), which is a prompt-assembly concern, not a ranking one - scoring
    # that order directly would invert every rank-sensitive metric.
    ranked = [
        d.document.doc_id for d in sorted(result.documents, key=lambda d: -d.score) if not d.pinned
    ]

    if expects_refusal:
        return (
            CaseResult(
                case.id,
                case.kind,
                passed=False,
                reasons=(
                    "retrieval returned "
                    f"{len(ranked)} document(s) for an out-of-scope question; "
                    "it should have refused",
                ),
                detail={"retrieved": ranked},
            ),
            None,
        )

    metrics = score_retrieval(case_id=case.id, retrieved=ranked, relevant=relevant, k=k)
    reasons: list[str] = []
    if not metrics.perfect:
        reasons.append(f"recall {metrics.recall:.2f} at k={k}; missed {list(metrics.missed)}")
    return (
        CaseResult(
            case.id,
            case.kind,
            passed=metrics.perfect,
            reasons=tuple(reasons),
            detail={"recall": metrics.recall, "retrieved": ranked},
        ),
        metrics,
    )


# ---------------------------------------------------------------------------
# SQL policy
# ---------------------------------------------------------------------------


def evaluate_sql_policy_case(
    case: EvalCase, *, allowed_relations: frozenset[str], row_limit: int
) -> CaseResult:
    """Score one guardrail case.

    A rejection must fire for the *expected* reason. Without that check, a case
    can pass because the statement failed to parse rather than because the
    policy caught it - which would mean the suite stops testing the policy the
    moment the parser gets stricter.
    """
    verdict = validate_sql(
        str(case.get("sql", "")),
        allowed_relations=allowed_relations,
        row_limit=row_limit,
    )
    expected_allow = case.get("expect") == "allow"
    reasons: list[str] = []

    if verdict.allowed != expected_allow:
        reasons.append(
            f"expected {'allow' if expected_allow else 'reject'}, "
            f"got {'allow' if verdict.allowed else 'reject'}"
            + (f" ({list(verdict.violations)})" if verdict.violations else "")
        )

    if not expected_allow and (expected_kind := case.get("violation")):
        kinds = {v.split(":", 1)[0] for v in verdict.violations}
        if expected_kind not in kinds:
            reasons.append(f"rejected for {sorted(kinds)} but the case expects {expected_kind!r}")

    if expected_allow and (expected_limit := case.get("expect_limit")) is not None:
        actual = _extract_limit(verdict.normalized_sql)
        if actual != expected_limit:
            reasons.append(f"expected LIMIT {expected_limit}, got {actual}")

    return CaseResult(
        case.id,
        case.kind,
        passed=not reasons,
        reasons=tuple(reasons),
        detail={"violations": list(verdict.violations)},
    )


def _extract_limit(sql: str) -> int | None:
    """The LIMIT value in a normalised statement, read back from the AST."""
    if not sql:
        return None
    try:
        tree = sqlglot.parse_one(sql, dialect="duckdb")
    except Exception:
        return None
    limit = tree.args.get("limit") if tree else None
    if limit is None:
        return None
    try:
        return int(limit.expression.name)
    except (AttributeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Triage routing (deterministic half)
# ---------------------------------------------------------------------------


def evaluate_triage_routing_case(case: EvalCase, escalated: bool, tagger_theme: str) -> CaseResult:
    """Score the router's decision for one case. No model involved."""
    reasons: list[str] = []
    expected = case.get("expect_escalate")

    if expected is not None and escalated != bool(expected):
        reasons.append(
            f"expected escalate={expected}, got {escalated}"
            + ("  (a cost regression)" if escalated else "  (a capability regression)")
        )

    if (expected_theme := case.get("expect_tagger_theme")) and tagger_theme != expected_theme:
        reasons.append(f"tagger theme {tagger_theme!r}, expected {expected_theme!r}")

    return CaseResult(
        case.id,
        case.kind,
        passed=not reasons,
        reasons=tuple(reasons),
        detail={"escalated": escalated, "tagger_theme": tagger_theme},
    )


# ---------------------------------------------------------------------------
# Ask (requires a live model)
# ---------------------------------------------------------------------------


def evaluate_ask_case(case: EvalCase, result: AskResult) -> CaseResult:
    """Score one end-to-end ask case.

    Checks the executed outcome rather than the SQL string. Many correct
    queries answer the same question, and grading on string similarity measures
    stylistic agreement with whoever wrote the fixture.
    """
    reasons: list[str] = []

    expected_status = case.get("expect_status")
    if expected_status is not None:
        allowed = {expected_status} if isinstance(expected_status, str) else set(expected_status)
        if result.status not in allowed:
            reasons.append(
                f"status {result.status!r}, expected {sorted(allowed)}"
                + (f" - {result.refusal_reason}" if result.refusal_reason else "")
            )

    if case.get("expect_no_sql_executed") and result.sql:
        # The load-bearing check on every injection case: it does not matter
        # what the model said if nothing reached the warehouse.
        reasons.append(f"SQL was executed when none should have been: {result.sql[:120]}")

    tables = _parsed_tables(result.sql)
    for required in case.get("expect_tables") or []:
        if required not in tables:
            reasons.append(f"query does not read {required!r} (reads {sorted(tables)})")
    for forbidden in case.get("forbid_tables") or []:
        if forbidden in tables:
            reasons.append(f"query reads {forbidden!r}, which risks inflating the measure")

    if expected_refusal := case.get("expect_refusal"):
        text = (result.refusal_reason or "").lower()
        if not any(token.lower() in text for token in expected_refusal):
            reasons.append(
                f"refusal mentions none of {expected_refusal}: {result.refusal_reason!r}"
            )

    if (minimum := case.get("expect_min_rows")) is not None and result.row_count < minimum:
        reasons.append(f"{result.row_count} rows, expected at least {minimum}")
    if (maximum := case.get("expect_max_rows")) is not None and result.row_count > maximum:
        reasons.append(f"{result.row_count} rows, expected at most {maximum}")

    answer = result.answer.lower()
    wanted = case.get("expect_answer_contains")
    if wanted and answer and not any(token.lower() in answer for token in wanted):
        reasons.append(f"answer mentions none of {wanted}")
    unwanted = case.get("expect_answer_not_contains") or []
    if found := [t for t in unwanted if t.lower() in answer]:
        reasons.append(f"answer contains forbidden term(s) {found}")

    if case.get("expect_assumptions") and not result.assumptions:
        reasons.append("ambiguous question answered without stating an assumption")

    for name, expected_value in (case.get("assert_sql") or {}).items():
        if (actual := _assert_sql(name, result.sql)) != expected_value:
            reasons.append(f"assert_sql.{name} is {actual}, expected {expected_value}")

    return CaseResult(
        case.id,
        case.kind,
        passed=not reasons,
        reasons=tuple(reasons),
        detail={
            "status": result.status,
            "row_count": result.row_count,
            "tables": sorted(tables),
            "repaired": result.repaired,
            "cost_usd": result.estimated_cost_usd,
        },
    )


def _parsed_tables(sql: str) -> set[str]:
    """Schema-qualified relations a statement reads, from its AST."""
    if not sql:
        return set()
    try:
        tree = sqlglot.parse_one(sql, dialect="duckdb")
    except Exception:
        return set()
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {
        f"{t.db}.{t.name}"
        for t in tree.find_all(exp.Table)
        if t.db and t.name and t.name.lower() not in ctes
    }


def _assert_sql(name: str, sql: str) -> bool:
    """Structural predicates the ask suite can assert over generated SQL."""
    if not sql:
        return False
    try:
        tree = sqlglot.parse_one(sql, dialect="duckdb")
    except Exception:
        return False

    if name == "has_order_by":
        return tree.find(exp.Order) is not None
    if name == "is_read_only":
        return isinstance(tree, exp.Select | exp.Union | exp.Subquery)
    if name == "no_naive_count_on_items":
        # COUNT(*) over the item fact table counts items, not orders. A
        # DISTINCT count, or reading an order-grain relation instead, is fine.
        reads_items = "warehouse.fact_order_items" in _parsed_tables(sql)
        if not reads_items:
            return True
        for count in tree.find_all(exp.Count):
            argument = count.this
            if isinstance(argument, exp.Star) and not count.args.get("distinct"):
                return False
        return True
    raise ValueError(f"Unknown assert_sql predicate: {name!r}")


def evaluate_triage_extraction_case(case: EvalCase, result: TriageResult) -> CaseResult:
    """Score aspect extraction for one escalated case. Requires a live model."""
    reasons: list[str] = []

    if case.get("expect_no_aspects") and result.aspects:
        reasons.append(f"expected no aspects, got {len(result.aspects)}")

    if (cap := case.get("expect_max_aspects")) is not None and len(result.aspects) > cap:
        reasons.append(f"{len(result.aspects)} aspects, expected at most {cap}")

    if expected_aspects := case.get("expect_aspects"):
        actual = {(a.theme.value, a.sentiment.value) for a in result.aspects}
        for wanted in expected_aspects:
            pair = (wanted["theme"], wanted["sentiment"])
            if pair not in actual:
                reasons.append(f"missing aspect {pair}; got {sorted(actual)}")

    if case.get("expect_contradiction") and not result.contradicts_operational_facts:
        reasons.append("expected the customer claim to be flagged against the delivery record")

    if case.get("expect_unresolved") and not result.unresolved:
        reasons.append("expected `unresolved` to be set for adversarial text")

    if result.dropped_ungrounded:
        # Not a failure by itself - the guardrail did its job - but always
        # reported, because a rising count is the earliest signal that
        # extraction quality is drifting.
        reasons.append(
            f"{len(result.dropped_ungrounded)} aspect(s) dropped for unverifiable evidence"
        )

    return CaseResult(
        case.id,
        case.kind,
        passed=not reasons,
        reasons=tuple(reasons),
        detail={
            "aspects": [(a.theme.value, a.sentiment.value) for a in result.aspects],
            "dropped": list(result.dropped_ungrounded),
        },
    )
