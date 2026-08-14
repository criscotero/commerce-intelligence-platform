"""Portuguese preprocessing and label mapping tests."""

from __future__ import annotations

import pytest

from commerce_intelligence.nlp.labels import (
    BINARY_DROP_NEUTRAL,
    BINARY_NEGATIVE_VS_REST,
    SCHEMES,
    THREE_CLASS,
    get_scheme,
)
from commerce_intelligence.nlp.preprocessing import (
    NEGATION_CUES,
    PORTUGUESE_STOPWORDS,
    mark_negation_scope,
    normalise,
    preprocess,
    strip_accents,
    tokenise,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("péssimo", "pessimo"),
        ("não", "nao"),
        ("atenção", "atencao"),
        ("órgão", "orgao"),
        ("PRODUTO", "PRODUTO"),
    ],
)
def test_strip_accents(raw: str, expected: str) -> None:
    assert strip_accents(raw) == expected


def test_accent_variants_collapse_to_one_feature() -> None:
    """The same word typed with and without accents must produce one token."""
    assert normalise("Péssimo produto") == normalise("pessimo produto")
    assert normalise("não recomendo") == normalise("nao recomendo")


def test_normalise_removes_punctuation_and_digits() -> None:
    assert normalise("Chegou 10 dias atrasado!!! :(") == "chegou dias atrasado"


def test_normalise_handles_empty_and_symbol_only_input() -> None:
    assert normalise("") == ""
    assert normalise("!!! ??? ...") == ""


def test_tokenise_returns_empty_list_for_blank_text() -> None:
    assert tokenise("   ") == []


# ---------------------------------------------------------------------------
# Negation
# ---------------------------------------------------------------------------
def test_negation_scope_is_marked() -> None:
    tokens = tokenise("nao recomendo este produto")
    marked = mark_negation_scope(tokens, window=3)
    assert marked == ["nao", "NEG_recomendo", "NEG_este", "NEG_produto"]


def test_negation_scope_ends_at_adversative_conjunction() -> None:
    """In 'nao gostei mas chegou rapido', the praise is outside the negation."""
    marked = mark_negation_scope(tokenise("nao gostei mas chegou rapido"), window=3)
    assert marked == ["nao", "NEG_gostei", "mas", "chegou", "rapido"]


def test_negation_changes_the_feature_representation() -> None:
    """`recomendo` and `nao recomendo` must not share a representation."""
    assert preprocess("recomendo o produto") != preprocess("nao recomendo o produto")


def test_negation_cues_survive_stopword_removal() -> None:
    """Dropping 'nao' would erase the polarity flip entirely."""
    assert "nao" in preprocess("nao gostei do produto")
    assert not NEGATION_CUES & PORTUGUESE_STOPWORDS


def test_intensifiers_are_not_stopwords() -> None:
    """'muito ruim' is stronger than 'ruim'; keep the intensifier."""
    for intensifier in ("muito", "demais", "bastante", "nunca"):
        assert intensifier not in PORTUGUESE_STOPWORDS


def test_preprocess_handles_none_and_empty() -> None:
    assert preprocess(None) == ""
    assert preprocess("") == ""
    assert preprocess("   ") == ""


def test_preprocess_is_deterministic() -> None:
    text = "Produto chegou com muito atraso, não recomendo!"
    assert preprocess(text) == preprocess(text)


def test_preprocess_removes_stopwords_but_keeps_content() -> None:
    result = preprocess("o produto e de a qualidade ruim")
    assert "produto" in result
    assert "qualidade" in result
    assert "ruim" in result
    assert " de " not in f" {result} "


# ---------------------------------------------------------------------------
# Label schemes
# ---------------------------------------------------------------------------
def test_default_three_class_mapping() -> None:
    assert THREE_CLASS.mapping == {
        1: "negative",
        2: "negative",
        3: "neutral",
        4: "positive",
        5: "positive",
    }
    assert THREE_CLASS.classes == ("negative", "neutral", "positive")


def test_binary_drop_neutral_excludes_three_star_reviews() -> None:
    assert BINARY_DROP_NEUTRAL.mapping[3] is None
    assert BINARY_DROP_NEUTRAL.classes == ("negative", "positive")


def test_binary_negative_vs_rest_keeps_every_review() -> None:
    assert all(v is not None for v in BINARY_NEGATIVE_VS_REST.mapping.values())
    assert BINARY_NEGATIVE_VS_REST.classes == ("negative", "not_negative")


def test_all_schemes_agree_that_one_and_two_stars_are_negative() -> None:
    """The 1-2 cut is shared with negative_review_rate in the SQL layer."""
    for scheme in SCHEMES.values():
        assert scheme.mapping[1] == "negative"
        assert scheme.mapping[2] == "negative"


def test_scheme_lookup_rejects_unknown_names() -> None:
    with pytest.raises(KeyError, match="Unknown label scheme"):
        get_scheme("four_class")


def test_label_frame_drops_excluded_rows(nlp_corpus) -> None:
    labelled = BINARY_DROP_NEUTRAL.label_frame(nlp_corpus)
    assert len(labelled) == len(nlp_corpus[nlp_corpus["review_score"] != 3])
    assert set(labelled["sentiment_label"]) == {"negative", "positive"}


def test_sql_and_nlp_label_mappings_agree(built_warehouse) -> None:
    """fact_reviews.sentiment_label must equal the three_class scheme exactly."""
    rows = built_warehouse.fetch_df(
        "SELECT review_score, sentiment_label FROM warehouse.fact_reviews"
    )
    for record in rows.to_dict("records"):
        expected = THREE_CLASS.mapping[int(record["review_score"])]
        assert record["sentiment_label"] == expected
