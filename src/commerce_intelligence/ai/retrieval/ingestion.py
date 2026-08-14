"""Generating the retrieval corpus from repository artefacts.

The knowledge base is not a folder of hand-written documents that someone has to
remember to update. It is *derived*, at import time, from three things that
already exist and are already reviewed:

    sql/{staging,warehouse,marts}/*.sql   25 models: grain, columns, lineage, assertions
    configs/metrics.yml                   15 metric contracts: definition, edge cases, limits
    sql/analytics/*.sql                   6 example queries: a question and the SQL for it

That derivation is the whole reason this RAG layer can be trusted. A hand-
maintained schema description drifts from the schema within weeks, and a model
grounded on a stale description produces confidently wrong SQL. Here, changing a
column in a `.sql` file changes the retrieved document on the next process
start, because they are the same file.

Column names are extracted by parsing each model's SELECT with sqlglot rather
than by reading the built warehouse. That keeps the corpus buildable with no
database running - which is what lets retrieval evaluation run in CI.

One document is hand-written: the join-grain guide. It encodes the fan-out
defect the warehouse exists to prevent (README F9), which is knowledge about how
to *use* the schema rather than a fact contained in it. It is pinned into every
retrieval via `always_include` in configs/retrieval.yml rather than left to
lexical luck, because the failure it prevents is silent.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import lru_cache

import sqlglot
from sqlglot import exp

from commerce_intelligence.config.paths import sql_dir
from commerce_intelligence.data.sql_models import SqlModel, discover_models
from commerce_intelligence.services.analytics_queries import available_queries
from commerce_intelligence.services.metrics import MetricContract, get_metric_registry

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CatalogueDocument:
    """One retrievable unit.

    ``doc_id`` is stable and human-readable (``model:marts.mart_order_experience``)
    because it is what appears in retrieval logs, in the labelled evaluation set,
    and in an answer's source list. An opaque hash would make all three
    unreadable.

    The field split is what the index boosts over: a query naming ``gmv`` should
    rank the gmv metric contract above a model that merely mentions it in a
    column list.
    """

    doc_id: str
    kind: str  # "model" | "metric" | "example" | "guide"
    name: str
    title: str
    keywords: tuple[str, ...]
    body: str
    # Relations this document authorises. The guardrail's table allowlist is
    # derived from the retrieved set, so a model can only reference tables that
    # retrieval actually surfaced - retrieval is a security boundary here, not
    # only a relevance one.
    relations: tuple[str, ...] = field(default_factory=tuple)

    def render(self) -> str:
        """The form handed to the model."""
        return self.body


# ---------------------------------------------------------------------------
# SQL models
# ---------------------------------------------------------------------------


def _output_columns(model: SqlModel) -> list[str]:
    """Column names a model's SELECT produces.

    Parsed from the SQL rather than read from a live database, so the corpus
    builds with no warehouse. A model whose SELECT will not parse is skipped
    with a warning rather than failing the build: a missing column list degrades
    retrieval slightly, while a crash at import takes the whole API down.
    """
    # Placeholder-parameterised models (the date spine) are not valid SQL until
    # the build substitutes bounds. Substituting a literal keeps the parse
    # honest about structure without pretending to know the real values.
    sql = model.select_sql
    for placeholder in model.placeholders:
        sql = sql.replace("{{ " + placeholder + " }}", "'1970-01-01'").replace(
            "{{" + placeholder + "}}", "'1970-01-01'"
        )
    try:
        parsed = sqlglot.parse_one(sql, dialect="duckdb")
    except Exception as exc:
        logger.warning("could not parse %s for column extraction: %s", model.relation, exc)
        return []

    select = parsed.find(exp.Select)
    if select is None:
        return []
    columns: list[str] = []
    for projection in select.expressions:
        alias = projection.alias_or_name
        if alias and alias != "*":
            columns.append(alias)
    return columns


def _model_document(model: SqlModel) -> CatalogueDocument:
    columns = _output_columns(model)
    lines = [
        f"# {model.relation}",
        "",
        f"Layer: {model.layer.value}",
        f"Grain: {model.grain}",
    ]
    if model.description:
        # The header descriptions are the most valuable text in the corpus -
        # they are where an engineer wrote down why a model is shaped as it is.
        lines += ["", model.description.strip()]
    if columns:
        lines += ["", "Columns: " + ", ".join(columns)]
    if model.depends_on:
        lines += ["", "Built from: " + ", ".join(model.depends_on)]

    # Assertions are included because they state invariants a query author can
    # rely on. "unique: order_id" tells the model it can aggregate this relation
    # without deduplicating, which is exactly the kind of fact that prevents a
    # defensive DISTINCT that changes the answer.
    if model.tests:
        lines += ["", "Guaranteed by assertions:"]
        lines += [f"  - {t.kind.value}: {t.argument}" for t in model.tests]

    keywords = (model.name, model.relation, model.layer.value, *columns)
    return CatalogueDocument(
        doc_id=f"model:{model.relation}",
        kind="model",
        name=model.relation,
        title=f"{model.relation} ({model.grain})",
        keywords=tuple(keywords),
        body="\n".join(lines),
        relations=(model.relation,),
    )


# ---------------------------------------------------------------------------
# Metric contracts
# ---------------------------------------------------------------------------


def _metric_document(metric: MetricContract) -> CatalogueDocument:
    lines = [
        f"# Metric: {metric.name} ({metric.label})",
        "",
        metric.business_definition.strip(),
        "",
        f"Computed as: {metric.technical_definition}",
        f"Grain: {metric.grain}",
        f"Source model: {metric.source_model}",
        f"Unit: {metric.unit}",
    ]
    # Edge cases and limitations are the reason a metric contract beats a column
    # comment. They are what turns "SUM(item_price)" into a number someone can
    # publish, and they are reproduced into the generated answer's caveats.
    if metric.edge_cases:
        lines += ["", "Edge cases:"] + [f"  - {c}" for c in metric.edge_cases]
    if metric.limitations:
        lines += ["", "Limitations:"] + [f"  - {c}" for c in metric.limitations]

    return CatalogueDocument(
        doc_id=f"metric:{metric.name}",
        kind="metric",
        name=metric.name,
        title=f"{metric.label} ({metric.name})",
        keywords=(metric.name, metric.label, metric.unit, metric.source_model),
        body="\n".join(lines),
        relations=(metric.source_model,),
    )


# ---------------------------------------------------------------------------
# Example queries
# ---------------------------------------------------------------------------


def _example_document(name: str, question: str, sql: str) -> CatalogueDocument:
    """A reviewed question/SQL pair.

    These do double duty: they are retrievable context, and they are the closest
    thing this system has to few-shot examples - written by a human, checked
    into the repository, and executable. An example that drifts out of date
    fails the warehouse test suite, which is a stronger guarantee than any
    few-shot block pasted into a prompt string.
    """
    body = "\n".join(
        [
            f"# Example query: {name}",
            "",
            f"Question answered: {question}",
            "",
            "```sql",
            sql.strip(),
            "```",
        ]
    )
    relations = tuple(sorted(_referenced_relations(sql)))
    return CatalogueDocument(
        doc_id=f"example:{name}",
        kind="example",
        name=name,
        title=question,
        keywords=(name, *relations),
        body=body,
        relations=relations,
    )


def _referenced_relations(sql: str) -> set[str]:
    """Schema-qualified tables a statement reads."""
    try:
        parsed = sqlglot.parse_one(sql, dialect="duckdb")
    except Exception:
        return set()
    found: set[str] = set()
    for table in parsed.find_all(exp.Table):
        if table.db and table.name:
            found.add(f"{table.db}.{table.name}")
    return found


# ---------------------------------------------------------------------------
# The hand-written guide
# ---------------------------------------------------------------------------

_JOIN_GRAIN_GUIDE = """\
# How to join without inflating a measure

Items, payments and reviews are each one-to-many from an order. Joining any two
of them to an order and then aggregating produces a cartesian product within the
order and multiplies every monetary measure. This is the single most common
defect in analytics over this dataset, and it fails silently: the query runs,
returns rows, and the number is wrong.

Rules that avoid it:

  - One order-grain question, one order-grain relation. `marts.mart_order_experience`
    is already exactly one row per order, with items, payments and reviews
    collapsed before the join. Aggregate there rather than rebuilding the join.
  - `warehouse.fact_order_items` is one row per item. `COUNT(*)` there counts
    items, not orders. `COUNT(DISTINCT order_id)` counts orders.
  - `warehouse.fact_payments` is one row per payment instalment. An order paid in
    three instalments has three rows. Summing payment value after joining to
    items multiplies it by the item count.
  - `warehouse.fact_reviews` is one row per review. Most orders have one, some
    have none, a few have more.
  - When two fact tables are genuinely needed, aggregate each to order grain in
    its own CTE first, then join the aggregates one-to-one.

Delivery and review measures attributed to a seller are computed over
single-seller orders only, because an order shipped by three sellers has one
delivery date and one review that cannot be apportioned. `single_seller_order_count`
is published beside those rates so the support behind them is visible.
"""


def _guide_documents() -> list[CatalogueDocument]:
    return [
        CatalogueDocument(
            doc_id="guide:join-grain",
            kind="guide",
            name="join-grain",
            title="How to join without inflating a measure",
            keywords=(
                "join",
                "grain",
                "fan-out",
                "fanout",
                "duplicate",
                "double count",
                "aggregate",
                "sum",
            ),
            body=_JOIN_GRAIN_GUIDE,
        )
    ]


# ---------------------------------------------------------------------------
# Corpus assembly
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def build_catalogue() -> tuple[CatalogueDocument, ...]:
    """The full corpus, cached for the process lifetime.

    Cached because it is derived from files that do not change while the process
    runs, and building it parses 25 SQL statements. `build_catalogue.cache_clear()`
    is available to the tests.
    """
    documents: list[CatalogueDocument] = []
    documents += _guide_documents()
    documents += [_model_document(m) for m in discover_models()]
    documents += [_metric_document(m) for m in get_metric_registry().metrics]

    for name, query in available_queries().items():
        documents.append(_example_document(name, query.question, query.sql))

    logger.info(
        "catalogue built",
        extra={
            "event": "catalogue_built",
            "documents": len(documents),
            "by_kind": {
                kind: sum(1 for d in documents if d.kind == kind)
                for kind in ("guide", "model", "metric", "example")
            },
        },
    )
    return tuple(documents)


def catalogue_relations() -> frozenset[str]:
    """Every relation the catalogue describes.

    The outer bound on what generated SQL may reference. The guardrail narrows
    this further to only what a given request actually retrieved.
    """
    return frozenset(rel for doc in build_catalogue() for rel in doc.relations)


def analytics_dir_exists() -> bool:
    """Whether the example-query directory is present.

    Used by the corpus health check in the CLI: a wheel missing `sql/analytics`
    would silently produce a corpus with no examples, which degrades retrieval
    without erroring.
    """
    return (sql_dir() / "analytics").is_dir()
