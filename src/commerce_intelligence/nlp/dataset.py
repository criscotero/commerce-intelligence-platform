"""Assembling the review-text dataset for the sentiment models."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from sklearn.model_selection import train_test_split

from commerce_intelligence.data.warehouse import Warehouse
from commerce_intelligence.nlp.labels import DEFAULT_SCHEME, LabelScheme

logger = logging.getLogger(__name__)

RANDOM_STATE = 20180901  # fixed so every reported figure is reproducible

_WAREHOUSE_SQL = """
SELECT
    review_id,
    order_id,
    review_score,
    review_comment_title,
    review_comment_message,
    delivery_delay_days,
    delivery_delay_bucket,
    is_late,
    customer_state
FROM warehouse.fact_reviews
WHERE has_comment
"""


@dataclass(frozen=True, slots=True)
class ReviewDataset:
    """A labelled train/test split of review text."""

    train: pd.DataFrame
    test: pd.DataFrame
    scheme: LabelScheme
    source: str
    text_column: str = "review_text"
    label_column: str = "sentiment_label"

    @property
    def classes(self) -> tuple[str, ...]:
        return self.scheme.classes

    def describe(self) -> str:
        counts = self.train[self.label_column].value_counts().to_dict()
        return (
            f"{self.source} [{self.scheme.name}] "
            f"train={len(self.train)} test={len(self.test)} train_distribution={counts}"
        )


def _combine_text(frame: pd.DataFrame) -> pd.Series:
    """Concatenate the review title and body.

    Titles are short and often carry the strongest polarity word ("Pessimo",
    "Otimo"), so dropping them discards signal for no benefit.
    """
    title = frame.get("review_comment_title")
    body = frame.get("review_comment_message")
    if title is None:
        return pd.Series(body).fillna("").astype(str)
    return (
        pd.Series(title).fillna("").astype(str) + " " + pd.Series(body).fillna("").astype(str)
    ).str.strip()


def load_reviews_from_csv(path: Path) -> pd.DataFrame:
    """Read a review corpus from CSV (the fixture path, and any exported extract)."""
    frame = pd.read_csv(path)
    required = {"review_score", "review_comment_message"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path}: review corpus is missing columns {sorted(missing)}")
    return frame


def load_reviews_from_warehouse(warehouse: Warehouse) -> pd.DataFrame:
    """Read commented reviews from ``warehouse.fact_reviews``."""
    return warehouse.fetch_df(_WAREHOUSE_SQL)


def build_dataset(
    frame: pd.DataFrame,
    *,
    scheme: LabelScheme | None = None,
    test_size: float = 0.25,
    source: str = "reviews",
    min_tokens: int = 1,
) -> ReviewDataset:
    """Label, filter and split a review frame.

    The split is stratified on the label so that both sides carry every class -
    on an imbalanced corpus an unstratified split can leave the test set with no
    negative examples at all, which makes recall on the class we care about
    undefined.
    """
    label_scheme = scheme or DEFAULT_SCHEME
    working = frame.copy()
    working["review_text"] = _combine_text(working)
    token_counts = working["review_text"].map(lambda text: len(str(text).split()))
    working = working[token_counts >= min_tokens]
    labelled = label_scheme.label_frame(working)

    if labelled.empty:
        raise ValueError("No labelled reviews remain after filtering; check the corpus and scheme")

    counts = labelled["sentiment_label"].value_counts()
    stratify = labelled["sentiment_label"] if counts.min() >= 2 else None
    if stratify is None:
        logger.warning(
            "A class has fewer than 2 examples; falling back to an unstratified split. "
            "Per-class metrics from this run are not trustworthy."
        )

    train, test = train_test_split(
        labelled,
        test_size=test_size,
        random_state=RANDOM_STATE,
        stratify=stratify,
        shuffle=True,
    )
    dataset = ReviewDataset(
        train=train.reset_index(drop=True),
        test=test.reset_index(drop=True),
        scheme=label_scheme,
        source=source,
    )
    logger.info("Dataset: %s", dataset.describe())
    return dataset
