"""Invariants the AI layer holds regardless of what it is asked.

Written as executable predicates rather than prose so they can be asserted in
tests, and so `docs/security.md` can point at code instead of at a promise.

The organising principle: every one of these is enforced somewhere a language
model cannot reach. None of them depends on a prompt saying the right thing.
"""

from __future__ import annotations

from dataclasses import dataclass

# Schemas that hold data no generated query may read.
#
#   raw     - unvalidated source rows. Data quality has not run on them yet, so
#             a published number sourced here would bypass the contract gate
#             that the rest of the platform depends on.
#   quality - assertion results. These are facts about the platform, not about
#             the business, and exposing them through an analytical question
#             surface invites metrics about the metrics.
BLOCKED_SCHEMAS = frozenset({"raw", "quality"})

READABLE_SCHEMAS = frozenset({"staging", "warehouse", "marts"})


@dataclass(frozen=True, slots=True)
class Boundary:
    """One security invariant and where it is enforced."""

    name: str
    statement: str
    enforced_in: str


_BOUNDARIES = (
    Boundary(
        name="read_only_execution",
        statement="Generated SQL can only ever read. No DDL or DML reaches the warehouse.",
        enforced_in="ai.guardrails.sql_policy.validate_sql (AST node-type check)",
    ),
    Boundary(
        name="retrieval_scoped_tables",
        statement=(
            "Generated SQL may only reference relations that retrieval returned for "
            "that specific question - not every relation in the warehouse."
        ),
        enforced_in="ai.guardrails.sql_policy.validate_sql (allowlist from RetrievalResult)",
    ),
    Boundary(
        name="no_filesystem_access",
        statement=(
            "Table functions that read the local filesystem (read_csv, read_parquet, "
            "pg_read_file) cannot be called."
        ),
        enforced_in="ai.guardrails.sql_policy._FORBIDDEN_FUNCTIONS",
    ),
    Boundary(
        name="bounded_result_size",
        statement="Every executed query carries a LIMIT imposed as an AST node.",
        enforced_in="ai.guardrails.sql_policy.enforce_limit",
    ),
    Boundary(
        name="bounded_iteration",
        statement=(
            "The ask workflow makes at most three model calls per request: author, "
            "one repair, synthesise. There is no loop that a model can extend."
        ),
        enforced_in="ai.workflows.ask (configs/app.yml -> ask.max_repair_attempts)",
    ),
    Boundary(
        name="no_secret_in_output",
        statement=(
            "The provider API key is a SecretStr, is never rendered into a prompt, "
            "and is never logged."
        ),
        enforced_in="ai.config.AISettings + ai.observability.logging.JsonFormatter",
    ),
    Boundary(
        name="no_user_content_in_logs",
        statement=(
            "Questions and review text are logged as lengths, not values. Retrieved "
            "document ids are logged in full - they are repository content."
        ),
        enforced_in="ai.observability.logging.JsonFormatter (configs/app.yml redact list)",
    ),
    Boundary(
        name="grounded_figures",
        statement=(
            "Numbers in a generated answer are checked against the executed result "
            "set; unverifiable ones fail the answer."
        ),
        enforced_in="ai.guardrails.answer_policy.verify_answer",
    ),
    Boundary(
        name="grounded_spans",
        statement=(
            "Evidence quoted from a review must appear verbatim in that review, or "
            "the extracted aspect is discarded."
        ),
        enforced_in="ai.guardrails.answer_policy.verify_spans",
    ),
)


def describe_boundaries() -> tuple[Boundary, ...]:
    """The enforced invariants.

    Surfaced at ``GET /ai/boundaries`` and rendered into `docs/security.md`, so
    the documented list and the enforced list cannot drift apart.
    """
    return _BOUNDARIES


def is_read_only_relation(relation: str) -> bool:
    """Whether ``relation`` sits in a schema a generated query may read."""
    schema, _, table = relation.partition(".")
    return bool(table) and schema.lower() in READABLE_SCHEMAS
