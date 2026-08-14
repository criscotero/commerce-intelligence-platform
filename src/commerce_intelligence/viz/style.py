"""Shared chart styling.

The palette and chrome live here rather than in the notebooks so that the two
notebooks cannot drift apart, and so the colour choices are testable. Notebooks
stay thin: they query, they call ``apply_style()``, they plot.

The palette is a validated categorical set — adjacent pairs clear a CVD ΔE of 8
and a normal-vision ΔE of 15 on the light surface. Two rules follow from that
validation and are enforced by how this module is written:

* **Only the first three categorical slots are safe for scatter/bubble charts.**
  Those forms compare every pair of series, not just adjacent ones, and past
  three slots the full set cannot clear the floors. :func:`categorical` refuses
  to hand out a fourth colour for an all-pairs form.
* **Sequential encoding is one hue, light to dark.** Never a rainbow, never a
  hue shift for magnitude.

Most charts here need no categorical colour at all: a single measure over an
ordered axis is one hue plus direct labels, which is both clearer and immune to
the whole problem.
"""

from __future__ import annotations

from typing import Any

# --- Categorical slots (light surface). Fixed order; never cycled. ----------
CATEGORICAL: tuple[str, ...] = (
    "#2a78d6",  # 1 blue
    "#eb6834",  # 2 orange
    "#1baf7a",  # 3 aqua
    "#eda100",  # 4 yellow
    "#e87ba4",  # 5 magenta
    "#008300",  # 6 green
    "#4a3aa7",  # 7 violet
    "#e34948",  # 8 red
)

#: Slots that survive an all-pairs comparison (scatter, bubble, choropleth).
ALL_PAIRS_SAFE_SLOTS = 3

# --- Sequential ramp: one hue, light -> dark. -------------------------------
SEQUENTIAL: tuple[str, ...] = (
    "#cde2fb",
    "#b7d3f6",
    "#9ec5f4",
    "#86b6ef",
    "#6da7ec",
    "#5598e7",
    "#3987e5",
    "#2a78d6",
    "#256abf",
    "#1c5cab",
    "#184f95",
    "#104281",
    "#0d366b",
)

# --- Status colours. Reserved; never reused as a series colour. -------------
STATUS: dict[str, str] = {
    "good": "#0ca30c",
    "warning": "#fab219",
    "serious": "#ec835a",
    "critical": "#d03b3b",
}

# --- Chrome and ink ---------------------------------------------------------
SURFACE = "#fcfcfb"
INK_PRIMARY = "#0b0b0b"
INK_SECONDARY = "#52514e"
INK_MUTED = "#898781"
GRIDLINE = "#e1e0d9"
AXIS = "#c3c2b7"


def categorical(n: int, *, all_pairs: bool = False) -> list[str]:
    """Return the first ``n`` categorical colours, in fixed slot order.

    ``all_pairs=True`` declares a chart form where every series is compared
    against every other (scatter, bubble, choropleth) rather than only against
    its neighbours. Those forms are capped at
    :data:`ALL_PAIRS_SAFE_SLOTS`; asking for more raises rather than silently
    returning a pair that two readers in twenty cannot tell apart. Fold the
    tail into "Other", or facet into small multiples.
    """
    limit = ALL_PAIRS_SAFE_SLOTS if all_pairs else len(CATEGORICAL)
    if n > limit:
        form = "all-pairs (scatter/bubble/choropleth)" if all_pairs else "categorical"
        raise ValueError(
            f"{n} series requested for a {form} chart, but only {limit} slots validate. "
            "Fold the tail into 'Other' or facet into small multiples."
        )
    return list(CATEGORICAL[:n])


def sequential(n: int, *, ordinal: bool = False) -> list[str]:
    """Return ``n`` evenly spaced steps of the single-hue sequential ramp.

    ``ordinal=True`` is for discrete ordered marks (tiers, buckets) rather than
    continuous magnitude: it starts partway up the ramp so the lightest mark
    still clears 2:1 against the surface. Continuous heatmaps may use the full
    range, where near-white legitimately means "near zero".
    """
    if n < 1:
        raise ValueError("n must be at least 1")
    ramp = SEQUENTIAL[3:] if ordinal else SEQUENTIAL
    if n == 1:
        return [ramp[len(ramp) // 2]]
    step = (len(ramp) - 1) / (n - 1)
    return [ramp[round(i * step)] for i in range(n)]


def apply_style() -> None:
    """Set matplotlib rcParams to the chart chrome.

    Recessive grid and axes, text in ink tokens rather than series colours, no
    top/right spines. Called once per notebook.
    """
    import matplotlib as mpl

    mpl.rcParams.update(
        {
            "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "savefig.bbox": "tight",
            "savefig.dpi": 144,
            "figure.dpi": 110,
            "font.size": 10,
            "text.color": INK_PRIMARY,
            "axes.labelcolor": INK_SECONDARY,
            "axes.edgecolor": AXIS,
            "axes.titlecolor": INK_PRIMARY,
            "axes.titlesize": 12,
            "axes.titleweight": "600",
            "axes.titlelocation": "left",
            "axes.titlepad": 12,
            "axes.labelsize": 10,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "axes.axisbelow": True,
            "grid.color": GRIDLINE,
            "grid.linewidth": 0.8,
            "xtick.color": INK_MUTED,
            "ytick.color": INK_MUTED,
            "xtick.labelcolor": INK_SECONDARY,
            "ytick.labelcolor": INK_SECONDARY,
            "xtick.labelsize": 9,
            "ytick.labelsize": 9,
            "legend.frameon": False,
            "legend.fontsize": 9,
            # mpl.cycler exists at runtime; the bundled stubs omit it.
            "axes.prop_cycle": mpl.cycler(color=list(CATEGORICAL)),  # type: ignore[attr-defined]
        }
    )


def caption(ax: Any, text: str) -> None:
    """Attach a source/caveat line beneath a chart.

    Every chart in this project carries its scope and claim type. A chart that
    travels without them is the mechanism by which an association becomes a
    causal claim in someone else's slide deck.
    """
    ax.annotate(
        text,
        xy=(0, 0),
        xytext=(0, -42),
        xycoords="axes fraction",
        textcoords="offset points",
        ha="left",
        va="top",
        fontsize=8,
        color=INK_MUTED,
        annotation_clip=False,
    )
