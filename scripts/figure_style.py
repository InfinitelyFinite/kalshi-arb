"""Shared publication & presentation figure styling for `kalshi-arb` capstone deliverables.

Produces two synchronized variants of every empirical chart and conceptual diagram:
- **Report variant (`figures/report/`)**: Academic serif typography (`DejaVu Serif`),
  grayscale-safe line styles/markers/hatches alongside the colorblind-safe Okabe-Ito
  palette, exported as vector PDF + 300 DPI PNG.
- **Presentation variant (`figures/presentation/`)**: 16:9 widescreen (`12.8 × 7.2 in`),
  large high-contrast typography, minimal clutter, exported as PNG + SVG.

Every empirical chart is stamped with explicit Data Source and Kalshi Environment
provenance, and sensitivity charts are explicitly labeled as Sensitivity Scenarios.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.figure import Figure

# Colorblind-safe Okabe-Ito palette (also distinguishable in grayscale via luminance + hatches/linestyles)
OKABE_ITO = {
    "blue": "#0072B2",
    "orange": "#E69F00",
    "vermillion": "#D55E00",
    "bluish_green": "#009E73",
    "sky_blue": "#56B4E9",
    "reddish_purple": "#CC79A7",
    "yellow": "#F0E442",
    "black": "#111827",
    "slate": "#4B5563",
    "light_gray": "#D1D5DB",
}

PALETTE_CYCLE = [
    OKABE_ITO["blue"],
    OKABE_ITO["vermillion"],
    OKABE_ITO["bluish_green"],
    OKABE_ITO["orange"],
    OKABE_ITO["reddish_purple"],
    OKABE_ITO["sky_blue"],
]

LINESTYLES = ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1))]
MARKERS = ["o", "s", "^", "D", "v", "P"]
HATCHES = ["", "///", "...", "xxx", "\\\\\\", "+++"]


@contextmanager
def style_context(variant: str) -> Iterator[dict[str, float]]:
    """Apply consistent Matplotlib rcParams for 'report' or 'presentation' variants."""
    if variant == "presentation":
        rc = {
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica"],
            "font.size": 14,
            "axes.titlesize": 18,
            "axes.titleweight": "bold",
            "axes.labelsize": 15,
            "axes.labelweight": "bold",
            "xtick.labelsize": 13,
            "ytick.labelsize": 13,
            "legend.fontsize": 13,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.alpha": 0.28,
            "grid.linestyle": "--",
            "figure.facecolor": "white",
            "axes.facecolor": "#F8FAFC",
            "savefig.facecolor": "white",
        }
        dims = {"w": 12.8, "h": 7.2, "dpi": 200}
    else:
        rc = {
            "font.family": "serif",
            "font.serif": ["DejaVu Serif", "Times New Roman", "Computer Modern Roman"],
            "mathtext.fontset": "dejavuserif",
            "font.size": 10,
            "axes.titlesize": 11.5,
            "axes.titleweight": "bold",
            "axes.labelsize": 10.5,
            "xtick.labelsize": 9.5,
            "ytick.labelsize": 9.5,
            "legend.fontsize": 9.0,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.alpha": 0.25,
            "grid.linestyle": ":",
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "savefig.facecolor": "white",
        }
        dims = {"w": 7.2, "h": 4.6, "dpi": 300}

    with plt.rc_context(rc):
        yield dims


def stamp_provenance(
    fig: Figure,
    data_source: str,
    kalshi_env: str,
    variant: str = "report",
    sensitivity: bool = False,
    illustrative: bool = False,
    extra_note: Optional[str] = None,
) -> None:
    """Stamp explicit Data Source, Kalshi Environment, and Scenario tags on every figure."""
    parts: list[str] = []
    if illustrative:
        parts.append("CONCEPTUAL / ILLUSTRATIVE — NOT EMPIRICAL DATA")
    else:
        parts.append(f"Data Source: {data_source}")
        parts.append(f"Kalshi Env: {kalshi_env}")
    if sensitivity:
        parts.append("SENSITIVITY SCENARIO")
    if extra_note:
        parts.append(extra_note)
    text = "  |  ".join(parts)
    fs = 10.5 if variant == "presentation" else 7.8
    fig.text(
        0.99,
        0.008,
        text,
        ha="right",
        va="bottom",
        fontsize=fs,
        color="#374151",
        style="italic",
        bbox=dict(boxstyle="round,pad=0.22", facecolor="#F3F4F6", edgecolor="#D1D5DB", linewidth=0.6),
    )


def render_empty_state(
    ax: plt.Axes,
    title: str,
    message: str,
    variant: str = "report",
) -> None:
    """Render an informative, publication-clean empty-state panel when 0 opportunities exist."""
    ax.set_facecolor("#F9FAFB")
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(True)
        spine.set_color("#9CA3AF")
        spine.set_linestyle("--")
    ax.set_title(title, pad=10)
    fs = 14 if variant == "presentation" else 10
    ax.text(
        0.5,
        0.5,
        message,
        ha="center",
        va="center",
        transform=ax.transAxes,
        fontsize=fs,
        color="#374151",
        bbox=dict(boxstyle="round,pad=0.6", facecolor="white", edgecolor="#D1D5DB", linewidth=1.0),
    )


def save_dual_variants(
    fig_id: str,
    draw_fn: Callable[[str, dict[str, float]], Figure],
    report_dir: Path,
    pres_dir: Path,
) -> dict[str, str]:
    """Generate and export both Report (PDF + 300 DPI PNG) and Presentation (16:9 PNG + SVG) variants."""
    report_dir.mkdir(parents=True, exist_ok=True)
    pres_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}

    for variant in ("report", "presentation"):
        with style_context(variant) as dims:
            fig = draw_fn(variant, dims)
            if variant == "report":
                pdf_p = report_dir / f"{fig_id}.pdf"
                png_p = report_dir / f"{fig_id}.png"
                fig.savefig(pdf_p, bbox_inches="tight")
                fig.savefig(png_p, dpi=300, bbox_inches="tight")
                paths["report_pdf"] = str(pdf_p)
                paths["report_png"] = str(png_p)
            else:
                png_p = pres_dir / f"{fig_id}.png"
                svg_p = pres_dir / f"{fig_id}.svg"
                fig.savefig(png_p, dpi=200, bbox_inches="tight")
                fig.savefig(svg_p, bbox_inches="tight")
                paths["presentation_png"] = str(png_p)
                paths["presentation_svg"] = str(svg_p)
            plt.close(fig)

    return paths

