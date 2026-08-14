"""Separating *what* a dissatisfied customer is dissatisfied about.

Generic sentiment classification answers "is this customer unhappy". The
operationally useful question is "unhappy about what" - a late carrier, a broken
product, or a seller who never replied - because those three findings go to
three different teams.

WHAT THIS MODULE IS
    A transparent lexicon-and-rules tagger over Portuguese review text, combined
    with the operational facts already known about the order (was it late, by
    how much, how heavy was the freight). Every output is a *predicted signal*
    with the evidence that produced it attached.

WHAT THIS MODULE IS NOT
    It is not a causal attribution. A customer writing "atrasou" while their
    order was in fact on time is telling us something about their expectation,
    not about the carrier. The tagger reports co-occurring evidence and marks
    disagreement between text and operational facts as `ambiguous` rather than
    resolving it. Nothing here should be reported as "the reason the customer
    was unhappy"; the correct phrasing is "signals associated with this review".

WHY A LEXICON FIRST
    There are no ground-truth theme labels in the Olist dataset. A supervised
    model would need labels this project does not have. The lexicon is
    inspectable, cheap to correct when it is wrong, and - importantly - it is
    the weak-supervision source that a later supervised model can be trained
    against once its output has been spot-checked by a human. That progression
    is on the roadmap; pretending to have a learned model today would not be.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

import pandas as pd

from commerce_intelligence.nlp.preprocessing import mark_negation_scope, normalise


class ExperienceTheme(StrEnum):
    """Dissatisfaction themes the tagger can signal."""

    LOGISTICS = "logistics"
    PRODUCT_QUALITY = "product_quality"
    SELLER_SERVICE = "seller_service"
    AMBIGUOUS = "ambiguous"
    NONE = "none"


# Accent-free, lowercase stems, matched against `normalise()`d text so that
# "péssimo" and "pessimo" both hit. Multi-word phrases are matched as substrings.
#
# Stems must not be prefixes of one another. "atras" already covers "atrasou",
# "atrasado" and "atraso"; listing all three counted a single complaint three
# times and let one theme out-vote another purely through morphology. The
# margin rule in `tag_review` depends on these counts meaning "distinct pieces
# of evidence", so redundant stems are a correctness problem, not tidiness.
THEME_LEXICON: Mapping[ExperienceTheme, tuple[str, ...]] = {
    ExperienceTheme.LOGISTICS: (
        "atras",
        "demor",
        "prazo",
        "entreg",
        "correio",
        "transportadora",
        "envio",
        "extravi",
        "rastrei",
        "nao chegou",
        "nunca chegou",
        "nao recebi",
        "frete",
    ),
    ExperienceTheme.PRODUCT_QUALITY: (
        "quebr",
        "defeito",
        "danific",
        "estrag",
        "rasg",
        "risc",
        "qualidade",
        "material",
        "falsific",
        "diferente do",
        "nao funciona",
        "parou de funcionar",
        "veio errado",
        "faltando",
        "mal embalad",
        "amass",
        "acabamento",
    ),
    ExperienceTheme.SELLER_SERVICE: (
        "vendedor",
        "loja",
        "atendimento",
        "respost",
        "respond",
        "contato",
        "suporte",
        "reembolso",
        "troca",
        "devoluc",
        "cancel",
        "nota fiscal",
        "descaso",
        "ignor",
    ),
}

# Cues that the customer is complaining at all. Split by form because negation
# is handled differently for each: a single stem inside a negation scope is not
# a complaint ("sem problemas" is praise), whereas a phrase cue carries its own
# negation ("nao recomendo").
DISSATISFACTION_PHRASE_CUES: tuple[str, ...] = (
    "nao recomendo",
    "nao gostei",
    "nao vale",
)
DISSATISFACTION_STEM_CUES: tuple[str, ...] = (
    "pessim",
    "horrivel",
    "ruim",
    "pior",
    "decepcion",
    "insatisfeit",
    "raiva",
    "absurd",
    "lamentavel",
    "arrependi",
    "problema",
    "reclam",
    "defeito",
)


@dataclass(frozen=True, slots=True)
class ExperienceSignal:
    """A predicted dissatisfaction signal for one review."""

    primary_theme: ExperienceTheme
    theme_scores: dict[str, int]
    text_evidence: tuple[str, ...]
    operational_evidence: tuple[str, ...]
    has_text: bool
    is_dissatisfaction_context: bool
    confidence: str  # "none" | "weak" | "moderate" | "corroborated"

    @property
    def is_corroborated(self) -> bool:
        """True when text evidence and operational facts point the same way."""
        return self.confidence == "corroborated"


def _matched_terms(text: str, terms: Iterable[str]) -> list[str]:
    return [term for term in terms if term in text]


def matched_dissatisfaction_cues(text: str | None) -> list[str]:
    """Complaint cues in ``text``, ignoring any that sit inside a negation.

    "Sem problemas" and "nao tive problema" both contain the stem ``problema``
    and both mean the opposite of a complaint. Matching cue stems against the
    negation-marked token stream instead of the raw text removes that entire
    class of false positives; phrase cues, which embed their own negation, are
    matched against the raw text.
    """
    normalised = normalise(text or "")
    if not normalised:
        return []
    marked = mark_negation_scope(normalised.split())
    open_tokens = " ".join(token for token in marked if not token.startswith("NEG_"))
    return [
        *_matched_terms(normalised, DISSATISFACTION_PHRASE_CUES),
        *_matched_terms(open_tokens, DISSATISFACTION_STEM_CUES),
    ]


def score_text(
    text: str | None,
) -> tuple[dict[ExperienceTheme, int], dict[ExperienceTheme, list[str]]]:
    """Count lexicon hits per theme and record which terms matched."""
    normalised = normalise(text or "")
    scores: dict[ExperienceTheme, int] = {}
    evidence: dict[ExperienceTheme, list[str]] = {}
    for theme, terms in THEME_LEXICON.items():
        hits = _matched_terms(normalised, terms)
        scores[theme] = len(hits)
        evidence[theme] = hits
    return scores, evidence


def tag_review(
    text: str | None,
    *,
    review_score: int | None = None,
    delivery_delay_days: float | None = None,
    is_late: bool | None = None,
    freight_to_order_ratio: float | None = None,
    late_threshold_days: int = 3,
    high_freight_ratio: float = 0.30,
    satisfied_score_threshold: int = 4,
    decisive_margin: int = 2,
) -> ExperienceSignal:
    """Produce a predicted dissatisfaction signal for one review.

    Resolution rules, in order:

    0. **No dissatisfaction context -> ``none``, before any lexicon is
       consulted.** The themes describe what someone is unhappy *about*, so they
       must not fire on a happy review. "Entrega super rapida, chegou antes do
       prazo" contains three logistics terms and is a compliment; a tagger that
       files it under logistics dissatisfaction manufactures a delivery problem
       out of praise. A review is treated as a dissatisfaction context when it
       carries a complaint cue, scores below ``satisfied_score_threshold``, or
       has no score at all (unknown, so the text decides).
    1. Text evidence for exactly one theme -> that theme.
    2. Text evidence for several themes, the leader ahead by at least
       ``decisive_margin`` distinct terms -> the leader.
    3. Text evidence for several themes without a decisive leader ->
       ``ambiguous``. "Produto quebrado e a entrega atrasou" names two genuinely
       different failures and no amount of counting resolves which one drove the
       rating. Reporting that honestly is more useful than forcing a winner,
       and it is the bucket the brief calls "ambiguous/mixed reasons".
    4. No usable text but the order was materially late -> ``logistics``, marked
       as operational-only evidence and never as a customer statement.

    Confidence is ``corroborated`` only when the text says "late" *and* the
    delivery data agrees. A review complaining about delay on a punctual order
    is downgraded, not silently accepted.
    """
    normalised = normalise(text or "")
    has_text = bool(normalised)
    scores, evidence = score_text(text)
    dissatisfaction_hits = matched_dissatisfaction_cues(text)
    is_dissatisfaction_context = bool(dissatisfaction_hits) or (
        review_score is None or review_score < satisfied_score_threshold
    )

    operational: list[str] = []
    materially_late = bool(is_late) and (
        delivery_delay_days is None or delivery_delay_days >= late_threshold_days
    )
    if materially_late:
        delay = "unknown" if delivery_delay_days is None else f"{delivery_delay_days:g}"
        operational.append(f"delivered {delay} day(s) past the promised date")
    if freight_to_order_ratio is not None and freight_to_order_ratio >= high_freight_ratio:
        operational.append(f"freight is {freight_to_order_ratio:.0%} of order value")

    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0].value))
    best_theme, best_score = ranked[0]
    runner_up_score = ranked[1][1] if len(ranked) > 1 else 0

    if not is_dissatisfaction_context:
        return ExperienceSignal(
            primary_theme=ExperienceTheme.NONE,
            theme_scores={t.value: s for t, s in scores.items()},
            text_evidence=(),
            operational_evidence=tuple(operational),
            has_text=has_text,
            is_dissatisfaction_context=False,
            confidence="none",
        )

    if best_score == 0:
        # No lexical evidence. Operational facts alone can only ever suggest
        # logistics, and only for a customer who is actually dissatisfied.
        if materially_late:
            theme = ExperienceTheme.LOGISTICS
            confidence = "weak"
        else:
            theme = ExperienceTheme.NONE
            confidence = "none"
        text_evidence: tuple[str, ...] = tuple(dissatisfaction_hits)
    elif runner_up_score > 0 and (best_score - runner_up_score) < decisive_margin:
        theme = ExperienceTheme.AMBIGUOUS
        confidence = "weak"
        text_evidence = tuple(term for hits in evidence.values() for term in hits)
    else:
        theme = best_theme
        text_evidence = tuple(evidence[best_theme])
        corroborated = theme is ExperienceTheme.LOGISTICS and materially_late
        confidence = "corroborated" if corroborated else "moderate"
        if theme is ExperienceTheme.LOGISTICS and is_late is False:
            # The customer says late; the delivery record says on time. Keep the
            # signal, drop the confidence, and let a human look at it.
            confidence = "weak"
            operational.append("delivery record shows the order met its promised date")

    return ExperienceSignal(
        primary_theme=theme,
        theme_scores={t.value: s for t, s in scores.items()},
        text_evidence=text_evidence,
        operational_evidence=tuple(operational),
        has_text=has_text,
        is_dissatisfaction_context=is_dissatisfaction_context,
        confidence=confidence,
    )


@dataclass
class SignalSummary:
    """Aggregate view of predicted signals across a review population."""

    counts: dict[str, int] = field(default_factory=dict)
    corroborated: dict[str, int] = field(default_factory=dict)
    total: int = 0

    def share(self, theme: str) -> float:
        return self.counts.get(theme, 0) / self.total if self.total else 0.0


def tag_reviews(frame: pd.DataFrame) -> pd.DataFrame:
    """Tag a frame of reviews, returning the input with signal columns appended.

    Expected columns: ``review_comment_message`` (or ``review_text``) and,
    optionally, ``review_score``, ``is_late``, ``delivery_delay_days``.
    Column names are prefixed ``predicted_`` so no consumer can mistake them for
    something the customer stated.
    """
    text_column = "review_text" if "review_text" in frame.columns else "review_comment_message"
    if text_column not in frame.columns:
        raise ValueError("tag_reviews needs a 'review_text' or 'review_comment_message' column")

    signals = [
        tag_review(
            row[text_column],
            review_score=_optional_int(row.get("review_score")),
            delivery_delay_days=_optional_float(row.get("delivery_delay_days")),
            is_late=_optional_bool(row.get("is_late")),
            freight_to_order_ratio=_optional_float(row.get("freight_to_order_ratio")),
        )
        for _, row in frame.iterrows()
    ]

    tagged = frame.copy()
    tagged["predicted_experience_theme"] = [s.primary_theme.value for s in signals]
    tagged["predicted_theme_confidence"] = [s.confidence for s in signals]
    tagged["predicted_text_evidence"] = [", ".join(s.text_evidence) for s in signals]
    tagged["predicted_operational_evidence"] = ["; ".join(s.operational_evidence) for s in signals]
    tagged["predicted_is_dissatisfaction_context"] = [s.is_dissatisfaction_context for s in signals]
    return tagged


def summarise_signals(themes: Sequence[str], confidences: Sequence[str]) -> SignalSummary:
    """Count predicted themes and how many were corroborated by delivery data."""
    summary = SignalSummary(total=len(themes))
    for theme, confidence in zip(themes, confidences, strict=True):
        summary.counts[theme] = summary.counts.get(theme, 0) + 1
        if confidence == "corroborated":
            summary.corroborated[theme] = summary.corroborated.get(theme, 0) + 1
    return summary


def _optional_int(value: object) -> int | None:
    if value is None or (isinstance(value, float) and value != value):
        return None
    try:
        parsed: int = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None
    return parsed


def _optional_float(value: object) -> float | None:
    if value is None or (isinstance(value, float) and value != value):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _optional_bool(value: object) -> bool | None:
    if value is None or (isinstance(value, float) and value != value):
        return None
    if isinstance(value, str):
        return value.strip().lower() in {"true", "t", "1", "yes"}
    return bool(value)
