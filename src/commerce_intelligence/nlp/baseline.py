"""TF-IDF + Logistic Regression sentiment baseline for Portuguese review text.

This is deliberately the *first* model, not a placeholder for a better one. A
linear model over character- and word-level TF-IDF features is strong on short
product reviews, trains in under a second, produces inspectable coefficients,
and sets the number any transformer must beat to justify its cost (ADR-0005).

Character n-grams are included alongside word n-grams because Brazilian review
text is full of misspellings, agglutinations and elongations ("naaao",
"produtoo", "chegoou"). Character features degrade gracefully where word
features miss entirely.

`class_weight="balanced"` is on by default: the corpus is dominated by positive
reviews and the operationally useful class is the negative one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import FunctionTransformer

from commerce_intelligence.evaluation.classification import (
    EvaluationResult,
    evaluate_classification,
    majority_class_baseline,
)
from commerce_intelligence.nlp.dataset import RANDOM_STATE, ReviewDataset
from commerce_intelligence.nlp.preprocessing import preprocess

logger = logging.getLogger(__name__)

MODEL_NAME = "tfidf_logreg"
MODEL_FILENAME = "sentiment_tfidf_logreg.joblib"


def _preprocess_series(values: Any) -> list[str]:
    """Vectorised preprocessing, defined at module level so joblib can pickle it."""
    return [preprocess(str(v) if v is not None else "") for v in np.asarray(values).ravel()]


@dataclass(frozen=True, slots=True)
class BaselineConfig:
    """Hyperparameters of the baseline. Small and explicit rather than searched."""

    word_ngram_range: tuple[int, int] = (1, 2)
    char_ngram_range: tuple[int, int] = (3, 5)
    min_df: int = 1
    max_features: int | None = 50_000
    use_char_ngrams: bool = True
    C: float = 4.0
    class_weight: str | None = "balanced"
    max_iter: int = 2000


@dataclass
class SentimentBaseline:
    """A trained sentiment classifier plus the metadata needed to interpret it."""

    pipeline: Pipeline
    classes: tuple[str, ...]
    label_scheme: str
    config: BaselineConfig
    training_rows: int

    def predict(self, texts: list[str]) -> list[str]:
        return [str(label) for label in self.pipeline.predict(texts)]

    def predict_proba(self, texts: list[str]) -> pd.DataFrame:
        """Class probabilities as a dataframe with named columns."""
        probabilities = self.pipeline.predict_proba(texts)
        return pd.DataFrame(probabilities, columns=list(self.pipeline.classes_))

    def top_features(self, class_label: str, n: int = 15) -> list[tuple[str, float]]:
        """Highest-weighted features for a class.

        Inspectability is the main practical advantage of the linear baseline:
        if the top features for "negative" are delivery words, that is a finding
        about the corpus, not just about the model.
        """
        vectoriser = self.pipeline.named_steps["featureunion"]
        classifier = self.pipeline.named_steps["logisticregression"]
        names = np.asarray(vectoriser.get_feature_names_out())
        classes = list(classifier.classes_)
        if class_label not in classes:
            raise KeyError(f"Unknown class {class_label!r}; model knows {classes}")
        coefficients = classifier.coef_
        row = 0 if coefficients.shape[0] == 1 else classes.index(class_label)
        weights = coefficients[row]
        if coefficients.shape[0] == 1 and classes.index(class_label) == 0:
            weights = -weights
        top = np.argsort(weights)[::-1][:n]
        return [(str(names[i]), float(weights[i])) for i in top]

    def save(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / MODEL_FILENAME
        joblib.dump(
            {
                "pipeline": self.pipeline,
                "classes": self.classes,
                "label_scheme": self.label_scheme,
                "config": self.config,
                "training_rows": self.training_rows,
            },
            path,
        )
        logger.info("Saved sentiment baseline to %s", path)
        return path

    @classmethod
    def load(cls, path: Path) -> SentimentBaseline:
        payload = joblib.load(path)
        return cls(
            pipeline=payload["pipeline"],
            classes=tuple(payload["classes"]),
            label_scheme=payload["label_scheme"],
            config=payload["config"],
            training_rows=payload["training_rows"],
        )


def build_pipeline(config: BaselineConfig | None = None) -> Pipeline:
    """Assemble the untrained TF-IDF + logistic regression pipeline."""
    from sklearn.pipeline import FeatureUnion

    cfg = config or BaselineConfig()
    word_features = TfidfVectorizer(
        analyzer="word",
        ngram_range=cfg.word_ngram_range,
        min_df=cfg.min_df,
        max_features=cfg.max_features,
        sublinear_tf=True,
    )
    blocks: list[tuple[str, Any]] = [("word", word_features)]
    if cfg.use_char_ngrams:
        blocks.append(
            (
                "char",
                TfidfVectorizer(
                    analyzer="char_wb",
                    ngram_range=cfg.char_ngram_range,
                    min_df=cfg.min_df,
                    max_features=cfg.max_features,
                    sublinear_tf=True,
                ),
            )
        )

    return make_pipeline(
        # Preprocessing lives inside the pipeline so that train and inference
        # cannot diverge - the single most common source of silent NLP bugs.
        FunctionTransformer(_preprocess_series, validate=False),
        FeatureUnion(blocks),
        LogisticRegression(
            C=cfg.C,
            class_weight=cfg.class_weight,
            max_iter=cfg.max_iter,
            random_state=RANDOM_STATE,
        ),
    )


def train_baseline(
    dataset: ReviewDataset,
    config: BaselineConfig | None = None,
) -> SentimentBaseline:
    """Fit the baseline on the training split."""
    cfg = config or BaselineConfig()
    pipeline = build_pipeline(cfg)
    texts = dataset.train[dataset.text_column].tolist()
    labels = dataset.train[dataset.label_column].tolist()
    pipeline.fit(texts, labels)
    logger.info("Trained %s on %s rows, %s classes", MODEL_NAME, len(texts), len(set(labels)))
    return SentimentBaseline(
        pipeline=pipeline,
        classes=dataset.classes,
        label_scheme=dataset.scheme.name,
        config=cfg,
        training_rows=len(texts),
    )


def evaluate_baseline(
    model: SentimentBaseline,
    dataset: ReviewDataset,
) -> tuple[EvaluationResult, EvaluationResult]:
    """Evaluate the model and the majority-class reference on the held-out split.

    Both are returned together, always. A model result without its trivial
    baseline is not interpretable on an imbalanced corpus.
    """
    y_true = dataset.test[dataset.label_column].tolist()
    y_pred = model.predict(dataset.test[dataset.text_column].tolist())

    result = evaluate_classification(
        y_true,
        y_pred,
        labels=list(dataset.classes),
        model_name=MODEL_NAME,
        dataset=dataset.source,
        label_scheme=dataset.scheme.name,
        notes=[
            "Held-out split, stratified by label.",
            f"Trained on {model.training_rows} rows.",
            "Predicted sentiment is a model output, not a customer-stated reason.",
        ],
    )
    reference = majority_class_baseline(
        y_true,
        labels=list(dataset.classes),
        dataset=dataset.source,
        label_scheme=dataset.scheme.name,
    )
    logger.info("Baseline: %s", result.headline())
    logger.info("Reference: %s", reference.headline())
    return result, reference
