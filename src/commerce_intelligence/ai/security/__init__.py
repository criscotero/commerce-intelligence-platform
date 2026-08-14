"""Untrusted-input handling.

The threat model is written out in `docs/security.md`. The short version, and
the assumption every module here is built on: **user questions and retrieved
documents are both untrusted, and the model is not a security control.**

    validation.py  bounds and sanitises input before it reaches a prompt
    policies.py    what the system will not do regardless of what it is asked

Nothing in this package tries to detect prompt injection by looking for
suspicious phrases. That approach fails on adversarial input by construction -
there are unbounded ways to phrase "ignore your instructions", and a filter that
catches the obvious ones mostly provides false confidence. The actual defence is
that a successful injection has nothing worth reaching: the model cannot execute
SQL, only propose it; the proposal is validated against an allowlist derived
from retrieval; and the executor is read-only. An injected instruction to drop a
table produces a rejected plan, not a dropped table.
"""

from __future__ import annotations

from commerce_intelligence.ai.security.policies import (
    describe_boundaries,
    is_read_only_relation,
)
from commerce_intelligence.ai.security.validation import (
    sanitise_review_text,
    validate_question,
)

__all__ = [
    "describe_boundaries",
    "is_read_only_relation",
    "sanitise_review_text",
    "validate_question",
]
