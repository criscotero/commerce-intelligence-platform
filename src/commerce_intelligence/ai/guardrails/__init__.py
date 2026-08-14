"""Deterministic policy enforcement over model output.

The premise of this package is that an LLM cannot be trusted to enforce a
security policy, no matter how the prompt is worded - so nothing here reads the
prompt or asks the model anything. Every check is code, operating on parsed
structure, and every check would still hold if the model were actively hostile.

    sql_policy.py    parses generated SQL into an AST and rejects anything the
                     execution policy does not permit
    answer_policy.py verifies that generated prose only cites figures that
                     appear in the executed result set

Both return structured violations rather than booleans, because those violations
are handed back to the model on the single repair attempt and "your query was
invalid" is not actionable.
"""

from __future__ import annotations

from commerce_intelligence.ai.guardrails.answer_policy import verify_answer
from commerce_intelligence.ai.guardrails.sql_policy import (
    SqlVerdict,
    enforce_limit,
    validate_sql,
)

__all__ = ["SqlVerdict", "enforce_limit", "validate_sql", "verify_answer"]
