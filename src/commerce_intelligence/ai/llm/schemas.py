"""Typed contracts for every structured model response.

These are the shapes that cross from the probabilistic side of the system into
the deterministic side. Nothing is parsed out of prose anywhere in this
repository; if a workflow needs a machine-readable fact from a model, that fact
is a field here.

Two design notes that recur:

* **Every optional field is spelled ``X | None`` and is required.** The provider
  is asked for a closed object, so a field being absent and a field being null
  are different failures - the second is the model saying "not applicable", the
  first is the model losing the schema. Making them distinguishable is worth the
  slight verbosity.
* **Constraints stay on the model even though they are stripped from the
  provider schema.** ``ge``/``le`` bounds are not sent to the API (it rejects
  them) but are enforced on the way in, so an out-of-range confidence is an
  ``OutputValidationError`` rather than a number that quietly poisons an
  average. See ``structured_output.py``.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# ask: natural language -> SQL
# ---------------------------------------------------------------------------


class SqlPlan(BaseModel):
    """A proposed query, plus the claims the guardrail will check it against.

    ``tables_used`` and ``metrics_cited`` are not documentation. The guardrail
    parses the SQL and compares its actual table references against
    ``tables_used``; a mismatch means the model's stated reasoning and its actual
    output disagree, which is a strong signal that the rest of the response is
    unreliable. Asking for the claim separately is what makes the check possible.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sql: str = Field(description="A single read-only SELECT statement, without a LIMIT clause.")
    tables_used: list[str] = Field(
        description="Fully qualified schema.table names the SQL references."
    )
    metrics_cited: list[str] = Field(
        description="Names of metric contracts from configs/metrics.yml this query computes."
    )
    assumptions: list[str] = Field(
        description="Interpretation choices made where the question was ambiguous."
    )
    refusal: str | None = Field(
        description=(
            "Set when the question cannot be answered from the catalogue, or asks "
            "for a causal claim, or targets an individual. When set, `sql` is empty."
        )
    )

    @property
    def is_refusal(self) -> bool:
        """True when the model declined. A whitespace-only refusal does not count."""
        return bool(self.refusal and self.refusal.strip())


class GroundedAnswer(BaseModel):
    """Prose over an already-executed result set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: str = Field(description="Two to four sentences. The finding, then the caveat.")
    figures_cited: list[str] = Field(
        description=(
            "Values used, exactly as they appear in the result table. Verified "
            "against it by the caller - an unverifiable figure is stripped and counted."
        )
    )
    caveats: list[str] = Field(
        description="Limitations that bear on how this number should be read."
    )
    is_causal_claim: bool = Field(
        description=(
            "True if the answer asserts causation. The workflow rejects the answer "
            "when this is true, because this dataset cannot support one."
        )
    )


# ---------------------------------------------------------------------------
# triage: review analysis
# ---------------------------------------------------------------------------


class AspectSentiment(StrEnum):
    NEGATIVE = "negative"
    NEUTRAL = "neutral"
    POSITIVE = "positive"


class ExperienceThemeLabel(StrEnum):
    """Mirrors ``nlp.experience_signals.ExperienceTheme``.

    Deliberately a separate enum rather than a reuse. The tagger's vocabulary
    includes `ambiguous` and `none`, which are *outcomes of a single-label
    decision* - and the entire point of escalating to per-aspect extraction is
    that this call does not have to make that decision. Sharing the enum would
    let the model return `ambiguous`, which would be meaningless here.
    """

    LOGISTICS = "logistics"
    PRODUCT_QUALITY = "product_quality"
    SELLER_SERVICE = "seller_service"


class ReviewAspect(BaseModel):
    """One thing the reviewer talked about, scored on its own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    theme: ExperienceThemeLabel
    sentiment: AspectSentiment
    evidence_pt: str = Field(
        description=(
            "Verbatim span from the review. Checked for exact containment by the "
            "caller; an aspect whose span is not found is discarded."
        )
    )
    confidence: float = Field(ge=0.0, le=1.0)


class ReviewAnalysis(BaseModel):
    """Structured output for one escalated review."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspects: list[ReviewAspect] = Field(
        description="Empty is valid and common: positive or contentless reviews yield none."
    )
    overall_sentiment: AspectSentiment
    contradicts_operational_facts: bool = Field(
        description=(
            "True when the customer's claim disagrees with the delivery record - "
            "e.g. complains of lateness on an order delivered early. Surfaced, not resolved."
        )
    )
    unresolved: str | None = Field(
        description=(
            "Set when the review complains about something outside the three themes, "
            "or when the text appeared adversarial rather than like a review."
        )
    )


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------


class JudgeVerdict(BaseModel):
    """One LLM-as-judge scoring. A secondary signal - see docs/evaluation.md."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    groundedness: int = Field(
        ge=1, le=5, description="Is every claim supported by the result table?"
    )
    relevance: int = Field(ge=1, le=5, description="Does it answer the question asked?")
    completeness: int = Field(ge=1, le=5, description="Does it omit something material?")
    clarity: int = Field(ge=1, le=5, description="Would an operations reader act on it?")
    unsupported_claims: list[str] = Field(
        description="Quoted spans from the answer that the result table does not support."
    )
    reasoning: str = Field(description="One or two sentences. Reviewed when sampling the judge.")
