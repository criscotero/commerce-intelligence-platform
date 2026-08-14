"""Prompt registry: parsing, validation, and the invariants that keep it honest."""

from __future__ import annotations

import pytest

from commerce_intelligence.ai.config import get_model_registry
from commerce_intelligence.ai.prompts import PromptError, load, load_all, prompts_dir

pytestmark = pytest.mark.unit


def test_every_prompt_parses_and_validates() -> None:
    """A malformed prompt must fail CI, not a production request.

    This is the highest-value test in the file: prompts are data, and data that
    is only validated when it is used gets validated by a user.
    """
    prompts = load_all()
    assert prompts, "no prompts were discovered"
    for name, template in prompts.items():
        assert template.id, f"{name} has no id"
        assert template.version, f"{name} has no version"
        assert template.system.strip(), f"{name} has an empty system half"
        assert template.user.strip(), f"{name} has an empty user half"


def test_every_prompt_names_a_configured_task() -> None:
    """A prompt routed to a task that does not exist would fail at call time."""
    tasks = set(get_model_registry().tasks)
    for name, template in load_all().items():
        assert template.task in tasks, (
            f"{name} declares task {template.task!r}, which is not in configs/models.yml"
        )


def test_every_declared_output_schema_imports() -> None:
    """A typo in a dotted schema path is a load error, not a runtime one."""
    for name, template in load_all().items():
        if template.output_schema:
            assert template.resolved_schema() is not None, f"{name} schema did not resolve"


def test_system_half_has_no_placeholders() -> None:
    """The cacheable prefix must be byte-stable across requests.

    A placeholder in the system half would make it per-request, silently
    destroying the prompt cache while everything still appeared to work - the
    most expensive kind of regression, because nothing fails.
    """
    for name, template in load_all().items():
        assert "{" not in template.system.replace("{{", "").replace("}}", ""), (
            f"{name} has a placeholder in its system half"
        )


def test_render_rejects_missing_input() -> None:
    template = load("ask/sql_authoring.v1")
    with pytest.raises(PromptError, match="missing inputs"):
        template.render(question="x")


def test_render_rejects_undeclared_input() -> None:
    """Passing data the prompt does not declare means a call site and a template
    have drifted apart, and the data would be silently dropped."""
    template = load("ask/sql_authoring.v1")
    with pytest.raises(PromptError, match="undeclared inputs"):
        template.render(catalogue="c", question="q", row_limit="10", surprise="!")


def test_render_substitutes_into_user_half_only() -> None:
    template = load("ask/sql_authoring.v1")
    system, user = template.render(catalogue="CATALOGUE_TEXT", question="Q?", row_limit="25")
    assert "CATALOGUE_TEXT" in user
    assert "Q?" in user
    assert "CATALOGUE_TEXT" not in system
    assert "{catalogue}" not in user


def test_build_request_carries_version_metadata() -> None:
    """Prompt id and version must ride on the request, or a result cannot be
    attributed to the revision that produced it."""
    template = load("ask/sql_authoring.v1")
    request = template.build_request(catalogue="c", question="q", row_limit="10")
    assert request.prompt_id == "ask.sql_authoring"
    assert request.prompt_version == "1"
    assert request.output_schema is not None
    assert request.task == "sql_authoring"


def test_undeclared_placeholder_is_a_load_error(tmp_path) -> None:
    """A placeholder used but not declared must not reach a model."""
    bad = tmp_path / "bad.v1.md"
    bad.write_text(
        "---\n"
        "id: bad\nversion: '1'\ntask: sql_authoring\npurpose: x\ninputs: [a]\n"
        "---\n\n<<<SYSTEM>>>\nrules\n\n<<<USER>>>\n{a} and {b}\n",
        encoding="utf-8",
    )
    from commerce_intelligence.ai.prompts import _parse

    with pytest.raises(PromptError, match="used but not"):
        _parse(bad)


def test_declared_but_unused_input_is_a_load_error(tmp_path) -> None:
    """A declared input the template never uses means a caller passes data that
    is silently dropped - a real bug, and invisible without this check."""
    bad = tmp_path / "bad.v1.md"
    bad.write_text(
        "---\n"
        "id: bad\nversion: '1'\ntask: sql_authoring\npurpose: x\ninputs: [a, unused]\n"
        "---\n\n<<<SYSTEM>>>\nrules\n\n<<<USER>>>\n{a}\n",
        encoding="utf-8",
    )
    from commerce_intelligence.ai.prompts import _parse

    with pytest.raises(PromptError, match="never used"):
        _parse(bad)


def test_missing_frontmatter_is_rejected(tmp_path) -> None:
    bad = tmp_path / "bad.v1.md"
    bad.write_text("<<<SYSTEM>>>\nx\n<<<USER>>>\ny\n", encoding="utf-8")
    from commerce_intelligence.ai.prompts import _parse

    with pytest.raises(PromptError, match="frontmatter"):
        _parse(bad)


def test_prompt_files_are_versioned_in_their_filename() -> None:
    """The version in the frontmatter and the one in the filename must agree.

    Versioning is only useful if two versions can coexist on disk, and they can
    only coexist if the filename carries the version.
    """
    for path in prompts_dir().rglob("*.md"):
        if path.name == "README.md":
            continue
        stem = path.stem
        assert ".v" in stem, f"{path} is not version-suffixed"
        file_version = stem.rsplit(".v", 1)[1]
        template = load(str(path.relative_to(prompts_dir()).with_suffix("")))
        assert template.version == file_version, (
            f"{path}: frontmatter says v{template.version}, filename says v{file_version}"
        )
