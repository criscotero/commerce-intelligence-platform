"""Discovery, parsing and dependency ordering of the SQL model tree.

A *model* is one ``.sql`` file containing a leading metadata comment followed by
a single ``SELECT``. The runner materialises it as a table in the layer named in
its header. Keeping the metadata inside the file means grain, lineage and
assertions travel with the SQL instead of drifting in a separate document.

Header grammar (all lines optional except ``@model``, ``@layer`` and ``@grain``)::

    /*
    @model       fact_order_items
    @layer       warehouse
    @grain       one row per (order_id, order_item_id)
    @description ...
    @depends_on  staging.stg_order_items
    @depends_on  warehouse.dim_product
    @test        unique: order_id, order_item_id
    @test        not_null: order_id, item_price
    @test        relationship: product_sk -> warehouse.dim_product.product_sk
    @test        accepted_values: order_status in (delivered|shipped|canceled)
    @test        row_count: > 0
    @test        expression: item_price >= 0
    */

``@grain`` is mandatory and enforced at parse time: a fact or dimension whose
grain nobody wrote down is the root cause of most double-counting defects.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from commerce_intelligence.config.paths import Layer, sql_dir

_HEADER_RE = re.compile(r"\A\s*/\*(?P<body>.*?)\*/", re.DOTALL)
_TAG_RE = re.compile(r"^\s*@(?P<tag>\w+)\s+(?P<value>.+?)\s*$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(?P<name>\w+)\s*\}\}")


class TestKind(StrEnum):
    """Supported model assertions."""

    UNIQUE = "unique"
    NOT_NULL = "not_null"
    RELATIONSHIP = "relationship"
    ACCEPTED_VALUES = "accepted_values"
    ROW_COUNT = "row_count"
    EXPRESSION = "expression"


@dataclass(frozen=True, slots=True)
class ModelTest:
    """One declarative assertion attached to a model."""

    kind: TestKind
    argument: str
    model: str = ""

    @property
    def name(self) -> str:
        return f"{self.model}.{self.kind.value}[{self.argument}]"

    @classmethod
    def parse(cls, raw: str, model: str) -> ModelTest:
        kind_part, _, argument = raw.partition(":")
        kind_name = kind_part.strip().lower()
        try:
            kind = TestKind(kind_name)
        except ValueError as exc:  # pragma: no cover - contract error path
            raise ValueError(
                f"{model}: unknown @test kind {kind_name!r}; "
                f"expected one of {[k.value for k in TestKind]}"
            ) from exc
        if not argument.strip():
            raise ValueError(f"{model}: @test {kind_name} requires an argument")
        return cls(kind=kind, argument=argument.strip(), model=model)


@dataclass(frozen=True, slots=True)
class SqlModel:
    """A parsed SQL model file."""

    name: str
    layer: Layer
    grain: str
    select_sql: str
    path: Path
    description: str = ""
    depends_on: tuple[str, ...] = ()
    tests: tuple[ModelTest, ...] = ()

    @property
    def relation(self) -> str:
        """Fully qualified relation name, e.g. ``warehouse.fact_orders``."""
        return f"{self.layer.value}.{self.name}"

    @property
    def placeholders(self) -> frozenset[str]:
        """Names of ``{{ param }}`` placeholders the SELECT expects."""
        return frozenset(m.group("name") for m in _PLACEHOLDER_RE.finditer(self.select_sql))

    def render(self, params: dict[str, str] | None = None) -> str:
        """Substitute ``{{ param }}`` placeholders.

        Only a handful of models are parameterised (the date spine bounds).
        Values are produced by the build pipeline from the warehouse itself,
        never from user input, and every placeholder must be supplied.
        """
        supplied = params or {}
        missing = self.placeholders - supplied.keys()
        if missing:
            raise KeyError(f"{self.relation}: missing SQL parameters {sorted(missing)}")
        rendered = self.select_sql
        for key, value in supplied.items():
            rendered = rendered.replace("{{ " + key + " }}", value).replace(
                "{{" + key + "}}", value
            )
        return rendered


@dataclass
class _HeaderTags:
    single: dict[str, str] = field(default_factory=dict)
    multi: dict[str, list[str]] = field(default_factory=lambda: {"depends_on": [], "test": []})


def _parse_header(text: str, path: Path) -> tuple[_HeaderTags, str]:
    match = _HEADER_RE.match(text)
    if match is None:
        raise ValueError(f"{path}: model file must start with a /* ... */ metadata header")
    tags = _HeaderTags()
    for line in match.group("body").splitlines():
        tag_match = _TAG_RE.match(line)
        if tag_match is None:
            continue
        tag = tag_match.group("tag").lower()
        value = tag_match.group("value").strip()
        if tag in tags.multi:
            tags.multi[tag].append(value)
        else:
            tags.single[tag] = value
    body = text[match.end() :].strip()
    return tags, body


def parse_model(path: Path) -> SqlModel:
    """Parse a single ``.sql`` model file."""
    text = path.read_text(encoding="utf-8")
    tags, select_sql = _parse_header(text, path)

    for required in ("model", "layer", "grain"):
        if required not in tags.single:
            raise ValueError(f"{path}: header is missing required @{required}")
    if not select_sql:
        raise ValueError(f"{path}: header is not followed by a SELECT statement")

    name = tags.single["model"]
    layer = Layer(tags.single["layer"])
    if path.parent.name != layer.value:
        raise ValueError(
            f"{path}: declares @layer {layer.value} but lives in directory {path.parent.name!r}"
        )
    if path.stem != name:
        raise ValueError(f"{path}: declares @model {name} but the file is named {path.stem!r}")

    return SqlModel(
        name=name,
        layer=layer,
        grain=tags.single["grain"],
        description=tags.single.get("description", ""),
        select_sql=select_sql,
        path=path,
        depends_on=tuple(dict.fromkeys(tags.multi["depends_on"])),
        tests=tuple(ModelTest.parse(t, name) for t in tags.multi["test"]),
    )


def discover_models(root: Path | None = None) -> list[SqlModel]:
    """Parse every model under the SQL tree, in dependency order."""
    base = root or sql_dir()
    models: list[SqlModel] = []
    for layer in Layer.build_order():
        layer_path = base / layer.value
        if not layer_path.is_dir():
            continue
        models.extend(parse_model(p) for p in sorted(layer_path.glob("*.sql")))
    _assert_unique_names(models)
    return topological_order(models)


def _assert_unique_names(models: list[SqlModel]) -> None:
    seen: dict[str, Path] = {}
    for model in models:
        if model.name in seen:
            raise ValueError(
                f"Duplicate model name {model.name!r}: {seen[model.name]} and {model.path}"
            )
        seen[model.name] = model.path


def topological_order(models: list[SqlModel]) -> list[SqlModel]:
    """Order models so every dependency is built before its dependents.

    Dependencies on relations outside the model tree (the ``raw`` layer) are
    ignored here; the loader guarantees those exist before a build starts.
    """
    by_relation = {m.relation: m for m in models}
    ordered: list[SqlModel] = []
    state: dict[str, int] = {}  # 0 = visiting, 1 = done

    def visit(model: SqlModel, trail: tuple[str, ...]) -> None:
        marker = state.get(model.relation)
        if marker == 1:
            return
        if marker == 0:
            cycle = " -> ".join((*trail, model.relation))
            raise ValueError(f"Cyclic model dependency: {cycle}")
        state[model.relation] = 0
        for dependency in model.depends_on:
            parent = by_relation.get(dependency)
            if parent is None:
                if dependency.split(".", 1)[0] not in {layer.value for layer in Layer}:
                    raise ValueError(
                        f"{model.relation}: @depends_on {dependency!r} is not a known relation"
                    )
                continue  # raw-layer table, produced by the loader
            visit(parent, (*trail, model.relation))
        state[model.relation] = 1
        ordered.append(model)

    # Iterate in a stable order so builds are deterministic run to run.
    for model in sorted(models, key=lambda m: (Layer.build_order().index(m.layer), m.name)):
        visit(model, ())
    return ordered
