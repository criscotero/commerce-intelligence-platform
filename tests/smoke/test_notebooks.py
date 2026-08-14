"""Notebook execution smoke tests.

Notebooks rot silently: a renamed column or a changed signature breaks them and
nothing notices until someone opens one months later. These tests execute both
notebooks end to end against a fixture-loaded DuckDB warehouse, so a change that
breaks them fails the suite instead.

The charts produced here are meaningless — 12 orders — and are written to a
temporary directory so they cannot overwrite the committed ones in
``docs/assets``. What is being tested is that every cell runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from commerce_intelligence.data.warehouse import DuckDBWarehouse
from commerce_intelligence.pipelines.analytics import build_models
from commerce_intelligence.pipelines.ingest import run_ingestion
from tests.conftest import MINI_DIR

pytestmark = pytest.mark.smoke

nbformat = pytest.importorskip("nbformat", reason="requires the 'notebook' dependency group")
nbclient = pytest.importorskip("nbclient", reason="requires the 'notebook' dependency group")
pytest.importorskip("matplotlib", reason="requires the 'notebook' dependency group")

REPO_ROOT = Path(__file__).resolve().parents[2]
NOTEBOOKS = [
    REPO_ROOT / "notebooks" / "exploration" / "01_source_profile.ipynb",
    REPO_ROOT / "notebooks" / "analysis" / "02_delivery_experience.ipynb",
]


@pytest.mark.parametrize("notebook_path", NOTEBOOKS, ids=lambda p: p.name)
def test_notebook_cells_are_valid_python(notebook_path: Path) -> None:
    """Parse every code cell without starting a kernel.

    Worth having separately from the execution test because it is instant, and
    because ``jupyter nbconvert --execute`` exits 0 even when a cell raises —
    a syntax error can otherwise reach a commit looking like a clean run.
    """
    import ast

    notebook = nbformat.read(notebook_path, as_version=4)
    for index, cell in enumerate(notebook.cells):
        if cell.cell_type != "code":
            continue
        try:
            ast.parse(cell.source)
        except SyntaxError as exc:  # pragma: no cover - failure path
            pytest.fail(f"{notebook_path.name} cell {index} is not valid Python: {exc}")


@pytest.fixture(scope="module")
def fixture_duckdb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A built DuckDB warehouse on disk for the notebook kernels to open."""
    path = tmp_path_factory.mktemp("nb") / "commerce.duckdb"
    warehouse = DuckDBWarehouse(path)
    try:
        run_ingestion(warehouse, MINI_DIR)
        build_models(warehouse)
    finally:
        warehouse.close()
    return path


@pytest.mark.parametrize("notebook_path", NOTEBOOKS, ids=lambda p: p.name)
def test_notebook_executes(
    notebook_path: Path,
    fixture_duckdb: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every cell runs against a fixture warehouse without raising."""
    monkeypatch.setenv("COMMERCE_WAREHOUSE_BACKEND", "duckdb")
    monkeypatch.setenv("COMMERCE_DUCKDB_PATH", str(fixture_duckdb))
    monkeypatch.setenv("COMMERCE_ASSETS_DIR", str(tmp_path / "assets"))
    monkeypatch.setenv("MPLBACKEND", "Agg")

    notebook = nbformat.read(notebook_path, as_version=4)
    client = nbclient.NotebookClient(
        notebook,
        timeout=600,
        kernel_name="python3",
        # Run with the notebook's own directory as cwd: the notebooks address
        # docs/assets and tests/fixtures by relative path, as a human running
        # them from Jupyter would.
        resources={"metadata": {"path": str(notebook_path.parent)}},
    )
    client.execute()


def test_notebooks_are_committed_without_outputs() -> None:
    """nbstripout keeps notebook diffs reviewable; this asserts it is working.

    A notebook committed with outputs turns every re-run into a large binary
    diff. The rendered charts live in ``docs/assets`` instead, which is what the
    README embeds.
    """
    for notebook_path in NOTEBOOKS:
        notebook = nbformat.read(notebook_path, as_version=4)
        for index, cell in enumerate(notebook.cells):
            if cell.cell_type != "code":
                continue
            assert not cell.get("outputs"), (
                f"{notebook_path.name} cell {index} carries outputs; "
                "run `pre-commit run nbstripout --all-files` before committing"
            )
            assert cell.get("execution_count") is None, (
                f"{notebook_path.name} cell {index} carries an execution count"
            )


def test_charts_are_committed_for_the_readme() -> None:
    """The README embeds these; a missing file is a broken image on the front page."""
    assets = REPO_ROOT / "docs" / "assets"
    expected = {
        "f3_delay_vs_negative_reviews.png",
        "f4_state_delivery_performance.png",
        "f6_seller_gmv_vs_late_share.png",
        "f11_sentiment_confusion_matrix.png",
    }
    present = {p.name for p in assets.glob("*.png")}
    assert expected <= present, f"missing chart assets: {sorted(expected - present)}"

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for name in expected:
        assert f"docs/assets/{name}" in readme, f"{name} is not referenced by the README"


def test_asset_directory_is_overridable() -> None:
    """The mechanism that stops the smoke test overwriting the committed charts.

    Without the override the notebook writes to ``docs/assets`` unconditionally,
    and running the suite would silently replace real charts with 12-order
    fixture noise.
    """
    source = (REPO_ROOT / "notebooks" / "analysis" / "02_delivery_experience.ipynb").read_text(
        encoding="utf-8"
    )
    assert "COMMERCE_ASSETS_DIR" in source
