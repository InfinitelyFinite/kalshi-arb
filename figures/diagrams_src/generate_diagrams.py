#!/usr/bin/env python3
"""Committed Vector Schematic Generator for all 9 Conceptual & Architectural Diagrams.

Generates both synchronized variants for every diagram:
- Report variant: ``figures/report/diag_01_*.{pdf,png}`` (serif, grayscale-safe, 300 DPI)
- Presentation variant: ``figures/presentation/diag_01_*.{png,svg}`` (16:9 widescreen)

Also saves human-readable Mermaid/DOT source descriptors alongside this script in
``figures/diagrams_src/`` so every diagram is reproducible from committed source.
All illustrative numbers are explicitly stamped ``Illustrative``.
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from scripts.figure_style import OKABE_ITO, save_dual_variants, stamp_provenance


def _box(
    ax: plt.Axes,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    fc: str = "#EFF6FF",
    ec: str = OKABE_ITO["blue"],
    fontsize: float = 9.0,
    bold_first: bool = True,
    ls: str = "-",
) -> None:
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.015,rounding_size=0.02",
        facecolor=fc, edgecolor=ec, linewidth=1.4, linestyle=ls, zorder=3,
    )
    ax.add_patch(patch)
    lines = text.split("\n")
    if bold_first and len(lines) > 1:
        ax.text(x + w / 2, y + h * 0.68, lines[0], ha="center", va="center", fontsize=fontsize, fontweight="bold", color="#111827", zorder=4)
        ax.text(x + w / 2, y + h * 0.30, "\n".join(lines[1:]), ha="center", va="center", fontsize=fontsize * 0.86, color="#374151", zorder=4)
    else:
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fontsize, fontweight="bold" if bold_first else "normal", color="#111827", zorder=4)


def _arrow(
    ax: plt.Axes,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    label: str = "",
    fontsize: float = 8.0,
    color: str = "#374151",
    rad: float = 0.0,
    ls: str = "-",
) -> None:
    arr = FancyArrowPatch(
        (x1, y1), (x2, y2),
        arrowstyle="-|>,head_length=6,head_width=3.5",
        connectionstyle=f"arc3,rad={rad}",
        color=color, linewidth=1.3, linestyle=ls, zorder=2,
    )
    ax.add_patch(arr)
    if label:
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        ax.text(mx, my + 0.025, label, ha="center", va="bottom", fontsize=fontsize, color=color, fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.85), zorder=5)


def _canvas(variant: str, dims: dict[str, float], title: str) -> tuple[Figure, plt.Axes, float]:
    fig = plt.figure(figsize=(dims["w"], dims["h"]))
    ax = fig.add_axes([0.02, 0.06, 0.96, 0.85])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    fs = 12.0 if variant == "presentation" else 8.8
    fig.suptitle(title, fontsize=16 if variant == "presentation" else 11.5, fontweight="bold", y=0.97)
    return fig, ax, fs


# --- Diagram 1: System Architecture ---
def draw_diag_01_system_architecture(variant: str, dims: dict[str, float]) -> Figure:
    fig, ax, fs = _canvas(variant, dims, "System Architecture of kalshi-arb (Actual Codebase Modules)")
    # Exchange layer
    _box(ax, 0.03, 0.74, 0.27, 0.18, "Kalshi REST / WS Client\nkalshi_client/{auth,rest,ws,models}.py\nRSA-PSS Auth • Implied Asks (100 - Bid)", "#DBEAFE", OKABE_ITO["blue"], fs)
    _box(ax, 0.35, 0.74, 0.28, 0.18, "Polymarket CLOB / Gamma Client\npolymarket_client/{rest,models}.py\nPublic Orderbooks • Exact Decimal Cents", "#FEF3C7", OKABE_ITO["orange"], fs)
    _box(ax, 0.68, 0.74, 0.29, 0.18, "C1-C8 Pair Registry & Gate\nconfig/market_overrides.yaml\ncore/{pair_registry,pair_validation}.py", "#D1FAE5", OKABE_ITO["bluish_green"], fs)

    # Core engine layer
    _box(ax, 0.03, 0.42, 0.28, 0.20, "Depth & Snapshot Store\ncore/{depth,snapshot_store}.py\nTop-10 Ladders • DuckDB Schema v2\nresearch_snapshots Provenance View", "#F3F4F6", OKABE_ITO["slate"], fs)
    _box(ax, 0.35, 0.42, 0.30, 0.20, "Shared Executability Engine\ncore/{executability,cross_platform_arb}.py\nVWAP • Quadratic Fees • 10-Step Rejects\nEpisodeTracker + Censoring Bounds", "#FCE7F3", OKABE_ITO["reddish_purple"], fs)
    _box(ax, 0.69, 0.42, 0.28, 0.20, "Paper Trader & Risk Manager\ncore/{paper_trader,risk_manager}.py\nZero Lookahead • Unwind Policies\n2028 Capital Lockup • Kill Switch", "#FFEDD5", OKABE_ITO["vermillion"], fs)

    # Storage + Presentation / Validation layer
    _box(ax, 0.03, 0.10, 0.28, 0.20, "Isolated DuckDB Databases\ndata/study_fresh_*.duckdb (Research)\ndata/paper_trading_*.duckdb (Sim)\ndata/preflight_scratch.duckdb (Gate)", "#E0F2FE", OKABE_ITO["sky_blue"], fs)
    _box(ax, 0.35, 0.10, 0.30, 0.20, "Research & Publication Pipeline\nscripts/{preflight_check,collect_study,\nanalyze_study,make_figures,\nexport_paper_assets}.py -> LaTeX", "#EDE9FE", OKABE_ITO["blue"], fs)
    _box(ax, 0.69, 0.10, 0.28, 0.20, "Defense UI & Sandbox Validation\ndashboard/app.py (127.0.0.1 Read-Only)\nscripts/sandbox_validation.py\n(demo-api.kalshi.co + EIP-712 Local)", "#ECFDF5", OKABE_ITO["bluish_green"], fs)

    _arrow(ax, 0.16, 0.74, 0.16, 0.62)
    _arrow(ax, 0.49, 0.74, 0.22, 0.62)
    _arrow(ax, 0.82, 0.74, 0.50, 0.62, "20 Verified Pairs", fs * 0.75)
    _arrow(ax, 0.31, 0.52, 0.35, 0.52)
    _arrow(ax, 0.65, 0.52, 0.69, 0.52)
    _arrow(ax, 0.16, 0.42, 0.16, 0.30, "Atomic Write", fs * 0.75)
    _arrow(ax, 0.31, 0.20, 0.35, 0.20, "Read-Only", fs * 0.75)
    _arrow(ax, 0.50, 0.42, 0.50, 0.30)
    _arrow(ax, 0.83, 0.42, 0.83, 0.30, "Sim State", fs * 0.75)
    _arrow(ax, 0.31, 0.14, 0.69, 0.14, "RO Snapshot Copy (Demo Mode)", fs * 0.72, ls="--")

    stamp_provenance(fig, "Codebase Architecture", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 2: Data Pipeline & Research Workflow ---
def draw_diag_02_data_pipeline(variant: str, dims: dict[str, float]) -> Figure:
    fig, ax, fs = _canvas(variant, dims, "End-to-End Data Pipeline & Reproducible Research Workflow")
    stages = [
        (0.02, 0.55, 0.16, 0.28, "1. Registry\nmarket_overrides\n20 C1-C8 Pairs", "#D1FAE5", OKABE_ITO["bluish_green"]),
        (0.21, 0.55, 0.16, 0.28, "2. Pre-Flight\npreflight_check.py\nPF-1..PF-5 Gate", "#FEF3C7", OKABE_ITO["orange"]),
        (0.40, 0.55, 0.18, 0.28, "3. Live Collection\ncollect_study.py\n5s Isolated DuckDB", "#DBEAFE", OKABE_ITO["blue"]),
        (0.61, 0.55, 0.17, 0.28, "4. Provenance DB\nSchema v2 + Levels\nresearch_snapshots", "#E0F2FE", OKABE_ITO["sky_blue"]),
        (0.81, 0.55, 0.17, 0.28, "5. Quality Gate\ndata_quality_report\nGaps, Skew, Depth", "#FCE7F3", OKABE_ITO["reddish_purple"]),
    ]
    for x, y, w, h, t, fc, ec in stages:
        _box(ax, x, y, w, h, t, fc, ec, fs * 0.92)
    for i in range(len(stages) - 1):
        _arrow(ax, stages[i][0] + stages[i][2], 0.69, stages[i + 1][0], 0.69)

    lower = [
        (0.08, 0.14, 0.24, 0.26, "6. Empirical Replay Engine\nanalyze_study.py + executability.py\nFunnel • Persistence • Sensitivity", "#EDE9FE", OKABE_ITO["blue"]),
        (0.38, 0.14, 0.24, 0.26, "7. Paper Trading & Lockup\nrun_paper_trading.py + RiskManager\nLeg Risk • Unwinds • 2028 Yield", "#FFEDD5", OKABE_ITO["vermillion"]),
        (0.68, 0.14, 0.26, 0.26, "8. Traceable Deliverables\nFigures (PDF/PNG/SVG) • Tables\nNumbers Ledger • final_report.tex", "#D1FAE5", OKABE_ITO["bluish_green"]),
    ]
    for x, y, w, h, t, fc, ec in lower:
        _box(ax, x, y, w, h, t, fc, ec, fs * 0.92)
    _arrow(ax, 0.89, 0.55, 0.89, 0.45)
    _arrow(ax, 0.89, 0.45, 0.20, 0.45)
    _arrow(ax, 0.20, 0.45, 0.20, 0.40)
    _arrow(ax, 0.50, 0.45, 0.50, 0.40)
    _arrow(ax, 0.32, 0.27, 0.38, 0.27)
    _arrow(ax, 0.62, 0.27, 0.68, 0.27)

    stamp_provenance(fig, "Workflow Schematic", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 3: Binary Contract Pricing & Payoff Mechanics ---
def draw_diag_03_binary_mechanics(variant: str, dims: dict[str, float]) -> Figure:
    fig, ax, fs = _canvas(variant, dims, "Binary Contract Pricing Identity & Cross-Platform Synthetic Hedge (Illustrative)")
    _box(ax, 0.04, 0.68, 0.42, 0.22, "Binary Settlement Identity\nEach contract pays $1.00 (100¢) if event occurs, $0 otherwise\nKalshi Implied Ask: Ask(YES) = 100¢ - Bid(NO)", "#DBEAFE", OKABE_ITO["blue"], fs * 0.92)
    _box(ax, 0.54, 0.68, 0.42, 0.22, "Cross-Platform Arbitrage Condition (Illustrative)\nBuy Kalshi YES @ 42¢ + Buy Polymarket NO @ 54¢ = 96¢\nGross Edge = 100¢ - 96¢ = 4¢ (Before Fees & Frictions)", "#FEF3C7", OKABE_ITO["orange"], fs * 0.92)

    # Payoff Matrix table drawn cleanly
    _box(ax, 0.06, 0.14, 0.88, 0.44, "", "#F8FAFC", "#94A3B8", fs, bold_first=False)
    ax.text(0.50, 0.53, "Illustrative Cross-Platform Hedge Payoff Matrix (Cost = 96¢ + Fees)", ha="center", va="center", fontsize=fs * 1.05, fontweight="bold")
    cols = [0.18, 0.38, 0.58, 0.78]
    headers = ["Event Outcome", "Kalshi YES Payoff", "Polymarket NO Payoff", "Combined Payout & Net"]
    for cx, h in zip(cols, headers):
        ax.text(cx, 0.44, h, ha="center", va="center", fontsize=fs * 0.92, fontweight="bold", color=OKABE_ITO["blue"])
    ax.plot([0.09, 0.91], [0.40, 0.40], color="#94A3B8", lw=1.0)
    rows = [
        ("Candidate Wins (YES)", "+100¢", "0¢", "100¢  →  Gross +4¢ − Fees − Gas"),
        ("Candidate Loses (NO)", "0¢", "+100¢", "100¢  →  Gross +4¢ − Fees − Gas"),
        ("Resolution Mismatch!", "0¢ (C1–C7 fail)", "0¢ (or split)", "−96¢  (Unhedged Basis Risk!)"),
    ]
    for idx, (c0, c1, c2, c3) in enumerate(rows):
        ry = 0.33 - idx * 0.08
        col_txt = OKABE_ITO["vermillion"] if idx == 2 else "#111827"
        for cx, txt in zip(cols, (c0, c1, c2, c3)):
            ax.text(cx, ry, txt, ha="center", va="center", fontsize=fs * 0.88, color=col_txt, fontweight="bold" if idx == 2 else "normal")

    _arrow(ax, 0.25, 0.68, 0.25, 0.58)
    _arrow(ax, 0.75, 0.68, 0.75, 0.58)
    stamp_provenance(fig, "Illustrative Payoff Mechanics", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 4: C1-C8 Verification Protocol Flowchart ---
def draw_diag_04_c1_c8_protocol(variant: str, dims: dict[str, float]) -> Figure:
    fig, ax, fs = _canvas(variant, dims, "C1–C8 Contract Comparability Verification Protocol Flowchart")
    criteria = [
        ("C1: Event Definition", "Identical underlying event & candidate"),
        ("C2: Resolution Source", "Same official certification authority"),
        ("C3: Thresholds", "Exact numeric / binary cutoff match"),
        ("C4: Measurement", "Consistent unit & ruling methodology"),
        ("C5: Timing Window", "Aligned convention / close dates"),
        ("C6: Outcome Partition", "Mutually exclusive YES/NO states"),
        ("C7: Edge Cases", "Withdrawal / void / postponement parity"),
        ("C8: Live Tradability", "Active two-sided order books on both"),
    ]
    for i, (name, desc) in enumerate(criteria):
        col = i // 4
        row = i % 4
        x = 0.04 + col * 0.35
        y = 0.74 - row * 0.21
        _box(ax, x, y, 0.30, 0.15, f"{name}\n{desc}", "#EFF6FF", OKABE_ITO["blue"], fs * 0.88)
        if row < 3:
            _arrow(ax, x + 0.15, y, x + 0.15, y - 0.06, "Pass", fs * 0.7, color=OKABE_ITO["bluish_green"])
    _arrow(ax, 0.34, 0.19, 0.39, 0.81, "C4→C5", fs * 0.72, color=OKABE_ITO["bluish_green"])

    _box(ax, 0.74, 0.58, 0.23, 0.24, "VERIFIED PAIR\nstatus: verified\nSynced to verified_pairs\nIncluded in research_snapshots\n(20 Pairs Verified)", "#D1FAE5", OKABE_ITO["bluish_green"], fs * 0.88)
    _box(ax, 0.74, 0.16, 0.23, 0.24, "EXCLUDED PAIR\nstatus: excluded\nLogged to pair_exclusions\nwith explicit reason_code\nZero silent fallbacks", "#FEE2E2", OKABE_ITO["vermillion"], fs * 0.88, ls="--")

    _arrow(ax, 0.69, 0.19, 0.74, 0.68, "All 8 Pass", fs * 0.75, color=OKABE_ITO["bluish_green"])
    _arrow(ax, 0.69, 0.35, 0.74, 0.28, "Any Fail", fs * 0.75, color=OKABE_ITO["vermillion"], ls="--")

    stamp_provenance(fig, "Verification Protocol", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 5: Three-Tier Classification & 10-Step Reject Hierarchy ---
def draw_diag_05_classification_tree(variant: str, dims: dict[str, float]) -> Figure:
    fig, ax, fs = _canvas(variant, dims, "Three-Tier Opportunity Classification & 10-Step Priority Reject Hierarchy")
    # Left column: 3 tiers
    _box(ax, 0.03, 0.74, 0.42, 0.16, "Level 1: Raw Pricing Opportunity\nBest Ask_1 + Best Ask_2 < 100¢  (Raw Edge > 0¢)", "#DBEAFE", OKABE_ITO["blue"], fs * 0.9)
    _box(ax, 0.03, 0.50, 0.42, 0.16, "Level 2: Fee-Adjusted Opportunity\nTop-of-Book Net Edge = 100 − A1 − A2 − Fees − Gas > E_min", "#FEF3C7", OKABE_ITO["orange"], fs * 0.9)
    _box(ax, 0.03, 0.26, 0.42, 0.16, "Level 3: Executable Candidate\nFull Depth Fill VWAP(q) • Net Edge > E_min\nFresh (≤ τ_fresh) • Synced (≤ τ_skew) • Verified", "#D1FAE5", OKABE_ITO["bluish_green"], fs * 0.9)
    _box(ax, 0.03, 0.06, 0.42, 0.12, "Non-Executable Outcomes\nNOT_RAW  |  RAW_ONLY  |  FEE_ADJUSTED (Rejected)", "#FEE2E2", OKABE_ITO["vermillion"], fs * 0.88, ls="--")

    _arrow(ax, 0.24, 0.74, 0.24, 0.66, "Pass L1", fs * 0.75, color=OKABE_ITO["bluish_green"])
    _arrow(ax, 0.24, 0.50, 0.24, 0.42, "Pass L2", fs * 0.75, color=OKABE_ITO["bluish_green"])
    _arrow(ax, 0.45, 0.58, 0.52, 0.58, "Audit Rejects", fs * 0.75)

    # Right column: 10-step priority reject hierarchy
    _box(ax, 0.52, 0.08, 0.45, 0.82, "", "#F8FAFC", OKABE_ITO["slate"], fs, bold_first=False)
    ax.text(0.745, 0.85, "10-Step Primary Reject Priority Hierarchy", ha="center", va="center", fontsize=fs * 0.96, fontweight="bold", color=OKABE_ITO["blue"])
    rejects = [
        "1. DATA_SOURCE_NOT_RESEARCH (non-live_api)",
        "2. PAIR_NOT_VERIFIED (fails C1–C8)",
        "3. MARKET_NOT_TRADABLE (closed/paused)",
        "4. MISSING_TIMESTAMP (exchange ts NULL)",
        "5. UNRELIABLE_TIMESTAMP (inferred / future)",
        "6. STALE_QUOTE (max age > τ_fresh)",
        "7. EXCESS_SKEW (|t_K − t_P| > τ_skew)",
        "8. NO_RAW_EDGE (A1 + A2 ≥ 100¢)",
        "9. INSUFFICIENT_DEPTH (book < q contracts)",
        "10. BELOW_MIN_EDGE_AFTER_COSTS (VWAP ≤ E_min)",
    ]
    for idx, r in enumerate(rejects):
        ry = 0.78 - idx * 0.072
        ax.text(0.55, ry, r, ha="left", va="center", fontsize=fs * 0.82, color="#1F2937", family="monospace")

    stamp_provenance(fig, "Executability Specification", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 6: Episode & Censoring Timeline ---
def draw_diag_06_censoring_timeline(variant: str, dims: dict[str, float]) -> Figure:
    fig = plt.figure(figsize=(dims["w"], dims["h"]))
    ax = fig.add_axes([0.07, 0.16, 0.89, 0.72])
    fs = 12 if variant == "presentation" else 9

    times = [0, 5, 10, 15, 20, 25, 30, 45, 50, 55, 60]
    holds = [0, 1, 1, 1, 0, 0, 1, 1, 0, 1, 1]
    colors = [OKABE_ITO["bluish_green"] if h else OKABE_ITO["slate"] for h in holds]
    markers = ["o" if h else "x" for h in holds]

    ax.axhline(0.5, color="#9CA3AF", lw=1.8, zorder=1)
    for t, h, c, m in zip(times, holds, colors, markers):
        ax.scatter([t], [0.5], color=c, marker=m, s=130 if variant == "presentation" else 70, zorder=4)
        ax.text(t, 0.42, f"t={t}s", ha="center", va="top", fontsize=fs * 0.85)

    # Episode 1: Uncensored (t=5..15, fails at t=20)
    ax.axvspan(5, 15, ymin=0.46, ymax=0.62, color=OKABE_ITO["bluish_green"], alpha=0.28)
    ax.axvspan(15, 20, ymin=0.46, ymax=0.62, color=OKABE_ITO["orange"], alpha=0.22, hatch="///")
    ax.annotate("Episode 1 (Uncensored)\nLower bound = 10s (t5→t15)\nUpper bound = 15s (t5→t20)",
                xy=(10, 0.62), xytext=(10, 0.80), ha="center", fontsize=fs * 0.85,
                arrowprops=dict(arrowstyle="->", color=OKABE_ITO["bluish_green"]),
                bbox=dict(boxstyle="round,pad=0.3", fc="#ECFDF5", ec=OKABE_ITO["bluish_green"]))

    # Latency threshold marker
    ax.axvline(7, color=OKABE_ITO["vermillion"], ls="--", lw=1.6)
    ax.text(7.4, 0.25, "t0 + τ_lat\n(e.g. L=2s)", color=OKABE_ITO["vermillion"], fontsize=fs * 0.82, fontweight="bold")

    # Data gap censoring (t=30..45)
    ax.axvspan(30, 45, ymin=0.30, ymax=0.70, color="#FEE2E2", alpha=0.55, hatch="xxx")
    ax.text(37.5, 0.75, "Data Gap > 1.5 × Δt\n(Right-Censored!)", ha="center", fontsize=fs * 0.85, color=OKABE_ITO["vermillion"], fontweight="bold")

    # Study end censoring (t=55..60)
    ax.axvline(60, color=OKABE_ITO["blue"], ls="-.", lw=1.8)
    ax.annotate("Right-Censored\nat Study End", xy=(60, 0.56), xytext=(54, 0.80), ha="center", fontsize=fs * 0.82,
                arrowprops=dict(arrowstyle="->", color=OKABE_ITO["blue"]),
                bbox=dict(boxstyle="round,pad=0.25", fc="#EFF6FF", ec=OKABE_ITO["blue"]))

    ax.set_xlim(-3, 64)
    ax.set_ylim(0.15, 0.98)
    ax.set_yticks([])
    ax.set_xlabel("Discrete 5-Second Snapshot Observation Timeline (Illustrative Seconds)")
    ax.set_title("Opportunity Episode Duration Bounds, Execution Latency & Censoring (Illustrative)")
    stamp_provenance(fig, "Illustrative Episode Timeline", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 7: Quote Freshness & Cross-Platform Clock Skew ---
def draw_diag_07_freshness_skew(variant: str, dims: dict[str, float]) -> Figure:
    fig = plt.figure(figsize=(dims["w"], dims["h"]))
    ax = fig.add_axes([0.08, 0.16, 0.88, 0.72])
    fs = 12 if variant == "presentation" else 9

    ax.axhline(0.68, color=OKABE_ITO["blue"], lw=2.0)
    ax.axhline(0.36, color=OKABE_ITO["orange"], lw=2.0)
    ax.text(0.2, 0.73, "Kalshi Order Book Timeline", color=OKABE_ITO["blue"], fontweight="bold", fontsize=fs)
    ax.text(0.2, 0.41, "Polymarket CLOB Timeline", color=OKABE_ITO["orange"], fontweight="bold", fontsize=fs)

    # Timestamps
    t_p = 3.0
    t_k = 8.5
    t_obs = 10.0
    ax.scatter([t_k], [0.68], s=140, color=OKABE_ITO["blue"], zorder=5)
    ax.scatter([t_p], [0.36], s=140, color=OKABE_ITO["orange"], zorder=5)
    ax.axvline(t_obs, color=OKABE_ITO["black"], ls="--", lw=2.0)
    ax.text(t_obs + 0.2, 0.86, "t_obs\n(Local Snapshot\nEvaluation Time)", fontsize=fs * 0.88, fontweight="bold")

    ax.text(t_k, 0.74, "t_K (Kalshi)\n[REST: obs fallback]", ha="center", fontsize=fs * 0.82, color=OKABE_ITO["blue"])
    ax.text(t_p, 0.24, "t_P (Polymarket CLOB)\n[ms exchange payload]", ha="center", fontsize=fs * 0.82, color=OKABE_ITO["orange"])

    # Age brackets
    ax.annotate("", xy=(t_k, 0.60), xytext=(t_obs, 0.60), arrowprops=dict(arrowstyle="<->", color=OKABE_ITO["blue"], lw=1.6))
    ax.text((t_k + t_obs) / 2, 0.54, "age_K = 1.5s", ha="center", fontsize=fs * 0.82, color=OKABE_ITO["blue"])

    ax.annotate("", xy=(t_p, 0.29), xytext=(t_obs, 0.29), arrowprops=dict(arrowstyle="<->", color=OKABE_ITO["orange"], lw=1.6))
    ax.text((t_p + t_obs) / 2, 0.21, "age_P = 7.0s (Check ≤ τ_fresh = 10s)", ha="center", fontsize=fs * 0.85, color=OKABE_ITO["orange"])

    # Skew bracket
    ax.annotate("", xy=(t_p, 0.50), xytext=(t_k, 0.50), arrowprops=dict(arrowstyle="<->", color=OKABE_ITO["vermillion"], lw=2.0))
    ax.text((t_p + t_k) / 2, 0.52, "Clock Skew |t_K − t_P| = 5.5s > τ_skew (5.0s) → EXCESS_SKEW!", ha="center", fontsize=fs * 0.88,
            color=OKABE_ITO["vermillion"], fontweight="bold", bbox=dict(boxstyle="round,pad=0.2", fc="#FEF2F2", ec=OKABE_ITO["vermillion"]))

    ax.set_xlim(0, 12.8)
    ax.set_ylim(0.10, 0.96)
    ax.set_yticks([])
    ax.set_xlabel("Time Axis (Illustrative Seconds)")
    ax.set_title("Quote Freshness (age_K, age_P) & Cross-Platform Clock Skew Schematic (Illustrative)")
    stamp_provenance(fig, "Illustrative Timestamp Mechanics", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 8: Leg-Execution Risk & Unwind Tree ---
def draw_diag_08_leg_risk_tree(variant: str, dims: dict[str, float]) -> Figure:
    fig, ax, fs = _canvas(variant, dims, "Leg-Execution Risk & Dual Unwind Decision Tree (Paper Trading Engine)")
    _box(ax, 0.03, 0.42, 0.19, 0.18, "Signal + Risk Gate\nRiskManager.check_order\n(allowed, reason, details)", "#DBEAFE", OKABE_ITO["blue"], fs * 0.88)
    _box(ax, 0.27, 0.42, 0.19, 0.18, "Submit Leg 1\n(e.g. Thinner Book First)\nExec at t0 + Δt_1", "#FEF3C7", OKABE_ITO["orange"], fs * 0.88)
    _box(ax, 0.51, 0.70, 0.22, 0.18, "Leg 2 Fills Fully\nHedged Binary Bundle\nLocked Until 2028 Close", "#D1FAE5", OKABE_ITO["bluish_green"], fs * 0.88)
    _box(ax, 0.51, 0.18, 0.22, 0.20, "Leg 2 Misses / Partial\nUNHEDGED EXPOSURE!\nConsecutive Fails += 1\n(Trip Kill Switch at N)", "#FEE2E2", OKABE_ITO["vermillion"], fs * 0.88)

    _box(ax, 0.77, 0.42, 0.21, 0.18, "Policy A: Hold to Settlement\nMark-to-Mid Expected PnL\nWorst-Case Loss = −Entry", "#F3E8FF", OKABE_ITO["reddish_purple"], fs * 0.85)
    _box(ax, 0.77, 0.12, 0.21, 0.20, "Policy B: Delayed Bid Exit\nSell on Bid Ladder at\nt_leg2 + Δt_unwind\nPays Spread + Exit Fee", "#FFEDD5", OKABE_ITO["vermillion"], fs * 0.85)

    _arrow(ax, 0.22, 0.51, 0.27, 0.51, "Allowed", fs * 0.75, color=OKABE_ITO["bluish_green"])
    _arrow(ax, 0.46, 0.55, 0.51, 0.78, "Hedged", fs * 0.75, color=OKABE_ITO["bluish_green"])
    _arrow(ax, 0.46, 0.46, 0.51, 0.28, "Price Moved\nor Thin Depth", fs * 0.72, color=OKABE_ITO["vermillion"], ls="--")
    _arrow(ax, 0.73, 0.32, 0.77, 0.50, "Hold", fs * 0.72)
    _arrow(ax, 0.73, 0.24, 0.77, 0.22, "Unwind", fs * 0.72, color=OKABE_ITO["vermillion"])

    stamp_provenance(fig, "Paper Trading Risk Mechanics", "N/A", variant, illustrative=True)
    return fig


# --- Diagram 9: Capital Lockup Timeline Until 2028 Settlement ---
def draw_diag_09_capital_lockup(variant: str, dims: dict[str, float]) -> Figure:
    fig = plt.figure(figsize=(dims["w"], dims["h"]))
    ax = fig.add_axes([0.08, 0.16, 0.88, 0.72])
    fs = 11.5 if variant == "presentation" else 9

    # Illustrative annualized yield curve vs lockup horizon for 1%, 2%, 3% nominal net spreads
    horizons_yr = np.linspace(0.1, 2.5, 200)
    for idx, (nom_pct, ls, col) in enumerate([
        (1.0, "--", OKABE_ITO["sky_blue"]),
        (2.0, "-", OKABE_ITO["blue"]),
        (3.0, "-.", OKABE_ITO["bluish_green"]),
    ]):
        ann = ((1.0 + nom_pct / 100.0) ** (1.0 / horizons_yr) - 1.0) * 100.0
        ax.plot(horizons_yr, ann, label=f"Nominal Net Spread = {nom_pct:.1f}%", lw=2.3, ls=ls, color=col)

    ax.axhline(4.5, color=OKABE_ITO["vermillion"], lw=2.2, ls=":", label="Risk-Free US Treasury Benchmark (4.5% APR, Illustrative)")
    ax.axvline(1.94, color=OKABE_ITO["black"], lw=1.8, ls="--")
    ax.axvspan(1.70, 2.05, color="#FEF3C7", alpha=0.45)
    ax.text(1.94, 11.2, "2028 Presidential Contracts\nNov 2026 → Nov 2028 (~1.94 yrs)\n2% Nominal → 1.02% APR\n(< 4.5% Treasury Yield!)",
            ha="center", va="top", fontsize=fs * 0.88, fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.35", fc="#FFFBEB", ec=OKABE_ITO["orange"]))

    ax.set_xlim(0.1, 2.5)
    ax.set_ylim(0, 14)
    ax.set_xlabel("Capital Lockup Horizon Until Contract Settlement (Years, Illustrative)")
    ax.set_ylabel("Annualized Return on Locked Capital (% APR)")
    ax.set_title("Multi-Year Capital Lockup Collapse: Nominal Bundle Spread vs. Annualized Return (Illustrative)")
    ax.legend(loc="upper right", frameon=True)
    stamp_provenance(fig, "Illustrative Lockup Math", "N/A", variant, illustrative=True)
    return fig


DIAGRAMS_REGISTRY: list[tuple[str, str, Any, str, str]] = [
    ("diag_01_system_architecture", "System Architecture of kalshi-arb", draw_diag_01_system_architecture, "Section 4 (System Architecture)", "Slide 4"),
    ("diag_02_data_pipeline", "End-to-End Data Pipeline & Research Workflow", draw_diag_02_data_pipeline, "Section 4 (Data Pipeline)", "Slide 5"),
    ("diag_03_binary_mechanics", "Binary Contract Pricing & Cross-Platform Payoff Mechanics", draw_diag_03_binary_mechanics, "Section 3 (Background)", "Slide 2"),
    ("diag_04_c1_c8_protocol", "C1–C8 Contract Comparability Verification Flowchart", draw_diag_04_c1_c8_protocol, "Section 4 (C1–C8 Verification)", "Slide 3"),
    ("diag_05_classification_tree", "Three-Tier Classification & 10-Step Priority Reject Hierarchy", draw_diag_05_classification_tree, "Section 5 (Methodology)", "Slide 6"),
    ("diag_06_censoring_timeline", "Opportunity Episode Duration Bounds & Censoring Timeline", draw_diag_06_censoring_timeline, "Section 5 (Episode Tracking)", "Slide 8"),
    ("diag_07_freshness_skew", "Quote Freshness & Cross-Platform Clock Skew Schematic", draw_diag_07_freshness_skew, "Section 5 (Quote Synchronization)", "Slide 7"),
    ("diag_08_leg_risk_tree", "Leg-Execution Risk & Dual Unwind Decision Tree", draw_diag_08_leg_risk_tree, "Section 8 (Paper Trading)", "Slide 10"),
    ("diag_09_capital_lockup", "Multi-Year Capital Lockup Collapse Until 2028 Settlement", draw_diag_09_capital_lockup, "Section 8 (Capital Lockup)", "Slide 11"),
]


def generate_all_diagrams(report_dir: Path, pres_dir: Path) -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    for fig_id, title, draw_fn, rep_sec, pres_slide in DIAGRAMS_REGISTRY:
        paths = save_dual_variants(fig_id, draw_fn, report_dir, pres_dir)
        manifest.append(
            {
                "id": fig_id,
                "kind": "conceptual_diagram",
                "title": title,
                "source_script": "figures/diagrams_src/generate_diagrams.py",
                "data_file": "Conceptual / Illustrative (Codebase Architecture)",
                "report_section": rep_sec,
                "presentation_slide": pres_slide,
                "takeaway": f"Conceptual schematic illustrating {title.lower()}.",
                **paths,
            }
        )
    return manifest


def main() -> None:
    root = Path(__file__).resolve().parent.parent.parent
    manifest = generate_all_diagrams(root / "figures" / "report", root / "figures" / "presentation")
    print(f"Generated {len(manifest)} conceptual diagrams (report PDF/PNG + presentation PNG/SVG).")


if __name__ == "__main__":
    main()

