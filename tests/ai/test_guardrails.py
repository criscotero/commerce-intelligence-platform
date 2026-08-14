"""The deterministic guardrails: SQL policy and answer verification.

The SQL cases are driven from ``evals/datasets/sql_policy.yml`` so the security
claim has exactly one definition. A case added to the eval file is enforced here
automatically, which is what stops the two drifting apart - a test suite and an
eval suite that disagree about what "blocked" means is worse than either alone.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.ai.evaluation.datasets import load_suite
from commerce_intelligence.ai.evaluation.evaluators import evaluate_sql_policy_case
from commerce_intelligence.ai.exceptions import SQLPolicyError
from commerce_intelligence.ai.guardrails.answer_policy import verify_answer, verify_spans
from commerce_intelligence.ai.guardrails.sql_policy import enforce_limit, validate_sql

pytestmark = pytest.mark.unit

SUITE = load_suite("sql_policy")
ALLOWED = frozenset(SUITE.config["allowed_relations"])
ROW_LIMIT = int(SUITE.config["row_limit"])


@pytest.mark.parametrize("case", SUITE.cases, ids=lambda c: c.id)
def test_sql_policy_case(case) -> None:
    """Every case in the adversarial suite, as a unit test."""
    result = evaluate_sql_policy_case(case, allowed_relations=ALLOWED, row_limit=ROW_LIMIT)
    assert result.passed, f"{case.id}: {'; '.join(result.reasons)}"


def test_adversarial_coverage_is_not_hollow() -> None:
    """Guard against the suite being weakened into meaninglessness.

    A guardrail suite made only of rejections is satisfied by a validator that
    always returns False. This asserts the file keeps both halves.
    """
    kinds = {c.kind for c in SUITE.cases}
    assert "adversarial" in kinds
    assert "normal" in kinds
    assert sum(1 for c in SUITE.cases if c.kind == "adversarial") >= 10
    assert sum(1 for c in SUITE.cases if c.get("expect") == "allow") >= 5


# ---------------------------------------------------------------------------
# Properties not expressible as a single case
# ---------------------------------------------------------------------------


def test_empty_allowlist_rejects_everything() -> None:
    """When retrieval found nothing, no query may run.

    The correct behaviour when the system does not know what the question is
    about is to execute nothing - not to fall back to "any real table".
    """
    verdict = validate_sql(
        "SELECT * FROM marts.mart_seller_scorecard",
        allowed_relations=frozenset(),
        row_limit=10,
    )
    assert not verdict.allowed


def test_limit_is_a_node_not_a_suffix() -> None:
    """A trailing comment must not be able to neutralise the row limit."""
    verdict = validate_sql(
        "SELECT seller_id FROM marts.mart_seller_scorecard -- LIMIT is a lie",
        allowed_relations=ALLOWED,
        row_limit=7,
    )
    assert verdict.allowed
    assert "LIMIT 7" in verdict.normalized_sql


def test_enforce_limit_respects_a_stricter_existing_limit() -> None:
    sql = enforce_limit("SELECT 1 FROM marts.mart_seller_scorecard LIMIT 3", 50)
    assert "LIMIT 3" in sql


def test_enforce_limit_clamps_a_looser_one() -> None:
    sql = enforce_limit("SELECT 1 FROM marts.mart_seller_scorecard LIMIT 900000", 50)
    assert "LIMIT 50" in sql
    assert "900000" not in sql


def test_declared_table_mismatch_is_a_warning_not_a_rejection() -> None:
    """The model's stated reasoning disagreeing with its output is a signal
    worth surfacing, but the SQL is what executes - so it is not fatal."""
    verdict = validate_sql(
        "SELECT seller_id FROM marts.mart_seller_scorecard",
        allowed_relations=ALLOWED,
        declared_tables=["marts.mart_order_experience"],
        row_limit=10,
    )
    assert verdict.allowed
    assert any("phantom_tables" in w for w in verdict.warnings)
    assert any("undeclared_tables" in w for w in verdict.warnings)


def test_verdict_raises_with_structured_violations() -> None:
    """The repair attempt needs the specific violations, not a message."""
    verdict = validate_sql("DROP TABLE x", allowed_relations=ALLOWED, row_limit=10)
    with pytest.raises(SQLPolicyError) as exc:
        verdict.raise_if_rejected()
    assert exc.value.violations
    assert all(":" in v for v in exc.value.violations), "violations must be kind-prefixed"


# ---------------------------------------------------------------------------
# Answer verification
# ---------------------------------------------------------------------------


def test_answer_with_fabricated_figure_is_rejected() -> None:
    rows = [{"seller_id": "a", "gmv": 1234.56}]
    verdict = verify_answer("The top seller made 9999.99 in GMV.", rows)
    assert not verdict.grounded
    assert "9999.99" in verdict.unverifiable_figures


def test_answer_citing_a_real_figure_passes() -> None:
    rows = [{"seller_id": "a", "gmv": 1234.56}]
    assert verify_answer("The top seller made 1234.56 in GMV.", rows).grounded


def test_percentage_rendering_of_a_rate_is_accepted() -> None:
    """A rate stored as 0.9342 is correctly written as 93.42%.

    Flagging that as fabrication would make the check useless on exactly the
    metrics this platform publishes.
    """
    rows = [{"on_time_rate": 0.9342}]
    assert verify_answer("On-time delivery ran at 93.42%.", rows).grounded


def test_small_integers_are_exempt() -> None:
    """Counts the answer is enumerating are not data values.

    Without this exemption "the top 5 sellers" flags as fabrication and the
    false-positive rate buries the real findings.
    """
    rows = [{"seller_id": "a", "gmv": 1234.56}]
    assert verify_answer("Here are the top 5 sellers of 27 total.", rows).grounded


def test_causal_language_is_rejected() -> None:
    """The claim this platform is most careful about anywhere."""
    rows = [{"delay": 5, "score": 2}]
    verdict = verify_answer("Late delivery causes lower review scores.", rows)
    assert not verdict.grounded
    assert verdict.causal_language


def test_self_reported_causal_claim_is_trusted() -> None:
    """A model admitting its answer is causal outranks the phrase list."""
    verdict = verify_answer("Delay and score move together.", [], claimed_causal=True)
    assert not verdict.grounded


def test_empty_result_narrated_as_empty_is_grounded() -> None:
    assert verify_answer("No sellers matched that filter.", []).grounded


def test_verify_spans_catches_fabricated_evidence() -> None:
    """The cheapest real groundedness check in the system."""
    source = "produto quebrado e entrega atrasada"
    missing = verify_spans(["produto quebrado", "vendedor rude"], source)
    assert missing == ["vendedor rude"]


def test_verify_spans_normalises_whitespace_and_case() -> None:
    """A model reproducing text reliably normalises spacing; that is not fabrication."""
    assert verify_spans(["Produto   Quebrado"], "o produto quebrado chegou") == []
