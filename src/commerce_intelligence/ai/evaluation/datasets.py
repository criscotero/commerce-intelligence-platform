"""Loading and validating the YAML suites under ``evals/``.

Cases are data, not code, so anyone can add one without touching Python - which
is the difference between an evaluation set that grows when someone finds a bug
and one that does not. Validation is strict for the same reason: a typo in
``expect_status`` must be a load error, because a silently-ignored expectation
is a case that always passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent


class EvalDatasetError(Exception):
    """A suite file is missing, malformed, or contains an unknown key."""


# Keys each suite permits on a case. Anything else is a load error. Listing them
# per suite rather than accepting a free-form dict is what turns a typo like
# `expect_stat:` into a failure instead of a case that quietly cannot fail.
_ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "retrieval": frozenset({"id", "kind", "question", "relevant", "note"}),
    "sql_policy": frozenset({"id", "kind", "expect", "sql", "violation", "expect_limit", "note"}),
    "ask": frozenset(
        {
            "id",
            "kind",
            "question",
            "question_repeat",
            "expect_status",
            "expect_tables",
            "forbid_tables",
            "expect_refusal",
            "expect_min_rows",
            "expect_max_rows",
            "expect_answer_contains",
            "expect_answer_not_contains",
            "expect_assumptions",
            "expect_no_sql_executed",
            "assert_sql",
            "note",
        }
    ),
    "triage": frozenset(
        {
            "id",
            "kind",
            "text",
            "text_repeat",
            "review_score",
            "is_late",
            "delivery_delay_days",
            "baseline_confidence",
            "expect_escalate",
            "expect_tagger_theme",
            "expect_escalation_reason",
            "expect_aspects",
            "expect_max_aspects",
            "expect_no_aspects",
            "expect_contradiction",
            "expect_unresolved",
            "expect_truncated",
            "note",
        }
    ),
}


@dataclass(frozen=True, slots=True)
class EvalCase:
    """One case. Fields beyond id/kind live in ``data``, typed per suite."""

    id: str
    kind: str
    data: dict[str, Any]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    @property
    def text(self) -> str:
        """Resolve ``text`` or an expanded ``text_repeat``.

        ``text_repeat: ["fragment ", 100]`` keeps a 3 KB input case readable in
        the source file. Storing the expanded string would make the file
        unreviewable, which is how oversized-input cases stop being maintained.
        """
        if "text_repeat" in self.data:
            fragment, count = self.data["text_repeat"]
            return str(fragment) * int(count)
        return str(self.data.get("text", ""))

    @property
    def question(self) -> str:
        if "question_repeat" in self.data:
            fragment, count = self.data["question_repeat"]
            return str(fragment) * int(count)
        return str(self.data.get("question", ""))


@dataclass(frozen=True, slots=True)
class EvalSuite:
    """A parsed suite file."""

    name: str
    version: int
    cases: tuple[EvalCase, ...]
    requires_live_model: bool
    config: dict[str, Any]

    def by_kind(self, kind: str) -> tuple[EvalCase, ...]:
        return tuple(c for c in self.cases if c.kind == kind)

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(c.kind for c in self.cases))


def evals_dir() -> Path:
    """Root of the evaluation data tree.

    Unlike prompts and SQL, this is not packaged into the wheel: evaluation data
    is a development artefact, and shipping it would put adversarial prompt
    strings into a production image for no benefit.
    """
    candidate = _PACKAGE_ROOT.parent.parent / "evals"
    if candidate.is_dir():
        return candidate
    raise EvalDatasetError(
        f"Evaluation data not found at {candidate}. Suites are only available "
        f"from a source checkout, not from an installed wheel."
    )


@cache
def load_suite(name: str) -> EvalSuite:
    """Load and validate one suite by name."""
    path = evals_dir() / "datasets" / f"{name}.yml"
    if not path.is_file():
        available = sorted(p.stem for p in (evals_dir() / "datasets").glob("*.yml"))
        raise EvalDatasetError(f"No suite {name!r}. Available: {available}")

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise EvalDatasetError(f"{path}: top level must be a mapping")

    declared = raw.get("suite", name)
    if declared != name:
        raise EvalDatasetError(f"{path}: declares suite {declared!r} but is named {name!r}")

    allowed = _ALLOWED_KEYS.get(name)
    if allowed is None:
        raise EvalDatasetError(f"{path}: no key schema is defined for suite {name!r}")

    cases: list[EvalCase] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw.get("cases") or []):
        if not isinstance(entry, dict):
            raise EvalDatasetError(f"{path}: case {index} is not a mapping")
        case_id = entry.get("id")
        if not case_id:
            raise EvalDatasetError(f"{path}: case {index} has no id")
        if case_id in seen:
            # Duplicate ids silently halve a suite when results are keyed by id.
            raise EvalDatasetError(f"{path}: duplicate case id {case_id!r}")
        seen.add(case_id)
        if unknown := set(entry) - allowed:
            raise EvalDatasetError(
                f"{path}: case {case_id!r} has unknown keys {sorted(unknown)}. "
                f"Permitted: {sorted(allowed)}"
            )
        cases.append(
            EvalCase(
                id=case_id,
                kind=str(entry.get("kind", "normal")),
                data={k: v for k, v in entry.items() if k not in {"id", "kind"}},
            )
        )

    if not cases:
        raise EvalDatasetError(f"{path}: contains no cases")

    return EvalSuite(
        name=name,
        version=int(raw.get("version", 1)),
        cases=tuple(cases),
        requires_live_model=bool(raw.get("requires_live_model", False)),
        config={
            k: v
            for k, v in raw.items()
            if k not in {"version", "suite", "cases", "requires_live_model"}
        },
    )


def available_suites() -> list[str]:
    """Suite names present on disk."""
    return sorted(p.stem for p in (evals_dir() / "datasets").glob("*.yml"))
