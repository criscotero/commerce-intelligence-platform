"""Retrieval: corpus generation, tokenisation, ranking, the floor, and expansion."""

from __future__ import annotations

import pytest

from commerce_intelligence.ai.config import get_retrieval_config
from commerce_intelligence.ai.exceptions import NoRelevantContextError
from commerce_intelligence.ai.retrieval.indexing import build_index, tokenize
from commerce_intelligence.ai.retrieval.ingestion import catalogue_relations
from commerce_intelligence.ai.retrieval.query_expansion import expand, explain
from commerce_intelligence.ai.retrieval.retriever import CatalogueRetriever

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Corpus generation
# ---------------------------------------------------------------------------


def test_corpus_is_generated_from_every_sql_model(catalogue) -> None:
    """The corpus must cover the schema, or retrieval has blind spots that no
    amount of prompt work can fix."""
    from commerce_intelligence.data.sql_models import discover_models

    model_docs = {d.name for d in catalogue if d.kind == "model"}
    assert model_docs == {m.relation for m in discover_models()}


def test_corpus_covers_every_metric_contract(catalogue) -> None:
    from commerce_intelligence.services.metrics import get_metric_registry

    metric_docs = {d.name for d in catalogue if d.kind == "metric"}
    assert metric_docs == set(get_metric_registry().names)


def test_model_documents_carry_grain(catalogue) -> None:
    """Grain is the single fact that prevents the fan-out defect.

    A model document without it would let the model aggregate an item-grain
    table as though it were order-grain, which is the defect this warehouse was
    built to avoid.
    """
    for document in catalogue:
        if document.kind == "model":
            assert "Grain:" in document.body, f"{document.doc_id} has no grain"


def test_model_documents_list_columns(catalogue) -> None:
    """Columns are parsed from the SELECT, not read from a live database."""
    scorecard = next(d for d in catalogue if d.doc_id == "model:marts.mart_seller_scorecard")
    assert "seller_id" in scorecard.body
    assert "Columns:" in scorecard.body


def test_metric_documents_carry_limitations(catalogue) -> None:
    """The caveats are the reason a metric contract beats a column comment, and
    they are reproduced into the generated answer."""
    gmv = next(d for d in catalogue if d.doc_id == "metric:gmv")
    assert "Limitations:" in gmv.body
    assert "revenue" in gmv.body.lower()


def test_join_grain_guide_is_present(catalogue) -> None:
    guide = next(d for d in catalogue if d.doc_id == "guide:join-grain")
    assert "fact_payments" in guide.body
    assert "mart_order_experience" in guide.body


def test_catalogue_relations_exclude_forbidden_schemas() -> None:
    """Nothing in the corpus may authorise reading raw or quality data."""
    for relation in catalogue_relations():
        assert not relation.startswith(("raw.", "quality."))


# ---------------------------------------------------------------------------
# Tokenisation
# ---------------------------------------------------------------------------


def test_identifiers_index_whole_and_split() -> None:
    """`mart_order_experience` must match a question saying "order experience".

    Keeping only the whole identifier means natural language never matches;
    keeping only the parts means an exact mention loses its precision.
    """
    tokens = tokenize("mart_order_experience")
    assert "mart_order_experience" in tokens
    assert {"mart", "order", "experience"} <= set(tokens)


def test_stopwords_are_dropped_in_both_languages() -> None:
    tokens = set(tokenize("what are the most of the orders and quais sao os pedidos"))
    assert not ({"what", "are", "the", "of", "and", "quais", "sao", "os"} & tokens)
    assert "orders" in tokens
    assert "pedidos" in tokens


def test_sql_keywords_are_stripped_from_body_text() -> None:
    """Without this, the SQL in the example documents dominates term statistics
    and every question retrieves every example."""
    assert "select" not in tokenize("SELECT seller_id FROM t", strip_sql=True)
    assert "seller_id" in tokenize("SELECT seller_id FROM t", strip_sql=True)


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def test_search_is_deterministic(catalogue) -> None:
    """Evaluation numbers must be reproducible run to run."""
    index = build_index(catalogue)
    first = [d.doc_id for d, _ in index.search("seller gmv", limit=10)]
    second = [d.doc_id for d, _ in index.search("seller gmv", limit=10)]
    assert first == second


def test_exact_metric_name_outranks_incidental_mentions(catalogue) -> None:
    """Field boosting is the reason this index is hand-rolled."""
    index = build_index(catalogue)
    ranked = [d.doc_id for d, _ in index.search("negative_review_rate", limit=5)]
    assert ranked[0] == "metric:negative_review_rate"


def test_empty_query_returns_nothing(catalogue) -> None:
    assert build_index(catalogue).search("   ", limit=5) == []


# ---------------------------------------------------------------------------
# Retriever policy
# ---------------------------------------------------------------------------


def test_pinned_guide_is_always_included(retriever) -> None:
    """The fan-out guide must not depend on lexical luck: the failure it
    prevents is silent."""
    result = retriever.retrieve("which sellers have the highest GMV?")
    assert "guide:join-grain" in result.document_ids


def test_pinned_documents_do_not_inflate_scores(retriever) -> None:
    result = retriever.retrieve("which sellers have the highest GMV?")
    pinned = [d for d in result.documents if d.pinned]
    assert all(d.score == 0.0 for d in pinned)


def test_allowed_relations_come_only_from_retrieved_documents(retriever) -> None:
    """Retrieval is a permission boundary, not only a relevance one."""
    result = retriever.retrieve("which sellers have the highest GMV?")
    assert result.allowed_relations
    assert "warehouse.fact_reviews" not in result.allowed_relations


def test_out_of_scope_question_refuses(retriever) -> None:
    """A question with no lexical connection to the warehouse must not be
    handed to a model as though the context were relevant."""
    with pytest.raises(NoRelevantContextError):
        retriever.retrieve("how do our delivery times compare to Amazon and Mercado Livre?")


def test_context_is_delimited_per_document(retriever) -> None:
    """The fence is what keeps retrieved content readable as data rather than
    as instructions."""
    result = retriever.retrieve("what is the average order value?")
    assert result.context.count("<document id=") == len(result.documents)
    assert "</document>" in result.context


def test_context_respects_the_character_budget(catalogue) -> None:
    """Truncation drops whole documents, never half of one: a model shown five
    of a table's twelve columns will confidently use the five."""
    config = get_retrieval_config()
    tight = config.model_copy(
        update={"context": config.context.model_copy(update={"max_context_chars": 900})}
    )
    retriever = CatalogueRetriever(build_index(catalogue), tight)
    result = retriever.retrieve("which sellers have the highest GMV?")

    # Documents are never cut in half, so a single document larger than the
    # whole budget is still emitted whole - half a schema description is worse
    # than none. What must hold is that nothing was truncated mid-document and
    # that the budget did cause documents to be dropped.
    assert result.truncated
    assert result.context.count("<document id=") == result.context.count("</document>")
    assert result.context.count("<document id=") < len(result.documents)


def test_top_k_is_honoured(retriever) -> None:
    result = retriever.retrieve("which sellers have the highest GMV?", top_k=2)
    earned = [d for d in result.documents if not d.pinned]
    assert len(earned) <= 2


# ---------------------------------------------------------------------------
# Query expansion
# ---------------------------------------------------------------------------


def test_expansion_is_additive_not_substitutive() -> None:
    """A question already using the schema's word must never be made worse."""
    expanded = expand("are we spending too much on shipping?")
    assert "shipping" in expanded
    assert "freight" in expanded


def test_expansion_is_a_no_op_without_a_match() -> None:
    assert expand("which sellers have the highest gmv") == "which sellers have the highest gmv"


def test_expansion_is_explainable() -> None:
    """A surprising result set must be traceable to an expansion rather than guessed at."""
    assert explain("too much shipping cost") == {"shipping": ["freight"]}


def test_expansion_does_not_recurse() -> None:
    """One hop only: a transitive walk drifts the query away from the question."""
    expanded = expand("sales")
    assert expanded.split() == ["sales", "gmv"]
