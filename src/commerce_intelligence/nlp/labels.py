"""Star-rating to sentiment-label mappings.

The mapping from a 1-5 star rating to a sentiment class is a **modelling
assumption**, not a fact about the data (ADR-0005). Olist collected a rating and
an optional free-text comment; it never collected a sentiment label. Every
number the sentiment model reports is conditional on the mapping chosen here.

Three schemes are provided so the assumption can be tested rather than asserted:

``three_class``
    1-2 negative, 3 neutral, 4-5 positive. The default and the one materialised
    in ``warehouse.fact_reviews.sentiment_label``, so the SQL and NLP layers
    agree by construction.

``binary_drop_neutral``
    1-2 negative, 4-5 positive, 3-star reviews discarded. Usually reports the
    highest headline scores, because the hardest class has been removed. Quoting
    its accuracy next to a three-class model's is a category error.

``binary_negative_vs_rest``
    1-2 negative, 3-5 not-negative. The framing that matches the actual
    operational question - "which customers are unhappy enough to act on" - and
    the one whose recall on the negative class is worth optimising.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

import pandas as pd


class Sentiment(StrEnum):
    """Sentiment classes used across the platform."""

    NEGATIVE = "negative"
    NEUTRAL = "neutral"
    POSITIVE = "positive"
    NOT_NEGATIVE = "not_negative"


@dataclass(frozen=True, slots=True)
class LabelScheme:
    """A named mapping from review score to sentiment label."""

    name: str
    description: str
    mapping: dict[int, str | None]

    @property
    def classes(self) -> tuple[str, ...]:
        """Class labels in a fixed order, so confusion matrices are comparable."""
        ordering = [
            Sentiment.NEGATIVE.value,
            Sentiment.NEUTRAL.value,
            Sentiment.NOT_NEGATIVE.value,
            Sentiment.POSITIVE.value,
        ]
        present = {v for v in self.mapping.values() if v is not None}
        return tuple(label for label in ordering if label in present)

    def apply(self, scores: Iterable[int]) -> list[str | None]:
        """Map scores to labels. ``None`` means "excluded by this scheme"."""
        return [self.mapping.get(int(score)) for score in scores]

    def label_frame(self, frame: pd.DataFrame, score_column: str = "review_score") -> pd.DataFrame:
        """Attach a ``sentiment_label`` column and drop rows the scheme excludes."""
        labelled = frame.copy()
        labelled["sentiment_label"] = labelled[score_column].map(self.mapping)
        return labelled[labelled["sentiment_label"].notna()].reset_index(drop=True)


THREE_CLASS = LabelScheme(
    name="three_class",
    description="1-2 negative, 3 neutral, 4-5 positive. Default; matches fact_reviews.",
    mapping={
        1: Sentiment.NEGATIVE.value,
        2: Sentiment.NEGATIVE.value,
        3: Sentiment.NEUTRAL.value,
        4: Sentiment.POSITIVE.value,
        5: Sentiment.POSITIVE.value,
    },
)

BINARY_DROP_NEUTRAL = LabelScheme(
    name="binary_drop_neutral",
    description="1-2 negative, 4-5 positive, 3-star reviews discarded.",
    mapping={
        1: Sentiment.NEGATIVE.value,
        2: Sentiment.NEGATIVE.value,
        3: None,
        4: Sentiment.POSITIVE.value,
        5: Sentiment.POSITIVE.value,
    },
)

BINARY_NEGATIVE_VS_REST = LabelScheme(
    name="binary_negative_vs_rest",
    description="1-2 negative, 3-5 not negative. Matches the operational question.",
    mapping={
        1: Sentiment.NEGATIVE.value,
        2: Sentiment.NEGATIVE.value,
        3: Sentiment.NOT_NEGATIVE.value,
        4: Sentiment.NOT_NEGATIVE.value,
        5: Sentiment.NOT_NEGATIVE.value,
    },
)

SCHEMES: dict[str, LabelScheme] = {
    scheme.name: scheme for scheme in (THREE_CLASS, BINARY_DROP_NEUTRAL, BINARY_NEGATIVE_VS_REST)
}

DEFAULT_SCHEME = THREE_CLASS


def get_scheme(name: str | None) -> LabelScheme:
    """Look up a label scheme by name."""
    if name is None:
        return DEFAULT_SCHEME
    try:
        return SCHEMES[name]
    except KeyError as exc:
        raise KeyError(f"Unknown label scheme {name!r}. Available: {sorted(SCHEMES)}") from exc
