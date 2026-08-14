#!/usr/bin/env python
"""Benchmarks and parameter sweeps.

    uv run python scripts/benchmark.py retrieval        # BM25 parameter sweep
    uv run python scripts/benchmark.py triage-rate      # escalation cost model
    uv run python scripts/benchmark.py cost             # cost per operation

Every benchmark here runs offline against real data and prints real numbers.
None of them requires an API key, which is deliberate: the things worth
measuring about this system before spending anything are retrieval quality,
escalation rate, and the token accounting those two imply.

The `cost` benchmark is explicitly a *model*, not a measurement: it prices
measured token counts against the list-price snapshot in configs/models.yml. It
is labelled as such in its own output, because a projected bill presented as an
observed one is the least useful kind of number.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from rich.console import Console
from rich.table import Table

from commerce_intelligence.ai.config import IndexConfig, get_model_registry, get_retrieval_config
from commerce_intelligence.ai.evaluation.datasets import load_suite
from commerce_intelligence.ai.evaluation.metrics import aggregate_retrieval, score_retrieval
from commerce_intelligence.ai.observability.logging import configure_logging
from commerce_intelligence.ai.retrieval.indexing import build_index
from commerce_intelligence.ai.retrieval.ingestion import build_catalogue
from commerce_intelligence.ai.retrieval.query_expansion import expand
from commerce_intelligence.ai.workflows.triage import escalation_rate, should_escalate
from commerce_intelligence.nlp.experience_signals import tag_review

console = Console()


# ---------------------------------------------------------------------------
# Retrieval sweep
# ---------------------------------------------------------------------------


def _score_config(index_config: IndexConfig, k: int) -> dict[str, float | int]:
    """Score one BM25 configuration against the labelled set.

    Scores the raw index rather than going through CatalogueRetriever, so the
    relevance floor and the pinned document do not confound the ranking
    measurement. Out-of-scope cases are excluded here for the same reason -
    they measure the floor, and the floor is not what is being swept.
    """
    index = build_index(build_catalogue(), index_config)
    suite = load_suite("retrieval")
    scores = []
    for case in suite.cases:
        relevant = list(case.get("relevant") or [])
        if not relevant:
            continue
        ranked = [doc.doc_id for doc, _ in index.search(expand(case.question), limit=k)]
        scores.append(score_retrieval(case_id=case.id, retrieved=ranked, relevant=relevant, k=k))
    return aggregate_retrieval(scores)


def benchmark_retrieval(args: argparse.Namespace) -> int:
    """Sweep BM25 parameters and top-k against the labelled set."""
    base = get_retrieval_config().index
    console.print("[bold]Retrieval parameter sweep[/bold]")
    console.print(
        f"[dim]Corpus: {len(build_catalogue())} documents. "
        f"Labelled in-scope questions: "
        f"{sum(1 for c in load_suite('retrieval').cases if c.get('relevant'))}. "
        f"Offline and deterministic - no API key involved.[/dim]\n"
    )

    # --- k sweep at the configured parameters --------------------------
    table = Table(title=f"top-k (k1={base.k1:.2f}, b={base.b:.2f})")
    for column in ("k", "recall@k", "precision@k", "MRR", "nDCG@k", "perfect"):
        table.add_column(column, justify="right")
    for k in (3, 5, 8, 10, 15):
        m = _score_config(base, k)
        table.add_row(
            str(k),
            f"{m['recall_at_k']:.3f}",
            f"{m['precision_at_k']:.3f}",
            f"{m['mrr']:.3f}",
            f"{m['ndcg_at_k']:.3f}",
            f"{m['perfect_recall_rate']:.3f}",
        )
    console.print(table)

    # --- b sweep (length normalisation) --------------------------------
    # The interesting parameter for this corpus. A high `b` penalises long
    # documents, and here the longest documents are the mart definitions - which
    # are long because they carry many columns and a real description, not
    # because they are padded. If recall improves as `b` falls, that is evidence
    # the default is miscalibrated for a corpus of curated schema docs.
    table = Table(title=f"length normalisation b (k={args.k}, k1={base.k1:.2f})")
    for column in ("b", "recall@k", "precision@k", "MRR", "nDCG@k"):
        table.add_column(column, justify="right")
    for b in (0.0, 0.25, 0.5, 0.75, 1.0):
        m = _score_config(base.model_copy(update={"b": b}), args.k)
        table.add_row(
            f"{b:.2f}",
            f"{m['recall_at_k']:.3f}",
            f"{m['precision_at_k']:.3f}",
            f"{m['mrr']:.3f}",
            f"{m['ndcg_at_k']:.3f}",
        )
    console.print(table)

    # --- k1 sweep (term-frequency saturation) --------------------------
    table = Table(title=f"term saturation k1 (k={args.k}, b={base.b:.2f})")
    for column in ("k1", "recall@k", "MRR", "nDCG@k"):
        table.add_column(column, justify="right")
    for k1 in (0.5, 1.0, 1.5, 2.0):
        m = _score_config(base.model_copy(update={"k1": k1}), args.k)
        table.add_row(
            f"{k1:.1f}", f"{m['recall_at_k']:.3f}", f"{m['mrr']:.3f}", f"{m['ndcg_at_k']:.3f}"
        )
    console.print(table)

    # --- expansion on/off ----------------------------------------------
    console.print("\n[bold]Query expansion contribution[/bold]")
    suite = load_suite("retrieval")
    index = build_index(build_catalogue(), base)
    for label, transform in (("without synonyms", lambda q: q), ("with synonyms", expand)):
        scores = []
        for case in suite.cases:
            relevant = list(case.get("relevant") or [])
            if not relevant:
                continue
            ranked = [d.doc_id for d, _ in index.search(transform(case.question), limit=args.k)]
            scores.append(
                score_retrieval(case_id=case.id, retrieved=ranked, relevant=relevant, k=args.k)
            )
        m = aggregate_retrieval(scores)
        console.print(
            f"  {label:18} recall@{args.k}={m['recall_at_k']:.3f}  "
            f"MRR={m['mrr']:.3f}  nDCG={m['ndcg_at_k']:.3f}"
        )
    return 0


# ---------------------------------------------------------------------------
# Triage escalation rate
# ---------------------------------------------------------------------------


def benchmark_triage_rate(args: argparse.Namespace) -> int:
    """Measure what share of a real corpus would reach the model.

    This is the cost model for the entire triage design, and it runs without
    spending anything - because the router is pure code. A threshold change can
    therefore be priced before it ships rather than discovered on an invoice.
    """
    path = Path(args.corpus)
    if not path.is_file():
        console.print(f"[red]Corpus not found: {path}[/red]")
        return 2

    frame = pd.read_csv(path)
    text_column = next(
        (c for c in ("review_comment_message", "text", "comment") if c in frame.columns), None
    )
    if text_column is None:
        console.print(f"[red]No review text column in {path}. Columns: {list(frame.columns)}[/red]")
        return 2

    decisions = []
    for _, row in frame.iterrows():
        score = row.get("review_score")
        signal = tag_review(
            row.get(text_column) if pd.notna(row.get(text_column)) else None,
            review_score=int(score) if pd.notna(score) else None,
        )
        decisions.append(should_escalate(signal))

    summary = escalation_rate(decisions)
    console.print(f"[bold]Triage escalation over {path.name}[/bold]")
    console.print("[dim]No API calls. The router is deterministic code.[/dim]\n")

    table = Table(show_header=False, box=None)
    for key, value in summary.items():
        table.add_row(key, str(value))
    console.print(table)

    # Cost projection at the escalation rate just measured.
    registry = get_model_registry()
    spec = registry.resolve("review_extraction")
    price = registry.price(spec.model)
    if price is None:
        return 0

    # Token estimates from the actual prompt template plus a typical review,
    # not from a guess. Still an estimate: real tokenisation differs from the
    # character heuristic, and Portuguese tokenises less efficiently than
    # English. Treat as an order of magnitude.
    from commerce_intelligence.ai.prompts import load

    template = load("triage/review_extraction.v1")
    system_chars = len(template.system)
    per_call_input = (system_chars + 600) / 4
    per_call_output = 400 / 4
    per_call = (
        per_call_input * price.input_per_mtok / 1e6 + per_call_output * price.output_per_mtok / 1e6
    )

    escalated = summary["escalated"]
    console.print(
        "\n[bold]Projected cost at this escalation rate[/bold] [dim](model, not measurement)[/dim]"
    )
    console.print(f"  model                {spec.model}")
    console.print(f"  ~tokens per call     {per_call_input:.0f} in / {per_call_output:.0f} out")
    console.print(f"  ~cost per call       ${per_call:.6f}")
    console.print(f"  calls for this corpus {escalated} of {summary['reviews']}")
    console.print(f"  ~cost for this corpus ${per_call * escalated:.4f}")
    console.print(
        f"  ~cost without routing ${per_call * summary['reviews']:.4f} "
        f"[dim](every review escalated)[/dim]"
    )
    if summary["reviews"]:
        saved = 1 - escalated / summary["reviews"]
        console.print(f"  routing avoids        {saved:.1%} of calls")
    return 0


# ---------------------------------------------------------------------------
# Cost model
# ---------------------------------------------------------------------------


def benchmark_cost(args: argparse.Namespace) -> int:  # noqa: ARG001
    """Price each operation from measured prompt sizes and the price snapshot."""
    from commerce_intelligence.ai.prompts import load_all
    from commerce_intelligence.ai.retrieval.retriever import get_retriever

    registry = get_model_registry()
    prompts = load_all()

    # Measure a real retrieved context rather than assuming one.
    retrieval = get_retriever().retrieve("which sellers generate the most GMV?")
    context_chars = len(retrieval.context)

    console.print("[bold]Cost model per operation[/bold]")
    console.print(
        "[dim]Character/4 token heuristic against the list prices in "
        "configs/models.yml. An estimate for comparing designs, not a bill.[/dim]\n"
    )
    console.print(f"Measured retrieved context: {context_chars} characters\n")

    table = Table()
    for column in ("operation", "model", "~in", "~out", "~USD/call"):
        table.add_column(column, justify="right" if column != "operation" else "left")

    rows = [
        ("ask: author SQL", "ask/sql_authoring.v1", context_chars + 200, 900),
        ("ask: repair SQL", "ask/sql_repair.v1", context_chars + 900, 900),
        ("ask: synthesise", "ask/answer_synthesis.v1", 2500, 500),
        ("triage: extract", "triage/review_extraction.v1", 900, 400),
    ]
    totals: dict[str, float] = {}
    for label, prompt_name, extra_in, out_chars in rows:
        template = prompts[prompt_name]
        spec = registry.resolve(template.task)
        price = registry.price(spec.model)
        if price is None:
            continue
        tokens_in = (len(template.system) + extra_in) / 4
        tokens_out = out_chars / 4
        usd = tokens_in * price.input_per_mtok / 1e6 + tokens_out * price.output_per_mtok / 1e6
        totals[label] = usd
        table.add_row(label, spec.model, f"{tokens_in:.0f}", f"{tokens_out:.0f}", f"${usd:.5f}")
    console.print(table)

    happy = totals.get("ask: author SQL", 0) + totals.get("ask: synthesise", 0)
    worst = happy + totals.get("ask: repair SQL", 0)
    console.print(f"\n  ask, no repair   ~${happy:.5f} per question")
    console.print(f"  ask, with repair ~${worst:.5f} per question")
    console.print(f"  triage, escalated ~${totals.get('triage: extract', 0):.5f} per review")
    console.print(
        "\n[dim]Prompt caching is not modelled here. The system prompt and the "
        "retrieved catalogue are a stable cacheable prefix, so a warm cache "
        "reads them at ~0.1x - the figures above are the cold-cache ceiling.[/dim]"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("retrieval", help="BM25 parameter sweep against the labelled set")
    p.add_argument("--k", type=int, default=5)
    p.set_defaults(func=benchmark_retrieval)

    p = sub.add_parser("triage-rate", help="Escalation rate and projected cost over a corpus")
    p.add_argument("--corpus", default="tests/fixtures/nlp/reviews_pt.csv")
    p.set_defaults(func=benchmark_triage_rate)

    p = sub.add_parser("cost", help="Cost model per operation")
    p.set_defaults(func=benchmark_cost)

    args = parser.parse_args()
    configure_logging("WARNING", json_output=False)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
