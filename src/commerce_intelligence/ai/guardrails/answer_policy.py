"""Verifying generated prose against the rows it was derived from.

The SQL guardrail makes the *numbers* trustworthy. This one addresses what can
still go wrong afterwards: a correct result set narrated with a figure that is
not in it, or narrated as a causal claim the data cannot support.

Both checks are deterministic. Neither asks a model whether the answer is
grounded, because a second model has no better access to the truth than the
first one did - it only produces a more confident-sounding wrong answer. What
makes this checkable at all is that the ground truth is right there: a small
table of numbers the answer is supposed to describe.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Numbers as they appear in prose: 1234, 1,234, 93.4, R$ 12.50, 18.8%.
# Currency symbols and percent signs are stripped so "R$ 1,234.00" and the raw
# value 1234.0 compare equal.
_NUMBER_RE = re.compile(r"-?\d[\d,]*\.?\d*")


@dataclass(frozen=True, slots=True)
class AnswerVerdict:
    """Outcome of verifying one generated answer."""

    grounded: bool
    unverifiable_figures: tuple[str, ...] = ()
    causal_language: tuple[str, ...] = ()

    @property
    def violations(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.unverifiable_figures:
            out.append(
                f"unverifiable_figures: {list(self.unverifiable_figures)} do not appear "
                "in the result set"
            )
        if self.causal_language:
            out.append(
                f"causal_language: {list(self.causal_language)} assert causation, which "
                "this observational dataset cannot support"
            )
        return tuple(out)


# Phrases that assert causation. Kept deliberately short and specific: a list
# that flags "affects" or "impacts" would fire on every legitimate sentence
# about delivery performance, and a check that fires constantly gets disabled.
_CAUSAL_PATTERNS = (
    r"\bcauses?\b",
    r"\bcaused by\b",
    r"\bcausal\b",
    r"\bleads? to\b",
    r"\bresults? in\b",
    r"\bdrives?\b",
    r"\bbecause of\b",
    r"\bdue to\b",
)
_CAUSAL_RE = re.compile("|".join(_CAUSAL_PATTERNS), re.IGNORECASE)


def _normalise(token: str) -> str | None:
    """Parse a prose number to a comparable canonical form."""
    cleaned = token.replace(",", "").strip().rstrip(".")
    if not cleaned or cleaned in {"-", "."}:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    # Round to 4 significant decimals. A model that writes 93.4% for a stored
    # 0.9342 is rounding, not fabricating, and the tolerance below handles that
    # case separately - this only canonicalises formatting.
    return f"{value:.4f}"


def _result_values(rows: list[dict[str, Any]]) -> set[str]:
    """Every numeric value in the result set, canonicalised.

    Percentage-scaled variants are included: a rate stored as 0.9342 is
    routinely and correctly written as 93.42%, and flagging that as fabrication
    would make the check useless on exactly the metrics this platform publishes.
    """
    values: set[str] = set()
    for row in rows:
        for value in row.values():
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, int | float):
                values.add(f"{float(value):.4f}")
                values.add(f"{float(value) * 100:.4f}")
                # Two-decimal rounding, which is how money and rates are written.
                values.add(f"{round(float(value), 2):.4f}")
                values.add(f"{round(float(value) * 100, 2):.4f}")
                values.add(f"{round(float(value)):.4f}")
            elif isinstance(value, str) and (normalised := _normalise(value)):
                values.add(normalised)
    return values


def verify_answer(
    answer: str,
    rows: list[dict[str, Any]],
    *,
    claimed_causal: bool = False,
) -> AnswerVerdict:
    """Check that ``answer`` only cites figures present in ``rows``.

    Small integers (0-100 without a decimal point) are exempt. They are
    overwhelmingly counts of things the answer is enumerating ("the top 5
    sellers", "3 of the 27 states") rather than data values, and flagging them
    produces a false-positive rate that would bury the real findings.

    Args:
        answer: The generated prose.
        rows: The executed result set the answer describes.
        claimed_causal: The model's own ``is_causal_claim`` flag. Trusted as a
            positive signal only - a self-reported False is still checked.
    """
    known = _result_values(rows)
    unverifiable: list[str] = []

    for token in _NUMBER_RE.findall(answer):
        normalised = _normalise(token)
        if normalised is None:
            continue
        if "." not in token and 0 <= float(normalised) <= 100:
            continue
        if normalised not in known:
            unverifiable.append(token)

    causal = tuple(dict.fromkeys(m.group(0).lower() for m in _CAUSAL_RE.finditer(answer)))
    if claimed_causal and not causal:
        # The model flagged its own answer as causal but used no phrase this
        # check recognises. Trust the model's admission over the pattern list.
        causal = ("self-reported causal claim",)

    return AnswerVerdict(
        grounded=not unverifiable and not causal,
        unverifiable_figures=tuple(dict.fromkeys(unverifiable)),
        causal_language=causal,
    )


def verify_spans(spans: list[str], source: str) -> list[str]:
    """Return the spans that do **not** appear verbatim in ``source``.

    Used by review triage. This is the cheapest useful groundedness check in the
    whole system: the model is asked to quote its evidence, and a quotation
    either is or is not in the source text. No judge, no embedding similarity,
    no threshold - a string containment test that turns "did the model make this
    up" into an assertion.

    Comparison is whitespace-normalised and case-insensitive, because a model
    reproducing Portuguese review text will reliably normalise spacing and is
    not fabricating when it does.
    """
    haystack = " ".join(source.lower().split())
    missing: list[str] = []
    for span in spans:
        needle = " ".join(span.lower().split())
        if needle and needle not in haystack:
            missing.append(span)
    return missing
