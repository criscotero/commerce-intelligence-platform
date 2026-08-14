"""Portuguese review-text modelling: preprocessing, labels, baseline, signals."""

from commerce_intelligence.nlp.baseline import (
    MODEL_FILENAME,
    MODEL_NAME,
    BaselineConfig,
    SentimentBaseline,
    evaluate_baseline,
    train_baseline,
)
from commerce_intelligence.nlp.dataset import (
    ReviewDataset,
    build_dataset,
    load_reviews_from_csv,
    load_reviews_from_warehouse,
)
from commerce_intelligence.nlp.experience_signals import (
    ExperienceSignal,
    ExperienceTheme,
    summarise_signals,
    tag_review,
    tag_reviews,
)
from commerce_intelligence.nlp.labels import SCHEMES, LabelScheme, Sentiment, get_scheme
from commerce_intelligence.nlp.preprocessing import preprocess

__all__ = [
    "MODEL_FILENAME",
    "MODEL_NAME",
    "SCHEMES",
    "BaselineConfig",
    "ExperienceSignal",
    "ExperienceTheme",
    "LabelScheme",
    "ReviewDataset",
    "Sentiment",
    "SentimentBaseline",
    "build_dataset",
    "evaluate_baseline",
    "get_scheme",
    "load_reviews_from_csv",
    "load_reviews_from_warehouse",
    "preprocess",
    "summarise_signals",
    "tag_review",
    "tag_reviews",
    "train_baseline",
]
