"""Named analytical queries.

Each business question is one reviewed ``.sql`` file under ``sql/analytics/``,
loaded by name. Keeping them as files rather than as Python strings means they
are readable on their own, diffable in review, and runnable directly against the
warehouse by anyone with a SQL client.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd

from commerce_intelligence.config.paths import sql_dir
from commerce_intelligence.data.warehouse import Warehouse

_QUESTION_RE = re.compile(r"^--\s*Question:\s*(?P<text>.+)$", re.MULTILINE)
_CONTINUATION_RE = re.compile(r"^--\s{11}(?P<text>.+)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class NamedQuery:
    """One analytical query and the question it answers."""

    name: str
    question: str
    sql: str
    path: Path


def _analytics_dir() -> Path:
    return sql_dir() / "analytics"


@lru_cache(maxsize=1)
def available_queries() -> dict[str, NamedQuery]:
    """Every query in ``sql/analytics/``, keyed by file stem."""
    queries: dict[str, NamedQuery] = {}
    for path in sorted(_analytics_dir().glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        match = _QUESTION_RE.search(text)
        question = match.group("text").strip() if match else ""
        if match:
            # Fold the wrapped continuation lines of the Question comment back in.
            tail = text[match.end() :]
            for line in tail.splitlines():
                continuation = _CONTINUATION_RE.match(line)
                if continuation is None:
                    break
                question += " " + continuation.group("text").strip()
        queries[path.stem] = NamedQuery(name=path.stem, question=question, sql=text, path=path)
    return queries


def run_query(warehouse: Warehouse, name: str, *, limit: int | None = None) -> pd.DataFrame:
    """Execute a named analytical query.

    ``limit`` is applied in pandas rather than appended to the SQL: the queries
    carry their own ``ORDER BY``, and splicing a LIMIT onto arbitrary SQL text is
    exactly the kind of string surgery this codebase avoids.
    """
    queries = available_queries()
    if name not in queries:
        raise KeyError(f"Unknown analytical query {name!r}. Available: {sorted(queries)}")
    frame = warehouse.fetch_df(queries[name].sql)
    return frame.head(limit) if limit is not None else frame
