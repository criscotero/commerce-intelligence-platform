"""Dissatisfaction-signal tagger tests.

The behaviours worth protecting are the honest ones: praise must not be filed as
a delivery complaint, disagreement between text and delivery data must reduce
confidence rather than be resolved silently, and outputs must stay labelled as
predictions.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.nlp.experience_signals import (
    ExperienceTheme,
    summarise_signals,
    tag_review,
    tag_reviews,
)

pytestmark = pytest.mark.unit


def test_delivery_complaint_is_tagged_logistics() -> None:
    signal = tag_review("O pedido atrasou muito, a entrega demorou semanas", review_score=1)
    assert signal.primary_theme is ExperienceTheme.LOGISTICS
    assert signal.text_evidence


def test_broken_product_is_tagged_product_quality() -> None:
    signal = tag_review("Produto veio quebrado e com defeito", review_score=1)
    assert signal.primary_theme is ExperienceTheme.PRODUCT_QUALITY


def test_unresponsive_seller_is_tagged_seller_service() -> None:
    signal = tag_review("O vendedor nao responde, atendimento pessimo", review_score=1)
    assert signal.primary_theme is ExperienceTheme.SELLER_SERVICE


def test_praise_mentioning_delivery_is_not_a_logistics_complaint() -> None:
    """The failure this gate exists for: 'chegou antes do prazo' is a compliment."""
    signal = tag_review("Entrega super rapida, chegou antes do prazo. Recomendo!", review_score=5)
    assert signal.primary_theme is ExperienceTheme.NONE
    assert signal.confidence == "none"
    assert not signal.is_dissatisfaction_context


def test_five_star_review_never_receives_a_dissatisfaction_theme() -> None:
    for text in (
        "Chegou rapidinho, produto perfeito",
        "Vendedor atencioso, entrega no prazo",
        "Qualidade excelente do material",
    ):
        assert tag_review(text, review_score=5).primary_theme is ExperienceTheme.NONE


def test_equal_evidence_is_reported_as_ambiguous_not_forced() -> None:
    signal = tag_review("Produto quebrado e a entrega atrasou", review_score=1)
    assert signal.primary_theme is ExperienceTheme.AMBIGUOUS
    assert signal.confidence == "weak"


def test_delivery_data_corroborates_a_delay_complaint() -> None:
    signal = tag_review(
        "Atrasou demais, a entrega nao chegou no prazo",
        review_score=1,
        is_late=True,
        delivery_delay_days=11,
    )
    assert signal.primary_theme is ExperienceTheme.LOGISTICS
    assert signal.is_corroborated
    assert any("past the promised date" in e for e in signal.operational_evidence)


def test_complaint_contradicted_by_delivery_data_is_downgraded() -> None:
    """Customer says late, the record says on time: keep the signal, drop confidence."""
    signal = tag_review(
        "A entrega atrasou muito", review_score=1, is_late=False, delivery_delay_days=-4
    )
    assert signal.primary_theme is ExperienceTheme.LOGISTICS
    assert signal.confidence == "weak"
    assert any("met its promised date" in e for e in signal.operational_evidence)


def test_operational_evidence_alone_can_only_suggest_logistics() -> None:
    """No text, but a materially late delivery."""
    signal = tag_review(None, review_score=1, is_late=True, delivery_delay_days=9)
    assert signal.primary_theme is ExperienceTheme.LOGISTICS
    assert signal.confidence == "weak", "operational-only evidence must never be strong"
    assert not signal.has_text


def test_no_text_and_no_problem_yields_no_signal() -> None:
    signal = tag_review(None, review_score=5)
    assert signal.primary_theme is ExperienceTheme.NONE
    assert signal.confidence == "none"


def test_high_freight_ratio_is_recorded_as_operational_evidence() -> None:
    signal = tag_review(
        "Frete muito caro para esse produto", review_score=2, freight_to_order_ratio=0.62
    )
    assert any("freight is" in e for e in signal.operational_evidence)


def test_marginally_late_delivery_is_not_treated_as_material() -> None:
    """One day late with no complaint text should not manufacture a logistics signal."""
    signal = tag_review(None, review_score=3, is_late=True, delivery_delay_days=1)
    assert signal.primary_theme is ExperienceTheme.NONE


def test_tag_reviews_prefixes_every_output_column(nlp_corpus) -> None:
    """Column names must make clear these are model outputs, not customer statements."""
    tagged = tag_reviews(nlp_corpus)
    added = set(tagged.columns) - set(nlp_corpus.columns)
    assert added
    assert all(column.startswith("predicted_") for column in added)


def test_tagger_recovers_the_hand_labelled_themes(nlp_corpus) -> None:
    """Agreement on the dissatisfied subset, where the tagger is meant to fire.

    The threshold is modest on purpose: this is a documented heuristic, and
    asserting a high number here would misrepresent what a lexicon can do.
    """
    tagged = tag_reviews(nlp_corpus)
    dissatisfied = tagged[tagged["review_score"] <= 2]
    themed = dissatisfied[dissatisfied["experience_theme"] != "mixed"]
    agreement = (themed["experience_theme"] == themed["predicted_experience_theme"]).mean()
    assert agreement >= 0.70, f"agreement dropped to {agreement:.2f}"


def test_positive_reviews_are_left_untagged(nlp_corpus) -> None:
    tagged = tag_reviews(nlp_corpus)
    positives = tagged[tagged["review_score"] >= 4]
    assert (positives["predicted_experience_theme"] == "none").all()


def test_summary_counts_and_shares(nlp_corpus) -> None:
    tagged = tag_reviews(nlp_corpus)
    summary = summarise_signals(
        tagged["predicted_experience_theme"].tolist(),
        tagged["predicted_theme_confidence"].tolist(),
    )
    assert summary.total == len(nlp_corpus)
    assert sum(summary.counts.values()) == len(nlp_corpus)
    assert 0.0 <= summary.share("logistics") <= 1.0


def test_tag_reviews_requires_a_text_column() -> None:
    import pandas as pd

    with pytest.raises(ValueError, match="review_text"):
        tag_reviews(pd.DataFrame({"review_score": [1]}))
