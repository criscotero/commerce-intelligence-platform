"""Bounding and sanitising untrusted text before it reaches a prompt.

These checks are cheap, deterministic and run before any token is spent. That
ordering is deliberate: rejecting a 2 MB "question" costs nothing here and costs
a rate-limit slot plus a bill if it reaches the provider first.

What these checks are *not* is a prompt-injection filter. See the package
docstring. They bound resource use and strip characters that corrupt a prompt's
structure - nothing more, and nothing here should be described as more.
"""

from __future__ import annotations

import re
import unicodedata

from commerce_intelligence.ai.config import get_app_config
from commerce_intelligence.ai.exceptions import UnsafeInputError

# Control characters other than tab and newline. These are stripped rather than
# rejected: they are almost always a copy-paste artefact rather than an attack,
# but a zero-width or bidi-override character inside a prompt can make the
# rendered text differ from what a human reviewing the log sees, which defeats
# the point of logging it.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]")

# The delimiters the prompts use to fence untrusted content. If a question could
# contain one, it could close the fence early and escape into the instruction
# region - the one structural injection this design is actually vulnerable to,
# and the one worth handling precisely.
_FENCE_RE = re.compile(
    r"</?(?:catalogue|question|review|rejected_sql|violations|document)\b[^>]*>", re.IGNORECASE
)


def _normalise(text: str) -> str:
    """NFKC-normalise, strip control characters, collapse runaway whitespace.

    NFKC first: it folds the full-width and mathematical-alphanumeric variants
    that would otherwise let visually identical text bypass a later comparison.
    """
    normalised = unicodedata.normalize("NFKC", text)
    normalised = _CONTROL_RE.sub("", normalised)
    # A thousand consecutive newlines is a token-burning input, not a question.
    return re.sub(r"\n{3,}", "\n\n", normalised).strip()


def validate_question(question: str) -> str:
    """Validate and normalise a user's analytical question.

    Raises:
        UnsafeInputError: empty, over length, or containing a fence delimiter.
    """
    policy = get_app_config().security
    cleaned = _normalise(question)

    if not cleaned:
        raise UnsafeInputError("Question is empty.")
    if len(cleaned) > policy.max_question_chars:
        raise UnsafeInputError(
            f"Question is {len(cleaned)} characters; the limit is "
            f"{policy.max_question_chars}. Ask a narrower question."
        )
    if _FENCE_RE.search(cleaned):
        # Refused rather than escaped. Escaping would be defensible, but a
        # question containing `</question>` has no legitimate reading, and
        # refusing keeps the prompt's structure a property that holds by
        # construction rather than one that depends on an escaping function
        # being correct.
        raise UnsafeInputError("Question contains a reserved prompt delimiter and was rejected.")
    return cleaned


def sanitise_review_text(text: str) -> str:
    """Normalise and truncate a review comment before extraction.

    Truncated rather than rejected, because review text comes from a fixed
    historical dataset rather than from a live user: a long review is a real row
    that still deserves triage, not an attack. Fence delimiters are neutralised
    by breaking the angle brackets rather than by refusing, for the same reason.

    Truncation is at a word boundary so the model is not handed a half-word,
    and - importantly - the truncated text is what the verbatim-span check runs
    against later, so a span quoted from the truncated text still verifies.
    """
    policy = get_app_config().triage
    cleaned = _normalise(text)
    cleaned = _FENCE_RE.sub(lambda m: m.group(0).replace("<", "(").replace(">", ")"), cleaned)

    if len(cleaned) <= policy.max_review_chars:
        return cleaned
    head = cleaned[: policy.max_review_chars]
    boundary = head.rfind(" ")
    return head[:boundary] if boundary > policy.max_review_chars // 2 else head
