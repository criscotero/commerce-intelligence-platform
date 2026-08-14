"""Chart styling shared by the notebooks.

Importing this package requires the ``notebook`` dependency group
(``uv sync --all-groups``). Nothing in the runtime package imports it, so the
API image and the CLI stay free of matplotlib.
"""

from commerce_intelligence.viz.style import (
    ALL_PAIRS_SAFE_SLOTS,
    CATEGORICAL,
    SEQUENTIAL,
    STATUS,
    apply_style,
    caption,
    categorical,
    sequential,
)

__all__ = [
    "ALL_PAIRS_SAFE_SLOTS",
    "CATEGORICAL",
    "SEQUENTIAL",
    "STATUS",
    "apply_style",
    "caption",
    "categorical",
    "sequential",
]
