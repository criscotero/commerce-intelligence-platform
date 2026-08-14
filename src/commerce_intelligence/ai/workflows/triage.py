"""Review triage: a deterministic router in front of an LLM.

The platform already has two cheap classifiers over review text - a lexicon
tagger that assigns a dissatisfaction theme with a confidence, and a TF-IDF
sentiment baseline. Both run locally, at zero marginal cost, over every review.
Between them they resolve most of the corpus.

What they structurally cannot do is separate *aspects*. "Produto otimo, entrega
pessima" praises one thing and condemns another; a single-label tagger can only
call that `ambiguous`, which is exactly what it does, and the roadmap has named
aspect-level sentiment as the missing capability since before any of this
existed. That gap is what the model call fills - and it is the only thing it is
asked to do.

So the routing rule is not "send reviews to the LLM". It is:

    the deterministic path answers everything it can answer,
    and the model sees only what it could not.

:func:`should_escalate` is a pure function of the two cheap classifiers'
outputs. It makes the cost of this system knowable *before* it is paid: run it
over a corpus, count the True results, multiply by the per-call cost. No API key
required, which is what `commerce ai triage-rate` does.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any

from commerce_intelligence.ai.config import AppConfig, get_app_config
from commerce_intelligence.ai.exceptions import OutputValidationError, ProviderError
from commerce_intelligence.ai.guardrails.answer_policy import verify_spans
from commerce_intelligence.ai.llm.client import LLMClient, build_client
from commerce_intelligence.ai.llm.models import new_request_id
from commerce_intelligence.ai.llm.schemas import ReviewAnalysis, ReviewAspect
from commerce_intelligence.ai.observability.events import record_workflow
from commerce_intelligence.ai.prompts import load
from commerce_intelligence.ai.security.validation import sanitise_review_text
from commerce_intelligence.nlp.experience_signals import ExperienceSignal, tag_review

logger = logging.getLogger(__name__)

WORKFLOW = "triage"


@dataclass(frozen=True, slots=True)
class TriageDecision:
    """The router's verdict, and why.

    ``reason`` is carried through to the result because an escalation rate
    without a breakdown is a number nobody can act on: "we escalate 15%" invites
    a shrug, while "we escalate 15%, of which four fifths are multi-theme
    reviews" points at the next thing to build.
    """

    escalate: bool
    reason: str
    tagger_confidence: str
    baseline_confidence: float | None


def should_escalate(
    signal: ExperienceSignal,
    *,
    baseline_confidence: float | None = None,
    config: AppConfig | None = None,
) -> TriageDecision:
    """Decide whether one review needs a model call. Pure, cheap, testable.

    A review escalates when the deterministic path is uncertain, which means
    either of:

      * the tagger's confidence is in the configured escalation set - `ambiguous`
        means it found competing themes it cannot rank, `weak` means it is
        relying on operational facts rather than on what the customer wrote;
      * the sentiment baseline's top-class probability is below the floor.

    Everything else is answered by code and never billed.
    """
    policy = (config or get_app_config()).triage

    if signal.confidence in policy.escalate_confidences:
        return TriageDecision(
            escalate=True,
            reason=f"tagger confidence is {signal.confidence!r}",
            tagger_confidence=signal.confidence,
            baseline_confidence=baseline_confidence,
        )

    if baseline_confidence is not None and baseline_confidence < policy.min_baseline_confidence:
        return TriageDecision(
            escalate=True,
            reason=(
                f"baseline confidence {baseline_confidence:.2f} is below "
                f"{policy.min_baseline_confidence:.2f}"
            ),
            tagger_confidence=signal.confidence,
            baseline_confidence=baseline_confidence,
        )

    # A review with no text is not ambiguous, it is empty. Escalating it would
    # spend a call to be told there is nothing there.
    if not signal.has_text:
        return TriageDecision(
            escalate=False,
            reason="no review text",
            tagger_confidence=signal.confidence,
            baseline_confidence=baseline_confidence,
        )

    # An unhappy customer whose complaint the lexicon has no words for.
    #
    # The tagger reports `none` here - not because the review is fine, but
    # because none of its Portuguese stems matched. Combined with a
    # dissatisfaction context (a low score, or a complaint cue), that is the
    # highest-value escalation available: a customer is unhappy, and the cheap
    # path cannot say what about. Vocabulary the lexicon does not cover is
    # exactly what a language model is for.
    #
    # This branch was added because the golden set caught its absence. The
    # original rule escalated only on `ambiguous`/`weak`, which silently sent
    # every complaint phrased outside the lexicon down the "resolved locally"
    # path with a theme of `none`.
    if signal.is_dissatisfaction_context and signal.confidence == "none":
        return TriageDecision(
            escalate=True,
            reason="dissatisfied review with no lexicon match",
            tagger_confidence=signal.confidence,
            baseline_confidence=baseline_confidence,
        )

    return TriageDecision(
        escalate=False,
        reason=f"tagger resolved it with {signal.confidence!r} confidence",
        tagger_confidence=signal.confidence,
        baseline_confidence=baseline_confidence,
    )


@dataclass(frozen=True, slots=True)
class TriageResult:
    """One review's triage outcome."""

    review_id: str
    decision: TriageDecision

    # Always present: the deterministic tagger's answer. Retained even when the
    # model runs, so the two can be compared - which is what the golden set
    # measures, and what would surface the model quietly disagreeing with the
    # cheap path on cases the cheap path had right.
    tagger_theme: str = ""
    tagger_evidence: tuple[str, ...] = ()

    # Present only when escalated and successful.
    aspects: tuple[ReviewAspect, ...] = ()
    overall_sentiment: str | None = None
    contradicts_operational_facts: bool = False
    unresolved: str | None = None

    # Aspects the model produced whose evidence span was not found verbatim in
    # the source text, and which were therefore discarded. Counted, because a
    # rising number here is the earliest available signal that extraction
    # quality is drifting.
    dropped_ungrounded: tuple[str, ...] = field(default_factory=tuple)

    degraded: bool = False
    error: str | None = None
    estimated_cost_usd: float | None = None
    latency_ms: float = 0.0

    @property
    def escalated(self) -> bool:
        return self.decision.escalate


class TriageWorkflow:
    """Routes reviews, and extracts aspects from the ones that need it."""

    def __init__(
        self,
        *,
        client: LLMClient | None = None,
        config: AppConfig | None = None,
    ) -> None:
        self._client = client or build_client()
        self._config = config or get_app_config()

    async def run_one(
        self,
        *,
        review_id: str,
        text: str | None,
        review_score: int | None = None,
        delivery_delay_days: float | None = None,
        is_late: bool | None = None,
        freight_to_order_ratio: float | None = None,
        baseline_confidence: float | None = None,
    ) -> TriageResult:
        """Triage one review.

        The deterministic tagger runs first, always. Its output is both the
        routing input and the fallback answer, so a provider outage degrades
        this workflow to exactly the behaviour the platform had before the model
        was added - which is a real answer, not an error.
        """
        started = time.perf_counter()
        signal = tag_review(
            text,
            review_score=review_score,
            delivery_delay_days=delivery_delay_days,
            is_late=is_late,
            freight_to_order_ratio=freight_to_order_ratio,
        )
        decision = should_escalate(
            signal, baseline_confidence=baseline_confidence, config=self._config
        )
        base = TriageResult(
            review_id=review_id,
            decision=decision,
            tagger_theme=signal.primary_theme.value,
            tagger_evidence=signal.text_evidence,
        )

        if not decision.escalate:
            return self._finish(base, started, escalated=False)

        cleaned = sanitise_review_text(text or "")
        try:
            analysis, cost = await self._extract(review_id, cleaned, review_score, signal)
        except (ProviderError, OutputValidationError) as exc:
            logger.warning(
                "review extraction failed; falling back to the tagger",
                extra={"review_id": review_id, "error_type": type(exc).__name__},
            )
            return self._finish(
                replace(base, degraded=True, error=type(exc).__name__), started, escalated=True
            )

        kept, dropped = self._verify_spans(analysis, cleaned)
        return self._finish(
            replace(
                base,
                aspects=tuple(kept),
                overall_sentiment=analysis.overall_sentiment.value,
                contradicts_operational_facts=analysis.contradicts_operational_facts,
                unresolved=analysis.unresolved,
                dropped_ungrounded=tuple(dropped),
                estimated_cost_usd=cost,
            ),
            started,
            escalated=True,
        )

    async def run_batch(self, reviews: list[dict[str, Any]]) -> list[TriageResult]:
        """Triage many reviews with bounded concurrency.

        The bound is the point. A corpus run over 40,977 reviews must not become
        40,977 concurrent requests - that is how a batch job earns a rate-limit
        ban and a surprise bill. `max_concurrency` from `configs/app.yml` caps
        in-flight calls; the semaphore wraps the whole `run_one` rather than
        just the HTTP call so that non-escalated reviews, which do no I/O at
        all, are not counted against the budget.
        """
        semaphore = asyncio.Semaphore(self._config.triage.max_concurrency)

        async def bounded(review: dict[str, Any]) -> TriageResult:
            async with semaphore:
                return await self.run_one(**review)

        return await asyncio.gather(*(bounded(r) for r in reviews))

    async def _extract(
        self,
        review_id: str,
        text: str,
        review_score: int | None,
        signal: ExperienceSignal,
    ) -> tuple[ReviewAnalysis, float | None]:
        template = load("triage/review_extraction.v1")
        request = template.build_request(
            request_id=new_request_id(),
            metadata={"workflow": WORKFLOW, "review_id": review_id},
            review_text=text,
            review_score=str(review_score) if review_score is not None else "unknown",
            operational_facts=(
                "; ".join(signal.operational_evidence) or "no delivery anomalies recorded"
            ),
            tagger_themes=(
                ", ".join(f"{k}={v}" for k, v in signal.theme_scores.items() if v) or "none matched"
            ),
        )
        response = await self._client.generate(request)
        return response.parsed_as(ReviewAnalysis), response.estimated_cost_usd

    def _verify_spans(
        self, analysis: ReviewAnalysis, source: str
    ) -> tuple[list[ReviewAspect], list[str]]:
        """Drop aspects whose evidence is not verbatim in the source.

        The cheapest real groundedness check available anywhere in this system.
        The model is asked to quote; a quotation either appears in the text or it
        does not; string containment settles it. No judge, no embedding
        similarity, no threshold to tune - and an aspect that fails it is
        discarded rather than surfaced with a warning, because a fabricated
        quotation is not a lower-confidence finding, it is not a finding.
        """
        missing = set(verify_spans([a.evidence_pt for a in analysis.aspects], source))
        kept = [a for a in analysis.aspects if a.evidence_pt not in missing]
        return kept, sorted(missing)

    def _finish(self, result: TriageResult, started: float, *, escalated: bool) -> TriageResult:
        latency_ms = (time.perf_counter() - started) * 1000
        record_workflow(
            request_id=result.review_id,
            workflow=WORKFLOW,
            outcome="escalated" if escalated else "resolved_locally",
            latency_ms=latency_ms,
            degraded=result.degraded,
            detail={
                "tagger_theme": result.tagger_theme,
                "aspect_count": len(result.aspects),
                "dropped_ungrounded": len(result.dropped_ungrounded),
            },
        )
        return replace(result, latency_ms=latency_ms)


def escalation_rate(decisions: list[TriageDecision]) -> dict[str, Any]:
    """Summarise a corpus's routing outcome. No API calls involved.

    This is the function behind the cost claim for the whole triage design: it
    reports what share of a real corpus would reach the model, broken down by
    why, so a threshold change can be priced before it ships.
    """
    total = len(decisions)
    escalated = [d for d in decisions if d.escalate]
    by_reason: dict[str, int] = {}
    for decision in escalated:
        # Bucket by cause, not by the formatted message, so the numeric variants
        # of the baseline reason collapse into one row.
        if "no lexicon match" in decision.reason:
            key = "unmatched_complaint"
        elif "tagger" in decision.reason:
            key = "tagger_uncertain"
        else:
            key = "baseline_uncertain"
        by_reason[key] = by_reason.get(key, 0) + 1

    return {
        "reviews": total,
        "escalated": len(escalated),
        "escalation_rate": round(len(escalated) / total, 4) if total else 0.0,
        "resolved_locally": total - len(escalated),
        "by_reason": by_reason,
    }
