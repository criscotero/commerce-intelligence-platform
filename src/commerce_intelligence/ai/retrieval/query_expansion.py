"""Bridging business vocabulary to schema vocabulary.

The measured weakness of lexical retrieval over this corpus is that people do
not use the schema's words. The schema says ``freight``; a user says "shipping".
The schema says ``delivery_delay_days``; a user says "slow". BM25 has no way to
know those are the same thing, and before this module existed, recall on that
class of question was 0.17 against 0.75 on questions that happened to use schema
terms.

The fix is query expansion from a small, curated map in ``configs/retrieval.yml``:
terms are **added**, never substituted, so a question that already uses the right
word is never made worse.

This is not the same capability as embeddings, and the difference is worth being
precise about rather than glossing. A synonym map handles the terms someone
thought of; an embedding model generalises to ones nobody did. What the map buys
is that it is inspectable, deterministic, free, and adds no service to operate -
and what it costs is exactly that generalisation. ADR-0011 names "this list
needing to grow" as the trigger for revisiting the tradeoff.
"""

from __future__ import annotations

from functools import lru_cache

from commerce_intelligence.ai.config import get_retrieval_config


@lru_cache(maxsize=1)
def _synonym_map() -> dict[str, tuple[str, ...]]:
    """Lowercased map, cached. Keys are business terms, values schema terms."""
    return {
        key.lower(): tuple(v.lower() for v in values)
        for key, values in get_retrieval_config().synonyms.items()
    }


def expand(query: str) -> str:
    """Append schema-vocabulary equivalents for any business terms present.

    Returns the original query with the expansions appended, so the original
    terms keep their full weight and the additions only ever contribute extra
    matches. Order does not matter to BM25, which is why appending is safe.

    Expansions are not themselves expanded - one hop only. A transitive walk
    would let ``sales -> gmv -> ...`` drift the query away from what was asked,
    and one hop is enough to cover the translation this map is for.
    """
    synonyms = _synonym_map()
    if not synonyms:
        return query

    # Split on whitespace and strip punctuation for lookup only; the original
    # string is preserved untouched.
    additions: list[str] = []
    seen: set[str] = set()
    for raw in query.lower().split():
        word = raw.strip(".,;:!?\"'()[]{}")
        if not word or word in seen:
            continue
        seen.add(word)
        for expansion in synonyms.get(word, ()):
            if expansion not in seen:
                additions.append(expansion)
                seen.add(expansion)

    return f"{query} {' '.join(additions)}" if additions else query


def explain(query: str) -> dict[str, list[str]]:
    """Which terms triggered which expansions.

    Surfaced in the retrieval debug output and in `commerce ai catalogue
    --query`, so a surprising result set can be traced to an expansion rather
    than guessed at.
    """
    synonyms = _synonym_map()
    triggered: dict[str, list[str]] = {}
    for raw in query.lower().split():
        word = raw.strip(".,;:!?\"'()[]{}")
        if word in synonyms:
            triggered[word] = list(synonyms[word])
    return triggered
