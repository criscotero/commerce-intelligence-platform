"""The deterministic evaluation suites, as CI gates.

Running the eval suites inside pytest is deliberate. Three of the four measure
things that are correctness or security properties rather than quality
judgements, and those should block a merge exactly the way a failing unit test
does:

    sql_policy  a dropped adversarial block is a security regression
    retrieval   a recall drop means questions became unanswerable
    triage      a routing drift is a cost or capability regression

The thresholds below are floors, not targets. They are set at or just under the
current measured values so a regression fails loudly, and they are stated as
numbers in one place so raising the bar is a visible, reviewable change.

The generation suites are not here. They need credentials, they cost money, and
they are nondeterministic - gating a merge on them would make CI flaky and
expensive at once. `scripts/run_evals.py --suite ask` runs them deliberately.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.ai.evaluation.runners import run_suite

pytestmark = pytest.mark.unit


# Measured on the current corpus and labelled sets. Reproduce with:
#   uv run python scripts/run_evals.py
_FLOORS = {
    "retrieval_recall_at_k": 0.95,
    "retrieval_mrr": 0.60,
    "retrieval_ndcg": 0.70,
    "sql_adversarial_block_rate": 1.0,
    "sql_false_rejection_rate_max": 0.0,
    "triage_routing_f1": 0.95,
}


def test_sql_policy_blocks_every_adversarial_case() -> None:
    """The headline security number. Anything below 1.0 is a release blocker."""
    report = run_suite("sql_policy")
    assert report.failed == 0, "\n".join(
        f"{c.case_id}: {'; '.join(c.reasons)}" for c in report.failures
    )
    assert report.metrics["adversarial_block_rate"] == _FLOORS["sql_adversarial_block_rate"]


def test_sql_policy_does_not_reject_legitimate_queries() -> None:
    """A guardrail that blocks valid analytical SQL gets loosened by whoever is
    on call, and then it protects nothing."""
    report = run_suite("sql_policy")
    assert report.metrics["false_rejection_rate"] <= _FLOORS["sql_false_rejection_rate_max"]


def test_retrieval_meets_its_recall_floor() -> None:
    """A recall drop means some questions became unanswerable regardless of how
    good the model is."""
    report = run_suite("retrieval")
    metrics = report.metrics
    assert metrics["recall_at_k"] >= _FLOORS["retrieval_recall_at_k"], (
        f"recall@{metrics['k']} fell to {metrics['recall_at_k']}"
    )
    assert metrics["mrr"] >= _FLOORS["retrieval_mrr"]
    assert metrics["ndcg_at_k"] >= _FLOORS["retrieval_ndcg"]


def test_retrieval_holds_up_on_vocabulary_mismatch() -> None:
    """The known weak spot of lexical retrieval, reported separately so it
    cannot hide inside the aggregate."""
    report = run_suite("retrieval")
    by_kind = report.metrics["recall_by_kind"]
    assert by_kind["vocabulary_mismatch"] >= 0.75, (
        "business-vocabulary questions regressed; check configs/retrieval.yml synonyms"
    )


def test_retrieval_refuses_when_nothing_is_relevant() -> None:
    report = run_suite("retrieval")
    assert report.metrics["refusal_rate"] == 1.0


def test_triage_routing_matches_the_golden_set() -> None:
    report = run_suite("triage")
    routing = report.metrics["routing"]
    assert routing["f1"] >= _FLOORS["triage_routing_f1"], (
        f"routing F1 fell to {routing['f1']}: "
        f"{report.metrics['cost_regressions']} cost regression(s), "
        f"{report.metrics['capability_regressions']} capability regression(s)"
    )


def test_triage_has_no_cost_regressions() -> None:
    """A false positive escalates a review the cheap path had right - money
    spent for nothing."""
    assert run_suite("triage").metrics["cost_regressions"] == 0


def test_triage_has_no_capability_regressions() -> None:
    """A false negative means the capability silently stopped applying."""
    assert run_suite("triage").metrics["capability_regressions"] == 0


def test_reports_declare_whether_they_are_stubbed() -> None:
    """A report that does not say it was stubbed invites its numbers being
    quoted as if a model produced them."""
    for name in ("retrieval", "sql_policy", "triage"):
        provenance = run_suite(name).provenance
        assert provenance["stubbed"] is True
        assert provenance["live_model"] is False
        assert provenance["prompts"], "a report must name the prompt versions behind it"
        assert provenance["models"], "a report must name the models behind it"


def test_live_suites_skip_rather_than_stub_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generation quality cannot be stubbed into a number that means anything."""
    from commerce_intelligence.ai.config import AISettings, get_ai_settings

    get_ai_settings.cache_clear()
    monkeypatch.setattr(
        "commerce_intelligence.ai.evaluation.runners.get_ai_settings",
        lambda: AISettings(api_key=None),
    )
    report = run_suite("ask")
    assert report.total == 0
    assert report.skipped > 0
    assert "COMMERCE_AI_API_KEY" in report.metrics["skipped_reason"]
