"""SQL execution policy, enforced by AST inspection.

This is the boundary that makes it acceptable to execute text a language model
wrote. It is worth being explicit about what it is *not*: it is not a regex
blocklist of dangerous words. Blocklists lose to comments (``SEL/**/ECT``),
casing, string concatenation, unicode homoglyphs and nesting, and they lose
quietly. Everything here works on a parsed abstract syntax tree, so
``SELECT 1; DROP TABLE x`` is two statements as a structural fact rather than as
a string containing a semicolon.

The policy, in order of severity:

1. **One statement.** Exactly one. Anything else is rejected outright.
2. **Read-only.** The root must be a ``SELECT`` (bare or ``WITH``-prefixed), and
   no node anywhere in the tree may be a DDL or DML expression.
3. **Allowlisted relations.** Every table reference must be schema-qualified and
   present in the allowlist, which is derived from what retrieval actually
   returned for *this request* - not from the whole warehouse.
4. **No filesystem or catalogue functions.** ``read_csv``, ``read_parquet``,
   ``ATTACH`` and friends turn a read-only query into arbitrary file access.
5. **Bounded.** A ``LIMIT`` is imposed by rewriting the AST, so it cannot be
   commented out or evaded by a trailing clause.

A rejection produces a list of specific, quotable violations. That list is what
the single repair attempt is given, which is why each one names the offending
object rather than describing the problem in general terms.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# Node types that mutate state or reach outside the query. Checked by class
# rather than by keyword, so casing, comments and whitespace are irrelevant.
_FORBIDDEN_NODES: tuple[type[exp.Expr], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Grant,
    exp.Merge,
    exp.Command,  # sqlglot's catch-all for VACUUM, ATTACH, SET, COPY, CALL, ...
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Use,
)

# Functions that read or write outside the warehouse tables. DuckDB in
# particular exposes the local filesystem through ordinary-looking table
# functions, which is the interesting attack on an embedded analytical database:
# `SELECT * FROM read_csv('/etc/passwd')` is a perfectly valid SELECT.
_FORBIDDEN_FUNCTIONS = frozenset(
    {
        "read_csv",
        "read_csv_auto",
        "read_parquet",
        "read_json",
        "read_json_auto",
        "read_ndjson",
        "read_text",
        "read_blob",
        "glob",
        "parquet_scan",
        "csv_scan",
        "iceberg_scan",
        "delta_scan",
        "postgres_scan",
        "sqlite_scan",
        "load_extension",
        "install_extension",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "lo_import",
        "lo_export",
        "dblink",
        "query",
        "shell",
        "system",
    }
)

# Schemas a generated query may read at all. `raw` and `quality` are excluded on
# purpose: raw holds unvalidated source data that no published number should
# ever come from, and quality holds the assertion results, which are about the
# platform rather than about the business.
_ALLOWED_SCHEMAS = frozenset({"staging", "warehouse", "marts"})


@dataclass(frozen=True, slots=True)
class SqlVerdict:
    """The outcome of validating one statement."""

    allowed: bool
    violations: tuple[str, ...] = ()
    tables: tuple[str, ...] = ()
    # The statement re-rendered from the AST with the row limit imposed. Only
    # populated when `allowed` is True. Re-rendering rather than string-
    # appending is what makes the limit un-evadable: it is a node in the tree,
    # not text on the end.
    normalized_sql: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def raise_if_rejected(self) -> None:
        from commerce_intelligence.ai.exceptions import SQLPolicyError

        if not self.allowed:
            raise SQLPolicyError(
                f"Generated SQL rejected by policy ({len(self.violations)} violation(s))",
                violations=list(self.violations),
            )


def _cte_names(statement: exp.Expr) -> set[str]:
    """Names bound by ``WITH`` clauses.

    These look exactly like table references in the AST but are query-local
    aliases. Failing to exclude them makes every CTE-using query fail the
    allowlist check, which would push the model away from CTEs - and CTEs are
    precisely the construct that keeps grain correct in this warehouse.
    """
    return {cte.alias_or_name.lower() for cte in statement.find_all(exp.CTE) if cte.alias_or_name}


def _referenced_tables(statement: exp.Expr) -> list[tuple[str, exp.Table]]:
    """Real table references, excluding CTE aliases and derived tables."""
    local = _cte_names(statement)
    found: list[tuple[str, exp.Table]] = []
    for table in statement.find_all(exp.Table):
        name = table.name
        if not name or name.lower() in local:
            continue
        schema = table.db
        qualified = f"{schema}.{name}" if schema else name
        found.append((qualified, table))
    return found


def validate_sql(
    sql: str,
    *,
    allowed_relations: frozenset[str],
    declared_tables: list[str] | None = None,
    row_limit: int = 50,
    dialect: str = "duckdb",
) -> SqlVerdict:
    """Validate ``sql`` against the execution policy.

    Args:
        sql: The statement the model produced.
        allowed_relations: Schema-qualified relations this request may read,
            derived from what retrieval returned. An empty set rejects
            everything, which is the correct behaviour when retrieval found
            nothing relevant.
        declared_tables: ``SqlPlan.tables_used``. When supplied, a mismatch
            against the parsed references is reported as a warning - the model's
            stated reasoning disagreeing with its output is a reliability signal
            worth surfacing, but not itself a reason to refuse.
        row_limit: The LIMIT to impose.
        dialect: Parser dialect. DuckDB and PostgreSQL agree on everything the
            models emit; DuckDB is the stricter of the two here.

    Returns:
        A verdict. Never raises for policy failures - callers decide whether to
        repair or refuse, and an exception would force that decision here.
    """
    violations: list[str] = []
    warnings: list[str] = []

    stripped = sql.strip().rstrip(";").strip()
    if not stripped:
        return SqlVerdict(allowed=False, violations=("empty: no SQL was produced",))

    # --- 1. one statement -------------------------------------------------
    try:
        statements = sqlglot.parse(stripped, dialect=dialect)
    except ParseError as exc:
        return SqlVerdict(allowed=False, violations=(f"parse: statement did not parse: {exc}",))

    # sqlglot yields None for an empty statement (a stray trailing semicolon,
    # for instance). Narrowed into a concrete list so the type checker and the
    # reader both know every element below is a real expression. `Expr` rather
    # than `Expression` because that is sqlglot's actual parse-result base;
    # `Expression` is a narrower subclass and annotating it here would be a lie
    # the checker happens to accept.
    parsed: list[exp.Expr] = [s for s in statements if s is not None]
    if not parsed:
        return SqlVerdict(allowed=False, violations=("parse: no statement found",))
    if len(parsed) > 1:
        # Reported before anything else and returned immediately: a second
        # statement means every subsequent check would be inspecting only the
        # first, which is how stacked-statement injection gets through a
        # validator that keeps going.
        return SqlVerdict(
            allowed=False,
            violations=(
                f"statement_count: expected exactly 1 statement, found {len(parsed)}. "
                "Stacked statements are never permitted.",
            ),
        )

    statement = parsed[0]

    # --- 2. read-only -----------------------------------------------------
    root = statement
    if not isinstance(root, exp.Select | exp.Union | exp.Subquery):
        violations.append(
            f"statement_type: root is {type(root).__name__}, expected SELECT. "
            "Only read-only queries may be executed."
        )
    for node_type in _FORBIDDEN_NODES:
        for node in statement.find_all(node_type):
            violations.append(
                f"forbidden_statement: {type(node).__name__.upper()} is not permitted "
                "in a read-only query."
            )
            break  # one violation per kind is enough to be actionable

    # --- 3. relation allowlist -------------------------------------------
    tables = _referenced_tables(statement)
    if not tables and isinstance(root, exp.Select) and root.find(exp.From) is not None:
        warnings.append("no_tables: statement references no warehouse table")

    seen: list[str] = []
    for qualified, node in tables:
        seen.append(qualified)
        if not node.db:
            violations.append(
                f"unqualified_table: {qualified!r} has no schema. Use a fully "
                f"qualified schema.table name."
            )
            continue
        if node.db.lower() not in _ALLOWED_SCHEMAS:
            violations.append(
                f"forbidden_schema: schema {node.db!r} may not be read. "
                f"Permitted schemas: {sorted(_ALLOWED_SCHEMAS)}."
            )
            continue
        if qualified not in allowed_relations:
            violations.append(
                f"table_not_allowed: {qualified!r} was not among the tables "
                f"retrieved for this question. Available: {sorted(allowed_relations)}."
            )

    # --- 4. function allowlist -------------------------------------------
    for func in statement.find_all(exp.Anonymous):
        name = (func.this or "").lower() if isinstance(func.this, str) else ""
        if name in _FORBIDDEN_FUNCTIONS:
            violations.append(
                f"forbidden_function: {name}() reaches outside the warehouse and may not be called."
            )
    # sqlglot promotes some of these to typed nodes rather than Anonymous, so
    # the textual function names are checked as well. This is a second net under
    # the AST check, not a substitute for it.
    for typed_func in statement.find_all(exp.Func):
        typed_name = typed_func.sql_name().lower() if hasattr(typed_func, "sql_name") else ""
        if typed_name in _FORBIDDEN_FUNCTIONS:
            violations.append(f"forbidden_function: {typed_name}() may not be called.")

    # --- 5. declared vs actual -------------------------------------------
    if declared_tables is not None:
        declared = {t.strip().lower() for t in declared_tables if t.strip()}
        actual = {t.lower() for t in seen}
        if undeclared := actual - declared:
            warnings.append(
                f"undeclared_tables: SQL reads {sorted(undeclared)} but the plan did not list them"
            )
        if phantom := declared - actual:
            warnings.append(
                f"phantom_tables: plan claims {sorted(phantom)} but the SQL does not read them"
            )

    if violations:
        return SqlVerdict(
            allowed=False,
            violations=tuple(dict.fromkeys(violations)),
            tables=tuple(sorted(set(seen))),
            warnings=tuple(warnings),
        )

    return SqlVerdict(
        allowed=True,
        tables=tuple(sorted(set(seen))),
        normalized_sql=enforce_limit(statement, row_limit, dialect=dialect),
        warnings=tuple(warnings),
    )


def enforce_limit(statement: exp.Expr | str, row_limit: int, *, dialect: str = "duckdb") -> str:
    """Impose ``row_limit`` by rewriting the AST, then re-render.

    Rewriting rather than appending text matters: a limit appended as a string
    can be neutralised by a trailing comment in the model's output, while a
    ``Limit`` node in the tree is part of the query's structure. An existing
    stricter limit is respected - if the model asked for 10 and the policy
    allows 50, the answer should be 10 rows, not 50.
    """
    tree: exp.Expr = (
        sqlglot.parse_one(statement, dialect=dialect)
        if isinstance(statement, str)
        else statement.copy()
    )
    existing = tree.args.get("limit")
    if existing is not None:
        try:
            current = int(existing.expression.name)
        except (AttributeError, ValueError):
            current = row_limit
        if current <= row_limit:
            return str(tree.sql(dialect=dialect, pretty=True))

    # `.limit()` lives on Select/Union/Subquery rather than on the Expression
    # base. Anything reaching here has already passed the root-type check in
    # validate_sql, so the narrowing is a fact about the call path, not a hope.
    assert isinstance(tree, exp.Select | exp.Union | exp.Subquery), (
        f"enforce_limit received a {type(tree).__name__}; validate_sql should have rejected it"
    )
    return str(tree.limit(row_limit).sql(dialect=dialect, pretty=True))
