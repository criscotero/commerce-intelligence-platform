"""The prompt registry.

Loads the versioned templates under ``prompts/``, validates their frontmatter,
and renders them with strict placeholder checking in both directions.

Strictness is the point. Two failure modes cost real debugging time in systems
like this:

* a renamed variable leaves a literal ``{catalogue}`` in the prompt, and the
  model dutifully answers a question about a placeholder;
* a template gains a placeholder that no call site fills, and it silently
  ``KeyError``s in production on a code path that was never exercised.

Both are caught here - the first by requiring every declared input to be
supplied, the second by requiring every placeholder to be declared. Both are
load-time or render-time errors, and :func:`load_all` in the test suite walks
every file so a malformed prompt fails CI rather than a request.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from commerce_intelligence.ai.llm.models import LLMRequest, new_request_id

_FRONTMATTER_RE = re.compile(r"\A---\n(?P<meta>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL)
_SYSTEM_MARK = "<<<SYSTEM>>>"
_USER_MARK = "<<<USER>>>"

# Matches a single-brace placeholder but not a doubled one, so a prompt that
# needs a literal brace can escape it as {{ }} the way str.format does.
_PLACEHOLDER_RE = re.compile(r"(?<!\{)\{([a-z_][a-z0-9_]*)\}(?!\})")

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class PromptError(Exception):
    """A prompt file is malformed, missing, or rendered with the wrong inputs."""


class PromptTemplate(BaseModel):
    """One loaded prompt file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    version: str
    task: str
    purpose: str
    inputs: list[str]
    output_schema: str | None = None
    notes: str | None = None

    system: str
    user: str
    path: Path = Field(exclude=True)

    def render(self, **values: Any) -> tuple[str, str]:
        """Render the system and user halves.

        Only the user half is interpolated. The system half is byte-stable by
        construction - which is what lets it be marked cacheable, and what keeps
        untrusted content out of the half that carries the instructions.
        """
        supplied = set(values)
        declared = set(self.inputs)
        if missing := declared - supplied:
            raise PromptError(f"{self.id} v{self.version}: missing inputs {sorted(missing)}")
        if extra := supplied - declared:
            raise PromptError(
                f"{self.id} v{self.version}: undeclared inputs {sorted(extra)}. "
                f"Add them to the file's `inputs:` list if they are intentional."
            )
        try:
            user = self.user.format(**values)
        except KeyError as exc:  # pragma: no cover - guarded by _validate at load
            raise PromptError(f"{self.id} v{self.version}: unfilled placeholder {exc}") from exc
        return self.system, user

    def build_request(
        self,
        *,
        output_schema: type[BaseModel] | None = None,
        request_id: str | None = None,
        metadata: dict[str, str] | None = None,
        **values: Any,
    ) -> LLMRequest:
        """Render and wrap into an :class:`LLMRequest` ready for the client."""
        system, user = self.render(**values)
        return LLMRequest(
            task=self.task,
            system=system,
            user=user,
            prompt_id=self.id,
            prompt_version=self.version,
            output_schema=output_schema or self.resolved_schema(),
            request_id=request_id or new_request_id(),
            metadata=metadata or {},
        )

    def resolved_schema(self) -> type[BaseModel] | None:
        """Import the model named by ``output_schema``, if the file declares one."""
        if not self.output_schema:
            return None
        module_path, _, attr = self.output_schema.rpartition(".")
        if not module_path:
            raise PromptError(f"{self.id}: output_schema must be a dotted path, got {attr!r}")
        import importlib

        try:
            module = importlib.import_module(module_path)
            schema = getattr(module, attr)
        except (ImportError, AttributeError) as exc:
            raise PromptError(
                f"{self.id}: cannot import output_schema {self.output_schema}"
            ) from exc
        if not (isinstance(schema, type) and issubclass(schema, BaseModel)):
            raise PromptError(f"{self.id}: {self.output_schema} is not a Pydantic model")
        return schema


def prompts_dir() -> Path:
    """Root of the prompt tree, packaged or in-tree.

    Mirrors :func:`commerce_intelligence.config.paths.sql_dir` - the wheel
    force-includes ``prompts/`` as ``_prompts``, so both layouts resolve.
    """
    packaged = _PACKAGE_ROOT / "_prompts"
    if packaged.is_dir():
        return packaged
    source = _PACKAGE_ROOT.parent.parent / "prompts"
    if source.is_dir():
        return source
    raise PromptError(f"Prompt directory not found. Looked in {packaged} and {source}.")


def _parse(path: Path) -> PromptTemplate:
    raw = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(raw)
    if match is None:
        raise PromptError(f"{path}: missing or malformed YAML frontmatter")

    meta = yaml.safe_load(match.group("meta")) or {}
    body = match.group("body")

    if _SYSTEM_MARK not in body or _USER_MARK not in body:
        raise PromptError(f"{path}: body must contain both {_SYSTEM_MARK} and {_USER_MARK}")
    if body.index(_SYSTEM_MARK) > body.index(_USER_MARK):
        raise PromptError(f"{path}: {_SYSTEM_MARK} must precede {_USER_MARK}")

    _, _, after_system = body.partition(_SYSTEM_MARK)
    system, _, user = after_system.partition(_USER_MARK)

    template = PromptTemplate(**meta, system=system.strip(), user=user.strip(), path=path)
    _validate(template)
    return template


def _validate(template: PromptTemplate) -> None:
    """Check placeholders against declared inputs, in both directions."""
    declared = set(template.inputs)
    used = set(_PLACEHOLDER_RE.findall(template.user))

    if undeclared := used - declared:
        raise PromptError(
            f"{template.path}: placeholders {sorted(undeclared)} are used but not "
            f"declared in `inputs:`"
        )
    if unused := declared - used:
        raise PromptError(
            f"{template.path}: inputs {sorted(unused)} are declared but never used. "
            f"A declared-but-unused input means a call site is passing data the "
            f"prompt silently drops."
        )
    # The system half is meant to be stable across requests; a placeholder there
    # would make it per-request and silently break prompt caching.
    if system_placeholders := set(_PLACEHOLDER_RE.findall(template.system)):
        raise PromptError(
            f"{template.path}: the system half contains placeholders "
            f"{sorted(system_placeholders)}. It must be byte-stable so it can be "
            f"cached; move per-request content into the user half."
        )


@cache
def load(prompt_path: str) -> PromptTemplate:
    """Load one prompt by path relative to ``prompts/``, e.g. ``ask/sql_authoring.v1``.

    The ``.md`` suffix is optional so call sites read as identifiers.
    """
    name = prompt_path if prompt_path.endswith(".md") else f"{prompt_path}.md"
    path = prompts_dir() / name
    if not path.is_file():
        raise PromptError(f"Prompt not found: {path}")
    return _parse(path)


def load_all() -> dict[str, PromptTemplate]:
    """Every prompt in the tree, keyed by relative path without suffix.

    Used by the test suite to assert that all of them parse and validate, so a
    broken prompt is a CI failure rather than a 500 on a code path nobody
    exercised locally.
    """
    root = prompts_dir()
    return {
        str(path.relative_to(root).with_suffix("")): _parse(path)
        for path in sorted(root.rglob("*.md"))
        if path.name != "README.md"
    }
