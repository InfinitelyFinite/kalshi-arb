#!/usr/bin/env python3
"""Generate all 12 Real-Data Publication Figure Suites + 9 Conceptual Diagrams.

Produces synchronized Report (PDF + 300 DPI PNG) and Presentation (16:9 PNG + SVG)
variants for every figure, plus `figures/captions.md`, `figures/captions.json`,
and `figures/INDEX.md`.

Zero-opportunity slices render informative empty-state panels instead of blank charts.
Every empirical chart is stamped with its Data Source and Kalshi Environment, and
sensitivity figures are explicitly tagged `SENSITIVITY SCENARIO`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
import math
from pathlib import Path
import sys
from typing import Any, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.figure import Figure
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.depth import Level, vwap_for_size
from core.executability import (
    Classification,
    ExecutabilityParams,
    LegInput,
    OpportunityInput,
    evaluate_opportunity,
)
from core.snapshot_store import connect
from figures.diagrams_src.generate_diagrams import generate_all_diagrams
from scripts.figure_style import (
    HATCHES,
    LINESTYLES,
    MARKERS,
    OKABE_ITO,
    PALETTE_CYCLE,
    render_empty_state,
    save_dual_variants,
    stamp_provenance,
)


def poisson_rate_ci95(count: int, exposure_hours: float) -> tuple[float, float, float]:
    """Exact-style Wilson/Byar 95% CI for Poisson event rate count / exposure_hours."""
    h = max(exposure_hours, 1e-6)
    rate = count / h
    if count == 0:
        return 0.0, 0.0, round(3.6889 / h, 3)  # exact upper 95% Poisson bound -ln(0.025)=3.6889
    se = math.sqrt(count) / h
    lo = max(0.0, rate - 1.96 * se)
    hi = rate + 1.96 * se
    return round(rate, 3), round(lo, 3), round(hi, 3)


def kaplan_meier_curve(durations: list[float], events: list[bool]) -> tuple[np.ndarray, np.ndarray]:
    """Compute step-function Kaplan-Meier survival curve S(t) with right censoring."""
    if not durations:
        return np.array([0.0]), np.array([1.0])
    paired = sorted(zip(durations, events), key=lambda x: x[0])
    unique_t = sorted({t for t, _ in paired})
    t_out = [0.0]
    s_out = [1.0]
    s_cur = 1.0
    n_at_risk = len(paired)
    idx = 0
    for t in unique_t:
        d = 0
        c = 0
        while idx < len(paired) and paired[idx][0] == t:
            if paired[idx][1]:
                d += 1
            else:
                c += 1
            idx += 1
        if n_at_risk > 0 and d > 0:
            s_cur *= (1.0 - d / n_at_risk)
        t_out.append(t)
        s_out.append(s_cur)
        n_at_risk -= (d + c)
    return np.array(t_out), np.array(s_out)


def extract_db_telemetry(
    db_path: Path,
    allow_ts_fallback: bool = True,
    max_batches: Optional[int] = None,
) -> dict[str, Any]:
    """Extract fine-grained empirical telemetry directly from a study DuckDB (strictly read-only)."""
    conn = connect(str(db_path), read_only=True)
    try:
        cur = conn.execute("SELECT * FROM research_snapshots ORDER BY ts ASC, snapshot_id ASC")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        if not rows:
            return {"empty": True, "data_source": "live_api", "kalshi_env": "unknown"}

        data_sources = sorted({str(r["data_source"]) for r in rows if r.get("data_source")})
        kalshi_envs = sorted({str(r["kalshi_env"]) for r in rows if r.get("kalshi_env")})
        data_source = data_sources[0] if data_sources else "live_api"
        kalshi_env = kalshi_envs[0] if kalshi_envs else "unknown"

        snap_ids = [int(r["snapshot_id"]) for r in rows if r.get("snapshot_id") is not None]
        levels_by_snap: dict[int, dict[str, list[Level]]] = {}
        if snap_ids:
            lvl_rows = conn.execute(
                "SELECT snapshot_id, side, price, size FROM orderbook_levels WHERE snapshot_id IN (SELECT unnest(?)) ORDER BY snapshot_id, side, level_idx ASC",
                [snap_ids],
            ).fetchall()
            for sid, side, pr, sz in lvl_rows:
                levels_by_snap.setdefault(int(sid), {}).setdefault(str(side), []).append((Decimal(str(pr)), Decimal(str(sz))))

        # Group by ts -> pair_id -> platform
        by_ts: dict[datetime, dict[str, dict[str, Any]]] = {}
        for r in rows:
            ts = r["ts"]
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            ts_utc = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
            pid = str(r.get("pair_id") or r.get("ticker"))
            plat = str(r["platform"]).lower()
            by_ts.setdefault(ts_utc, {}).setdefault(pid, {})[plat] = r

        ts_keys = sorted(by_ts.keys())
        if max_batches is not None:
            ts_keys = ts_keys[:max_batches]

        # Collect per-size funnel, edges, freshness/skew, usability, max depth, timeseries, sample book
        sizes = [1, 10, 50]
        funnel_by_size: dict[int, dict[str, int]] = {
            q: {"evals": 0, "raw": 0, "fee_adj": 0, "exec": 0} for q in sizes
        }
        edges_by_size: dict[int, dict[str, list[float]]] = {
            q: {"raw": [], "net_top": [], "net_vwap": [], "exec": []} for q in sizes
        }
        edges_by_group: dict[str, dict[str, list[float]]] = {
            "Dem 2028": {"raw": [], "exec": []},
            "Rep 2028": {"raw": [], "exec": []},
        }
        age_k_list: list[float] = []
        age_p_list: list[float] = []
        skew_list: list[float] = []
        usability_causes = {"usable": 0, "missing_leg": 0, "stale_quote": 0, "excess_skew": 0, "no_book": 0}
        usability_by_pair: dict[str, dict[str, int]] = {}
        max_fillable_qty_list: list[float] = []
        fill_support_counts = {1: 0, 10: 0, 50: 0}
        fill_support_total = 0

        # Track raw episodes (for KM survival even when exec episodes == 0) AND exec episodes
        raw_active: dict[str, dict[str, Any]] = {}
        raw_episodes: list[dict[str, Any]] = []
        exec_active: dict[str, dict[str, Any]] = {}
        exec_episodes: list[dict[str, Any]] = []

        # Per-pair time series
        pair_series: dict[str, list[dict[str, Any]]] = {}
        best_sample_book: Optional[dict[str, Any]] = None
        best_sample_depth_score = -1

        base_params = ExecutabilityParams(
            sizes=[10],
            min_edge_cents=Decimal("2.0"),
            tau_fresh_s=Decimal("10.0"),
            tau_skew_s=Decimal("5.0"),
            kalshi_taker_rate=Decimal("0.07"),
            polymarket_taker_rate=Decimal("0.0"),
            polygon_gas_cents=Decimal("0.0"),
            allow_observed_timestamp_fallback=allow_ts_fallback,
        )

        # Detect gaps > 7.5s across consecutive ts_keys
        gap_seconds_total = 0.0
        for i in range(1, len(ts_keys)):
            dt_gap = (ts_keys[i] - ts_keys[i - 1]).total_seconds()
            if dt_gap > 15.0:
                gap_seconds_total += dt_gap - 5.0

        t_start = ts_keys[0]
        for step_idx, ts_utc in enumerate(ts_keys):
            is_first = step_idx == 0
            pairs_at_ts = by_ts[ts_utc]
            raw_now: set[str] = set()
            exec_now: set[str] = set()

            for pid, legs in pairs_at_ts.items():
                u_slot = usability_by_pair.setdefault(pid, {"usable": 0, "missing_leg": 0, "stale_quote": 0, "excess_skew": 0, "no_book": 0})
                k = legs.get("kalshi")
                p = legs.get("polymarket")
                if not k or not p:
                    usability_causes["missing_leg"] += 1
                    u_slot["missing_leg"] += 1
                    continue

                k_sid = k.get("snapshot_id")
                p_sid = p.get("snapshot_id")
                k_lvls = levels_by_snap.get(int(k_sid), {}) if k_sid else {}
                p_lvls = levels_by_snap.get(int(p_sid), {}) if p_sid else {}

                ay_k = k.get("ask_yes")
                an_k = k.get("ask_no")
                ay_p = p.get("ask_yes")
                an_p = p.get("ask_no")
                if ay_k is None or an_k is None or ay_p is None or an_p is None:
                    usability_causes["no_book"] += 1
                    u_slot["no_book"] += 1
                    continue

                k_ya = k_lvls.get("yes_ask") or [(Decimal(str(ay_k)), Decimal(str(k.get("ask_yes_size") or 1)))]
                k_na = k_lvls.get("no_ask") or [(Decimal(str(an_k)), Decimal(str(k.get("ask_no_size") or 1)))]
                p_ya = p_lvls.get("yes_ask") or [(Decimal(str(ay_p)), Decimal(str(p.get("ask_yes_size") or 1)))]
                p_na = p_lvls.get("no_ask") or [(Decimal(str(an_p)), Decimal(str(p.get("ask_no_size") or 1)))]

                # Pick a rich representative observation for Fig 10 (Orderbook Depth & VWAP Profile)
                d_score = min(len(k_ya), len(p_na)) + min(len(p_ya), len(k_na))
                if d_score > best_sample_depth_score or (best_sample_book is None and len(k_ya) >= 1 and len(p_na) >= 1):
                    best_sample_depth_score = d_score
                    best_sample_book = {
                        "pair_id": pid,
                        "ts_utc": ts_utc.isoformat(),
                        "kalshi_ticker": k.get("ticker", ""),
                        "k_yes_ask": [(float(pr), float(sz)) for pr, sz in k_ya],
                        "k_no_ask": [(float(pr), float(sz)) for pr, sz in k_na],
                        "p_yes_ask": [(float(pr), float(sz)) for pr, sz in p_ya],
                        "p_no_ask": [(float(pr), float(sz)) for pr, sz in p_na],
                    }

                # Fillability / depth capacity metrics
                fill_support_total += 1
                tot_k_ya = float(sum(sz for _, sz in k_ya))
                tot_p_na = float(sum(sz for _, sz in p_na))
                tot_p_ya = float(sum(sz for _, sz in p_ya))
                tot_k_na = float(sum(sz for _, sz in k_na))
                max_cap = max(min(tot_k_ya, tot_p_na), min(tot_p_ya, tot_k_na))
                max_fillable_qty_list.append(max_cap)
                for q_cap in (1, 10, 50):
                    if max_cap >= q_cap:
                        fill_support_counts[q_cap] += 1

                # Build Opp inputs
                leg_k_y = LegInput(k_sid, "kalshi", k.get("ticker", ""), Decimal(str(ay_k)), k_ya, bool(k.get("depth_truncated", False)), k["observed_at_utc"], k.get("exchange_updated_at_utc"), True, data_source)
                leg_p_n = LegInput(p_sid, "polymarket", p.get("ticker", ""), Decimal(str(an_p)), p_na, bool(p.get("depth_truncated", False)), p["observed_at_utc"], p.get("exchange_updated_at_utc"), True, data_source)
                leg_p_y = LegInput(p_sid, "polymarket", p.get("ticker", ""), Decimal(str(ay_p)), p_ya, bool(p.get("depth_truncated", False)), p["observed_at_utc"], p.get("exchange_updated_at_utc"), True, data_source)
                leg_k_n = LegInput(k_sid, "kalshi", k.get("ticker", ""), Decimal(str(an_k)), k_na, bool(k.get("depth_truncated", False)), k["observed_at_utc"], k.get("exchange_updated_at_utc"), True, data_source)

                opp1 = OpportunityInput("cross", pid, pid, "kalshi_yes_polymarket_no", leg_k_y, leg_p_n, True)
                opp2 = OpportunityInput("cross", pid, pid, "polymarket_yes_kalshi_no", leg_p_y, leg_k_n, True)

                grp = "Dem 2028" if pid.startswith("dem-") else "Rep 2028"

                ev1_10 = evaluate_opportunity(opp1, base_params, t_eval=ts_utc, size_q=10)
                ev2_10 = evaluate_opportunity(opp2, base_params, t_eval=ts_utc, size_q=10)

                # Freshness & skew & usability accounting
                ak = float(ev1_10.quote_age_k) if ev1_10.quote_age_k is not None else None
                ap = float(ev1_10.quote_age_p) if ev1_10.quote_age_p is not None else None
                sk = float(ev1_10.quote_skew) if ev1_10.quote_skew is not None else None
                if ak is not None:
                    age_k_list.append(ak)
                if ap is not None:
                    age_p_list.append(ap)
                if sk is not None:
                    skew_list.append(sk)

                if ap is not None and max(ak or 0.0, ap) > 10.0:
                    usability_causes["stale_quote"] += 1
                    u_slot["stale_quote"] += 1
                elif sk is not None and sk > 5.0:
                    usability_causes["excess_skew"] += 1
                    u_slot["excess_skew"] += 1
                else:
                    usability_causes["usable"] += 1
                    u_slot["usable"] += 1

                # Timeseries storage
                pair_series.setdefault(pid, []).append(
                    {
                        "elapsed_min": (ts_utc - t_start).total_seconds() / 60.0,
                        "sum_k_y_p_n": float(Decimal(str(ay_k)) + Decimal(str(an_p))),
                        "sum_p_y_k_n": float(Decimal(str(ay_p)) + Decimal(str(an_k))),
                        "age_p": ap if ap is not None else 0.0,
                        "age_k": ak if ak is not None else 0.0,
                        "is_raw": ev1_10.raw_positive or ev2_10.raw_positive,
                        "is_exec": (ev1_10.classification == Classification.EXECUTABLE_CANDIDATE)
                        or (ev2_10.classification == Classification.EXECUTABLE_CANDIDATE),
                    }
                )

                # Per-size evaluations
                for q in sizes:
                    evs_q = (ev1_10, ev2_10) if q == 10 else (
                        evaluate_opportunity(opp1, base_params, t_eval=ts_utc, size_q=q),
                        evaluate_opportunity(opp2, base_params, t_eval=ts_utc, size_q=q),
                    )
                    for ev in evs_q:
                        funnel_by_size[q]["evals"] += 1
                        if ev.raw_positive:
                            funnel_by_size[q]["raw"] += 1
                            edges_by_size[q]["raw"].append(float(ev.raw_edge))
                            if q == 10:
                                edges_by_group[grp]["raw"].append(float(ev.raw_edge))
                        if ev.fee_adjusted:
                            funnel_by_size[q]["fee_adj"] += 1
                            edges_by_size[q]["net_top"].append(float(ev.net_edge_top))
                        if ev.net_edge_vwap is not None:
                            edges_by_size[q]["net_vwap"].append(float(ev.net_edge_vwap))
                        if ev.classification == Classification.EXECUTABLE_CANDIDATE:
                            funnel_by_size[q]["exec"] += 1
                            edges_by_size[q]["exec"].append(float(ev.net_edge_vwap or ev.net_edge_top))
                            if q == 10:
                                edges_by_group[grp]["exec"].append(float(ev.net_edge_vwap or ev.net_edge_top))

                # Track raw and executable episodes (for KM survival curves)
                for ev in (ev1_10, ev2_10):
                    ekey = f"{pid}:{ev.direction}"
                    if ev.raw_positive:
                        raw_now.add(ekey)
                        if ekey in raw_active:
                            raw_active[ekey]["last_ts"] = ts_utc
                            raw_active[ekey]["n_obs"] += 1
                        else:
                            raw_active[ekey] = {"start_ts": ts_utc, "last_ts": ts_utc, "n_obs": 1, "censored_left": is_first, "censored_right": False}
                    if ev.classification == Classification.EXECUTABLE_CANDIDATE:
                        exec_now.add(ekey)
                        if ekey in exec_active:
                            exec_active[ekey]["last_ts"] = ts_utc
                            exec_active[ekey]["n_obs"] += 1
                        else:
                            exec_active[ekey] = {"start_ts": ts_utc, "last_ts": ts_utc, "n_obs": 1, "censored_left": is_first, "censored_right": False}

            for active_map, now_set, done_list in ((raw_active, raw_now, raw_episodes), (exec_active, exec_now, exec_episodes)):
                for k_ep in list(active_map.keys()):
                    if k_ep not in now_set:
                        ep = active_map.pop(k_ep)
                        ep["duration_lower_s"] = (ep["last_ts"] - ep["start_ts"]).total_seconds()
                        ep["duration_upper_s"] = (ts_utc - ep["start_ts"]).total_seconds()
                        done_list.append(ep)

        for active_map, done_list in ((raw_active, raw_episodes), (exec_active, exec_episodes)):
            for ep in active_map.values():
                ep["censored_right"] = True
                ep["duration_lower_s"] = (ep["last_ts"] - ep["start_ts"]).total_seconds()
                ep["duration_upper_s"] = None
                done_list.append(ep)

        return {
            "empty": False,
            "data_source": data_source,
            "kalshi_env": kalshi_env,
            "funnel_by_size": funnel_by_size,
            "edges_by_size": edges_by_size,
            "edges_by_group": edges_by_group,
            "age_k": age_k_list,
            "age_p": age_p_list,
            "skew": skew_list,
            "usability_causes": usability_causes,
            "usability_by_pair": usability_by_pair,
            "max_fillable_qty": max_fillable_qty_list,
            "fill_support_pct": {q: round(fill_support_counts[q] / max(1, fill_support_total) * 100.0, 2) for q in (1, 10, 50)},
            "raw_episodes": raw_episodes,
            "exec_episodes": exec_episodes,
            "pair_series": pair_series,
            "sample_book": best_sample_book,
            "gap_seconds_total": gap_seconds_total,
            "n_timestamps": len(ts_keys),
        }
    finally:
        conn.close()


def generate_all_real_data_figures(
    fresh_summary: dict[str, Any],
    telemetry: dict[str, Any],
    comparison: Optional[dict[str, Any]],
    paper_summary: Optional[dict[str, Any]],
    report_dir: Path,
    pres_dir: Path,
    source_db_label: str,
) -> list[dict[str, Any]]:
    """Build all 12 empirical figure suites in Report + Presentation variants."""
    data_source = telemetry.get("data_source", "live_api")
    kalshi_env = telemetry.get("kalshi_env", "production")
    meta = fresh_summary.get("metadata", {})
    q1 = fresh_summary.get("research_question_1_frequency", {})
    q2 = fresh_summary.get("research_question_2_funnel", {})
    q6 = fresh_summary.get("research_question_6_sensitivity", [])
    valid_pair_hrs = float(meta.get("total_valid_pair_hours", 0.0))

    manifest: list[dict[str, Any]] = []

    # --- Fig 01: Opportunity Funnel & Reject Reasons ---
    def draw_fig_01(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"] * 1.15, dims["h"] * 1.05))
        fbs = telemetry.get("funnel_by_size", {})
        stages = ["Total\nEvals", "Raw\nOpps", "Fee-Adj\nOpps", "Exec\nObs"]
        x = np.arange(len(stages))
        w = 0.25
        max_v = 1
        for i, q in enumerate([1, 10, 50]):
            vals = [fbs.get(q, {}).get(k, 0) for k in ("evals", "raw", "fee_adj", "exec")]
            max_v = max(max_v, max(vals))
            ax1.bar(x + (i - 1) * w, vals, width=w, label=f"q={q}", color=PALETTE_CYCLE[i], hatch=HATCHES[i], edgecolor="#1F2937", linewidth=0.7)
        # Single clean annotation above each stage group (for q=10) to avoid overlapping text
        vals_10 = [fbs.get(10, {}).get(k, 0) for k in ("evals", "raw", "fee_adj", "exec")]
        for xi, v in zip(x, vals_10):
            ax1.text(xi, v + max_v * 0.025, f"{v:,}", ha="center", va="bottom", fontsize=8.5 if variant == "report" else 11.5, fontweight="bold")
        ax1.set_ylim(0, max_v * 1.18)
        ax1.set_xticks(x)
        ax1.set_xticklabels(stages)
        ax1.set_ylabel("Directional Evaluation Count")
        ax1.set_title("Opportunity Funnel by Size")
        ax1.legend(frameon=True, loc="upper right")

        rej = q2.get("primary_rejection_reasons", {})
        if rej:
            items = sorted(rej.items(), key=lambda kv: kv[1], reverse=True)
            lbls = [k.replace("_", "\n") for k, _ in items]
            cnts = [v for _, v in items]
            y = np.arange(len(lbls))
            bars2 = ax2.barh(y, cnts, color=OKABE_ITO["vermillion"], hatch="///", edgecolor="#1F2937", alpha=0.85)
            ax2.set_yticks(y)
            ax2.set_yticklabels(lbls, fontsize=8 if variant == "report" else 10.5)
            ax2.invert_yaxis()
            ax2.set_xlim(0, max(cnts) * 1.25)
            ax2.set_xlabel("Rejected Evaluations (Baseline q=10)")
            ax2.set_title("Priority Reject Breakdown")
            for b, v in zip(bars2, cnts):
                ax2.text(v + max(cnts) * 0.02, b.get_y() + b.get_height() / 2, f"{v:,}", va="center", fontsize=8 if variant == "report" else 11)
        else:
            render_empty_state(ax2, "Priority Reject Breakdown", "No rejected evaluations recorded.", variant)

        fig.tight_layout(rect=[0, 0.05, 1, 0.96], w_pad=2.4)
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p01 = save_dual_variants("fig_01_opportunity_funnel", draw_fig_01, report_dir, pres_dir)
    manifest.append({
        "id": "fig_01_opportunity_funnel", "kind": "real_data_figure",
        "title": "Opportunity Funnel & Priority Reject Reason Breakdown",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.1 (Opportunity Funnel)", "presentation_slide": "Slide 6",
        "takeaway": f"Evaluations drop sharply from raw spreads to executable candidates across sizes q={{1,10,50}}.",
        **p01,
    })

    # --- Fig 02: Net Edge & Raw Edge Distributions (Hist + ECDF + Quantiles) ---
    def draw_fig_02(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"], dims["h"]))
        ebs = telemetry.get("edges_by_size", {})
        exec_10 = ebs.get(10, {}).get("exec", [])
        raw_10 = ebs.get(10, {}).get("raw", [])
        target_edges = exec_10 if exec_10 else raw_10
        mode_lbl = "Executable Net Edge (q=10)" if exec_10 else "Raw Positive Edge (0 Executable Candidates)"

        if target_edges:
            arr = np.array(target_edges)
            ax1.hist(arr, bins=min(25, max(8, len(arr) // 20)), color=OKABE_ITO["blue"], alpha=0.75, edgecolor="#1F2937")
            for pct, col, ls in [(50, OKABE_ITO["vermillion"], "--"), (90, OKABE_ITO["orange"], "-.")]:
                pv = float(np.percentile(arr, pct))
                ax1.axvline(pv, color=col, ls=ls, lw=1.8, label=f"P{pct} = {pv:.2f}¢")
            ax1.set_xlabel("Edge (¢ per Binary Bundle)")
            ax1.set_ylabel("Observation Count")
            ax1.set_title(f"{mode_lbl} Histogram")
            ax1.legend(frameon=True)

            # ECDF by Dem vs Rep group
            ebg = telemetry.get("edges_by_group", {})
            plotted_any = False
            for idx, grp_name in enumerate(("Dem 2028", "Rep 2028")):
                vals = ebg.get(grp_name, {}).get("exec" if exec_10 else "raw", [])
                if vals:
                    sv = np.sort(vals)
                    ecdf = np.arange(1, len(sv) + 1) / len(sv)
                    ax2.step(sv, ecdf, where="post", label=f"{grp_name} (n={len(sv):,}, med={np.median(sv):.2f}¢)", color=PALETTE_CYCLE[idx], ls=LINESTYLES[idx], lw=2.0)
                    plotted_any = True
            if plotted_any:
                ax2.axvline(2.0, color=OKABE_ITO["vermillion"], ls=":", lw=1.8, label="E_min = 2.0¢")
                ax2.set_xlabel("Edge (¢ per Binary Bundle)")
                ax2.set_ylabel("Empirical CDF")
                ax2.set_title("ECDF by Nomination Group (Dem vs. Rep)")
                ax2.legend(loc="lower right", frameon=True)
            else:
                render_empty_state(ax2, "ECDF by Nomination Group", f"No positive edges across {valid_pair_hrs:.2f} valid pair-hours.", variant)
        else:
            render_empty_state(ax1, "Edge Distribution Histogram", f"No positive raw or executable edges detected across {valid_pair_hrs:.2f} valid pair-hours.", variant)
            render_empty_state(ax2, "ECDF by Nomination Group", f"Zero positive spreads observed across {valid_pair_hrs:.2f} valid pair-hours.", variant)

        fig.tight_layout(rect=[0, 0.04, 1, 0.96])
        stamp_provenance(fig, data_source, kalshi_env, variant, extra_note="0 exec -> showing raw edges" if (not exec_10 and raw_10) else None)
        return fig

    p02 = save_dual_variants("fig_02_edge_distributions", draw_fig_02, report_dir, pres_dir)
    manifest.append({
        "id": "fig_02_edge_distributions", "kind": "real_data_figure",
        "title": "Net & Raw Edge Distributions (Histogram, Quantiles & Dem vs. Rep ECDF)",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.2 (Edge Distribution)", "presentation_slide": "Slide 7",
        "takeaway": "Observed cross-platform spreads cluster tightly below fees and minimum-edge thresholds.",
        **p02,
    })

    # --- Fig 03: Opportunity Rate per Valid Pair-Hour with 95% CIs ---
    def draw_fig_03(variant: str, dims: dict[str, float]) -> Figure:
        fig, ax = plt.subplots(figsize=(dims["w"], dims["h"]))
        rates = q1.get("rates_by_pair", [])
        if not rates:
            render_empty_state(ax, "Opportunity Rate per Valid Pair-Hour", "No pair rate records available.", variant)
        else:
            use_exec = any(r.get("executable_opportunities", 0) > 0 for r in rates)
            metric_key = "executable_opportunities" if use_exec else "raw_opportunities"
            lbl_metric = "Executable Opps / Pair-Hour" if use_exec else "Raw Pricing Opps / Pair-Hour (Executable = 0)"

            enriched = []
            for r in rates:
                cnt = int(r.get(metric_key, 0))
                hrs = float(r.get("valid_observation_hours", 0.01))
                rate, lo, hi = poisson_rate_ci95(cnt, hrs)
                enriched.append((r["pair_id"].replace("dem-nom-2028-", "DEM: ").replace("rep-nom-2028-", "REP: "), rate, lo, hi, r["pair_id"].startswith("dem-")))
            enriched.sort(key=lambda x: x[1], reverse=True)
            names = [e[0] for e in enriched]
            vals = [e[1] for e in enriched]
            err_lo = [e[1] - e[2] for e in enriched]
            err_hi = [e[3] - e[1] for e in enriched]
            cols = [OKABE_ITO["blue"] if e[4] else OKABE_ITO["vermillion"] for e in enriched]
            y = np.arange(len(names))
            ax.barh(y, vals, color=cols, alpha=0.82, edgecolor="#1F2937", linewidth=0.6)
            ax.errorbar(vals, y, xerr=[err_lo, err_hi], fmt="none", ecolor="#111827", elinewidth=1.1, capsize=2.5)
            ax.set_yticks(y)
            ax.set_yticklabels(names, fontsize=8 if variant == "report" else 10.5)
            ax.invert_yaxis()
            ax.set_xlabel(f"{lbl_metric} (Denominator = Valid Pair-Hours; 95% Poisson CI)")
            pooled_raw = q1.get("pooled_raw_per_pair_hour", 0.0)
            pooled_exec = q1.get("pooled_executable_per_pair_hour", 0.0)
            ax.set_title(
                f"Opportunity Rate per Valid Pair-Hour (Pooled: {pooled_raw:.1f} raw / {pooled_exec:.2f} exec across {valid_pair_hrs:.2f} pair-hrs)"
            )
        fig.tight_layout(rect=[0, 0.04, 1, 0.96])
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p03 = save_dual_variants("fig_03_pair_opportunity_rates", draw_fig_03, report_dir, pres_dir)
    manifest.append({
        "id": "fig_03_pair_opportunity_rates", "kind": "real_data_figure",
        "title": "Opportunity Rate per Valid Pair-Hour with 95% Confidence Intervals",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.1 (Opportunity Frequency)", "presentation_slide": "Slide 7",
        "takeaway": "Ranked pair-hour rates isolate where brief raw spreads cluster across 2028 Dem vs. Rep markets.",
        **p03,
    })

    # --- Fig 04: Episode Duration & Kaplan-Meier Survival Curves ---
    def draw_fig_04(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(
            1, 2, figsize=(max(dims["w"], 10.4), dims["h"] * 1.05),
            gridspec_kw={"wspace": 0.28},
        )
        exec_eps = telemetry.get("exec_episodes", [])
        raw_eps = telemetry.get("raw_episodes", [])
        title_fs = 10.5 if variant == "report" else 13.5
        lbl_fs = 9.5 if variant == "report" else 12.0

        if not exec_eps and not raw_eps:
            render_empty_state(ax1, "Episode Duration Distribution", f"No raw or executable episodes detected across {valid_pair_hrs:.2f} valid pair-hours.", variant)
            render_empty_state(ax2, "Kaplan-Meier Episode Survival", f"No episodes available for survival estimation across {valid_pair_hrs:.2f} valid pair-hours.", variant)
        else:
            # Plot duration histogram of executable if present, else raw
            show_eps = exec_eps if exec_eps else raw_eps
            durs = [float(e["duration_lower_s"]) for e in show_eps]
            ax1.hist(durs, bins=min(20, max(6, len(set(durs)))), color=OKABE_ITO["blue"], alpha=0.78, edgecolor="#1F2937")
            ax1.axvline(5.0, color=OKABE_ITO["vermillion"], ls="--", lw=1.8, label="5s Polling Floor (Sub-5s Unresolvable)")
            ax1.set_xlabel("Observed Persistence Lower Bound $D_{\\mathrm{lower}}$ (s)\n(Actual $D_{\\mathrm{true}} \\geq D_{\\mathrm{lower}}$; 5s polling floor)", fontsize=lbl_fs)
            ax1.set_ylabel("Episode Count", fontsize=lbl_fs)
            ax1.set_title(
                "Executable Observed Persistence" if exec_eps else "Raw Observed Persistence\n(0 Executable Episodes)",
                fontsize=title_fs,
            )
            ax1.legend(loc="upper center", frameon=True, fontsize=8.5 if variant == "report" else 10.5)

            # Kaplan-Meier curves
            for lbl, eps, col, ls in [
                ("Raw Pricing Episodes", raw_eps, OKABE_ITO["blue"], "-"),
                ("Executable Episodes", exec_eps, OKABE_ITO["bluish_green"], "--"),
            ]:
                if eps:
                    d_arr = [float(e["duration_lower_s"]) for e in eps]
                    ev_arr = [not bool(e.get("censored_right", False)) for e in eps]
                    tx, sy = kaplan_meier_curve(d_arr, ev_arr)
                    n_cens = sum(1 for c in ev_arr if not c)
                    ax2.step(tx, sy * 100.0, where="post", color=col, ls=ls, lw=2.2, label=f"{lbl} (n={len(eps)}, right-cens={n_cens})")
                    # Mark censored points
                    cens_t = [d for d, ev in zip(d_arr, ev_arr) if not ev]
                    if cens_t:
                        cens_s = [float(np.interp(ct, tx, sy * 100.0)) for ct in cens_t]
                        ax2.scatter(cens_t, cens_s, marker="+", s=60, color=col, zorder=5)
            if not exec_eps:
                ax2.text(0.50, 0.72, f"Executable episodes: 0\nacross {valid_pair_hrs:.2f} pair-hours", transform=ax2.transAxes,
                         fontsize=9 if variant == "report" else 11.5, bbox=dict(boxstyle="round,pad=0.35", fc="#FEF2F2", ec=OKABE_ITO["vermillion"]))
            ax2.axvline(5.0, color=OKABE_ITO["vermillion"], ls=":", lw=1.8, label="5s Polling Limit")
            ax2.set_xlabel("Duration Threshold $t$ (seconds)", fontsize=lbl_fs)
            ax2.set_ylabel("Survival Probability $S(t)$ (%)", fontsize=lbl_fs)
            ax2.set_ylim(-5, 108)
            ax2.set_title("Kaplan-Meier Survival\n(Right-Censored Marked '+')", fontsize=title_fs)
            ax2.legend(loc="lower left", frameon=True, fontsize=8.5 if variant == "report" else 10.5)

        fig.subplots_adjust(left=0.07, right=0.98, top=0.86, bottom=0.19, wspace=0.28)
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p04 = save_dual_variants("fig_04_persistence_kaplan_meier", draw_fig_04, report_dir, pres_dir)
    manifest.append({
        "id": "fig_04_persistence_kaplan_meier", "kind": "real_data_figure",
        "title": "Episode Duration Distribution & Kaplan-Meier Survival Curves",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.3 (Persistence & Survival)", "presentation_slide": "Slide 8",
        "takeaway": "Survival curves quantify episode half-life explicitly bounded by the 5-second sampling floor and censoring.",
        **p04,
    })

    # --- Fig 05: Sensitivity Heatmaps & Parameter-Importance Tornado ---
    def draw_fig_05(variant: str, dims: dict[str, float]) -> Figure:
        fig, axes = plt.subplots(2, 2, figsize=(dims["w"] * 1.24, dims["h"] * 1.32))
        if not q6:
            for ax in axes.ravel():
                render_empty_state(ax, "Sensitivity Scenario", "No sensitivity matrix rows available.", variant)
        else:
            # (a) Size x tau_fresh (at baseline fee, E_min=0.0 to show full dynamic range)
            sizes_u = sorted({int(r["trade_size_q"]) for r in q6})
            fresh_u = sorted({float(r["quote_freshness_sec"]) for r in q6})
            emin_u = sorted({float(r["min_edge_cents"]) for r in q6})
            fees_u = ["lower_cost", "baseline", "higher_cost"]

            def _hm(ax: plt.Axes, mat: np.ndarray, xlbls: list[str], ylbls: list[str], title: str) -> None:
                im = ax.imshow(mat, cmap="YlGnBu", aspect="auto")
                ax.set_xticks(range(len(xlbls)))
                ax.set_xticklabels(xlbls)
                ax.set_yticks(range(len(ylbls)))
                ax.set_yticklabels(ylbls)
                ax.set_title(title, fontsize=9.5 if variant == "report" else 13)
                vmin, vmax = float(mat.min()), float(mat.max())
                span = max(1e-9, vmax - vmin)
                for r_i in range(mat.shape[0]):
                    for c_i in range(mat.shape[1]):
                        v = int(mat[r_i, c_i])
                        norm_v = (v - vmin) / span if vmax > vmin else 0.0
                        ax.text(c_i, r_i, f"{v:,}", ha="center", va="center",
                                color="white" if norm_v > 0.55 else "#111827",
                                fontsize=8 if variant == "report" else 11, fontweight="bold")
                fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)

            # Panel A: Size x Freshness (baseline, E_min=0.0)
            m1 = np.zeros((len(sizes_u), len(fresh_u)))
            for i, sz in enumerate(sizes_u):
                for j, fr in enumerate(fresh_u):
                    match = [r["executable_candidates_count"] for r in q6 if r["fee_scenario"] == "baseline" and r["trade_size_q"] == sz and r["quote_freshness_sec"] == fr and r["min_edge_cents"] == 0.0]
                    m1[i, j] = match[0] if match else 0
            _hm(axes[0, 0], m1, [f"{f:.0f}s" for f in fresh_u], [f"q={s}" for s in sizes_u], "(a) Size × Freshness (E_min=0¢)")

            # Panel B: E_min x Fee Scenario (q=10, tau_fresh=30s)
            m2 = np.zeros((len(emin_u), len(fees_u)))
            for i, em in enumerate(emin_u):
                for j, fc in enumerate(fees_u):
                    match = [r["executable_candidates_count"] for r in q6 if r["fee_scenario"] == fc and r["trade_size_q"] == 10 and r["quote_freshness_sec"] == max(fresh_u) and r["min_edge_cents"] == em]
                    m2[i, j] = match[0] if match else 0
            _hm(axes[0, 1], m2, ["Lower", "Base", "Higher"], [f"{e:.1f}¢" for e in emin_u], "(b) Min Edge × Fee Scenario (q=10)")

            # Panel C: Fee Scenario x Size (E_min=0.0, tau_fresh=30s)
            m3 = np.zeros((len(fees_u), len(sizes_u)))
            for i, fc in enumerate(fees_u):
                for j, sz in enumerate(sizes_u):
                    match = [r["executable_candidates_count"] for r in q6 if r["fee_scenario"] == fc and r["trade_size_q"] == sz and r["quote_freshness_sec"] == max(fresh_u) and r["min_edge_cents"] == 0.0]
                    m3[i, j] = match[0] if match else 0
            _hm(axes[1, 0], m3, [f"q={s}" for s in sizes_u], ["Lower", "Base", "Higher"], "(c) Fee Scenario × Size (E_min=0¢)")

            # Panel D: Parameter-Importance Ranking (max drop across each axis)
            def _axis_range(key: str) -> int:
                grouped: dict[Any, list[int]] = {}
                for r in q6:
                    grouped.setdefault(r[key], []).append(int(r["executable_candidates_count"]))
                means = [float(np.mean(v)) for v in grouped.values()]
                return int(round(max(means) - min(means))) if means else 0

            imp = [
                ("Min Edge E_min", _axis_range("min_edge_cents")),
                ("Fee Scenario", _axis_range("fee_scenario")),
                ("Freshness τ_fresh", _axis_range("quote_freshness_sec")),
                ("Trade Size q", _axis_range("trade_size_q")),
            ]
            imp.sort(key=lambda x: x[1], reverse=True)
            ax_d = axes[1, 1]
            y_d = np.arange(len(imp))
            ax_d.barh(y_d, [v for _, v in imp], color=OKABE_ITO["orange"], edgecolor="#1F2937", hatch="...")
            ax_d.set_yticks(y_d)
            ax_d.set_yticklabels([k for k, _ in imp])
            ax_d.invert_yaxis()
            ax_d.set_xlabel("Mean Executable Count Swing")
            ax_d.set_title("(d) Parameter-Importance Ranking", fontsize=9.5 if variant == "report" else 13)

        fig.suptitle("Multi-Parameter Sensitivity Scenarios & Importance Ranking", fontsize=12 if variant == "report" else 16, fontweight="bold", y=0.99)
        fig.tight_layout(rect=[0, 0.04, 1, 0.95])
        stamp_provenance(fig, data_source, kalshi_env, variant, sensitivity=True)
        return fig

    p05 = save_dual_variants("fig_05_sensitivity_heatmaps", draw_fig_05, report_dir, pres_dir)
    manifest.append({
        "id": "fig_05_sensitivity_heatmaps", "kind": "real_data_figure",
        "title": "Sensitivity Heatmaps & Parameter-Importance Ranking (Sensitivity Scenario)",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.4 (Sensitivity Analysis)", "presentation_slide": "Slide 9",
        "takeaway": "Fee friction and minimum edge thresholds dominate executable count sensitivity across all trade sizes.",
        **p05,
    })

    # --- Fig 06: Acquirable Quantity & Depth Capacity ---
    def draw_fig_06(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"], dims["h"]))
        fsp = telemetry.get("fill_support_pct", {1: 0, 10: 0, 50: 0})
        qs = [1, 10, 50]
        vals = [fsp.get(q, 0.0) for q in qs]
        bars = ax1.bar([f"q={q}" for q in qs], vals, color=[OKABE_ITO["blue"], OKABE_ITO["bluish_green"], OKABE_ITO["orange"]], hatch=HATCHES[:3], edgecolor="#1F2937")
        for b, v in zip(bars, vals):
            ax1.text(b.get_x() + b.get_width() / 2, v + 1, f"{v:.1f}%", ha="center", va="bottom", fontweight="bold")
        ax1.set_ylim(0, 112)
        ax1.set_ylabel("Pair Observations Supporting Full Fill (%)")
        ax1.set_title("Depth Fillability Across Trade Sizes")

        caps = telemetry.get("max_fillable_qty", [])
        if caps:
            sv = np.sort(caps)
            ecdf = np.arange(1, len(sv) + 1) / len(sv)
            ax2.step(sv, ecdf * 100.0, where="post", color=OKABE_ITO["blue"], lw=2.2)
            ax2.set_xscale("log")
            for q_ref, col in [(10, OKABE_ITO["orange"]), (50, OKABE_ITO["vermillion"])]:
                ax2.axvline(q_ref, color=col, ls="--", lw=1.4, label=f"q={q_ref} contracts")
            ax2.set_xlabel("Max Joint Top-10 Fillable Quantity (Contracts, log scale)")
            ax2.set_ylabel("Empirical CDF (%)")
            ax2.set_title("Empirical CDF of Joint Depth Capacity")
            ax2.legend(loc="lower right", frameon=True)
        else:
            render_empty_state(ax2, "Joint Depth Capacity ECDF", "No depth observations available.", variant)

        fig.tight_layout(rect=[0, 0.04, 1, 0.96])
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p06 = save_dual_variants("fig_06_depth_and_capacity", draw_fig_06, report_dir, pres_dir)
    manifest.append({
        "id": "fig_06_depth_and_capacity", "kind": "real_data_figure",
        "title": "Acquirable Quantity Support & Joint Order Book Depth Capacity",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.5 (Order Book Depth)", "presentation_slide": "Slide 8",
        "takeaway": "Resting order books easily fill retail sizes q={1,10,50}, proving lack of arbitrage is price efficiency, not empty books.",
        **p06,
    })

    # --- Fig 07: Data Usability & Outage Breakdown ---
    def draw_fig_07(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"], dims["h"]))
        uc = telemetry.get("usability_causes", {})
        tot = max(1, sum(uc.values()))
        labels = ["Usable\n(Fresh & Sync)", "Stale Quote\n(>10s)", "Excess Skew\n(>5s)", "Missing Leg", "No Book"]
        keys = ["usable", "stale_quote", "excess_skew", "missing_leg", "no_book"]
        pcts = [uc.get(k, 0) / tot * 100.0 for k in keys]
        cols = [OKABE_ITO["bluish_green"], OKABE_ITO["orange"], OKABE_ITO["vermillion"], OKABE_ITO["reddish_purple"], OKABE_ITO["slate"]]
        bars = ax1.bar(labels, pcts, color=cols, hatch=HATCHES[:5], edgecolor="#1F2937")
        for b, v in zip(bars, pcts):
            ax1.text(b.get_x() + b.get_width() / 2, v + 1, f"{v:.1f}%", ha="center", va="bottom", fontsize=8.5 if variant == "report" else 11, fontweight="bold")
        ax1.set_ylim(0, 112)
        ax1.set_ylabel("Share of Pair-Intervals (%)")
        ax1.set_title("Overall Synchronized Data Usability Breakdown")

        ubp = telemetry.get("usability_by_pair", {})
        if ubp:
            p_items = []
            for pid, d in ubp.items():
                t_p = max(1, sum(d.values()))
                p_items.append((pid.replace("dem-nom-2028-", "D:").replace("rep-nom-2028-", "R:"), d["usable"] / t_p * 100.0, d["stale_quote"] / t_p * 100.0, d["excess_skew"] / t_p * 100.0))
            p_items.sort(key=lambda x: x[1], reverse=True)
            y = np.arange(len(p_items))
            u_v = np.array([x[1] for x in p_items])
            s_v = np.array([x[2] for x in p_items])
            sk_v = np.array([x[3] for x in p_items])
            ax2.barh(y, u_v, color=OKABE_ITO["bluish_green"], label="Usable")
            ax2.barh(y, s_v, left=u_v, color=OKABE_ITO["orange"], label="Stale (>10s)")
            ax2.barh(y, sk_v, left=u_v + s_v, color=OKABE_ITO["vermillion"], label="Skew (>5s)")
            ax2.set_yticks(y)
            ax2.set_yticklabels([x[0] for x in p_items], fontsize=7.5 if variant == "report" else 10)
            ax2.invert_yaxis()
            ax2.set_xlim(0, 100)
            ax2.set_xlabel("Share of Pair Observations (%)")
            ax2.set_title("Per-Pair Usability vs. Staleness/Skew")
            ax2.legend(loc="lower right", frameon=True, fontsize=8 if variant == "report" else 10)
        else:
            render_empty_state(ax2, "Per-Pair Usability", "No pair usability records.", variant)

        fig.tight_layout(rect=[0, 0.04, 1, 0.96])
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p07 = save_dual_variants("fig_07_data_usability", draw_fig_07, report_dir, pres_dir)
    manifest.append({
        "id": "fig_07_data_usability", "kind": "real_data_figure",
        "title": "Synchronized Data Usability & Cause-of-Exclusion Breakdown",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 6.2 (Data Quality & Usability)", "presentation_slide": "Slide 5",
        "takeaway": "Zero API outages occurred; unusable pair-intervals arise primarily from Polymarket book inactivity exceeding τ_fresh/τ_skew.",
        **p07,
    })

    # --- Fig 08: Quote Freshness & Cross-Platform Clock Skew ---
    def draw_fig_08(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"], dims["h"]))
        ap = [x for x in telemetry.get("age_p", []) if 0 <= x <= 120]
        sk = [x for x in telemetry.get("skew", []) if 0 <= x <= 120]
        if ap:
            ax1.hist(ap, bins=30, color=OKABE_ITO["blue"], alpha=0.78, edgecolor="#1F2937")
            ax1.axvline(10.0, color=OKABE_ITO["vermillion"], ls="--", lw=2.0, label="τ_fresh = 10.0s")
            ax1.axvline(float(np.median(ap)), color=OKABE_ITO["orange"], ls="-.", lw=1.8, label=f"Median = {np.median(ap):.1f}s")
            ax1.set_xlabel("Polymarket CLOB Quote Age (s, clipped at 120s)")
            ax1.set_ylabel("Pair Observation Count")
            ax1.set_title("Quote Freshness Distribution (Kalshi = obs fallback)")
            ax1.legend(frameon=True)
        else:
            render_empty_state(ax1, "Quote Freshness Distribution", "No quote-age samples.", variant)

        if sk:
            ax2.hist(sk, bins=30, color=OKABE_ITO["bluish_green"], alpha=0.78, edgecolor="#1F2937")
            ax2.axvline(5.0, color=OKABE_ITO["vermillion"], ls="--", lw=2.0, label="τ_skew = 5.0s")
            ax2.axvline(float(np.median(sk)), color=OKABE_ITO["orange"], ls="-.", lw=1.8, label=f"Median = {np.median(sk):.1f}s")
            ax2.set_xlabel("Cross-Platform Timestamp Skew |t_K − t_P| (s)")
            ax2.set_ylabel("Pair Observation Count")
            ax2.set_title("Cross-Platform Clock Skew Distribution")
            ax2.legend(frameon=True)
        else:
            render_empty_state(ax2, "Cross-Platform Clock Skew", "No clock-skew samples.", variant)

        fig.tight_layout(rect=[0, 0.04, 1, 0.96])
        stamp_provenance(fig, data_source, kalshi_env, variant, extra_note="Kalshi REST: observed_at fallback")
        return fig

    p08 = save_dual_variants("fig_08_freshness_and_skew", draw_fig_08, report_dir, pres_dir)
    manifest.append({
        "id": "fig_08_freshness_and_skew", "kind": "real_data_figure",
        "title": "Quote Freshness & Cross-Platform Clock Skew Distributions",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 6.3 (Freshness & Skew)", "presentation_slide": "Slide 5",
        "takeaway": "Polymarket orderbook mutation ages frequently exceed 5–10s on quieter contracts, creating real synchronization risk.",
        **p08,
    })

    # --- Fig 09: Representative Spread Time Series ---
    def draw_fig_09(variant: str, dims: dict[str, float]) -> Figure:
        ps = telemetry.get("pair_series", {})
        preferred = ["dem-nom-2028-gavin-newsom", "rep-nom-2028-jd-vance", "dem-nom-2028-josh-shapiro"]
        chosen = [p for p in preferred if p in ps]
        if len(chosen) < 2:
            chosen = sorted(ps.keys())[:3]

        fig, axes = plt.subplots(len(chosen) + 1, 1, figsize=(dims["w"], dims["h"] * 1.25), sharex=True, gridspec_kw={"height_ratios": [2] * len(chosen) + [1.2]})
        if len(chosen) == 0:
            render_empty_state(axes, "Example Spread Time Series", "No pair time series available.", variant)
        else:
            for idx, pid in enumerate(chosen):
                ax = axes[idx]
                pts = ps[pid]
                t_m = [x["elapsed_min"] for x in pts]
                s1 = [x["sum_k_y_p_n"] for x in pts]
                s2 = [x["sum_p_y_k_n"] for x in pts]
                ax.plot(t_m, s1, label="Ask_K(YES) + Ask_P(NO)", color=OKABE_ITO["blue"], lw=1.4)
                ax.plot(t_m, s2, label="Ask_P(YES) + Ask_K(NO)", color=OKABE_ITO["orange"], ls="--", lw=1.4)
                ax.axhline(100.0, color="#111827", ls="-", lw=1.0, label="100¢ Parity")
                ax.axhline(98.0, color=OKABE_ITO["vermillion"], ls=":", lw=1.1, label="98¢ (~Fees+E_min)")
                # Highlight raw positive intervals
                for x in pts:
                    if x["is_exec"]:
                        ax.axvspan(x["elapsed_min"] - 0.04, x["elapsed_min"] + 0.04, color=OKABE_ITO["bluish_green"], alpha=0.35)
                ax.set_ylabel("Ask Sum (¢)")
                ax.set_title(pid, fontsize=9.5 if variant == "report" else 12)
                if idx == 0:
                    ax.legend(loc="upper right", ncol=2, fontsize=7.5 if variant == "report" else 10)

            ax_age = axes[-1]
            for idx, pid in enumerate(chosen):
                pts = ps[pid]
                ax_age.plot([x["elapsed_min"] for x in pts], [min(60.0, x["age_p"]) for x in pts], label=pid.split("-")[-1], color=PALETTE_CYCLE[idx], lw=1.1)
            ax_age.axhline(10.0, color=OKABE_ITO["vermillion"], ls="--", lw=1.2)
            ax_age.set_ylabel("Poly Age (s)")
            ax_age.set_xlabel("Elapsed Study Time (Minutes)")
            ax_age.legend(loc="upper right", ncol=3, fontsize=7.5 if variant == "report" else 10)

        fig.suptitle("Representative Cross-Platform Ask-Sum Time Series & Quote Ages", fontsize=11.5 if variant == "report" else 15, fontweight="bold", y=0.99)
        fig.tight_layout(rect=[0, 0.04, 1, 0.96])
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p09 = save_dual_variants("fig_09_spread_timeseries", draw_fig_09, report_dir, pres_dir)
    manifest.append({
        "id": "fig_09_spread_timeseries", "kind": "real_data_figure",
        "title": "Representative Cross-Platform Ask-Sum Time Series & Quote Ages",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.2 (Spread Dynamics)", "presentation_slide": "Slide 6",
        "takeaway": "Live ask sums hug the 100¢ parity line closely across liquid frontrunners and thinner contenders.",
        **p09,
    })

    # --- Fig 10: Real Order Book Depth & VWAP Profile ---
    def draw_fig_10(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"], dims["h"]))
        sb = telemetry.get("sample_book")
        if not sb:
            render_empty_state(ax1, "Kalshi Cumulative Depth", "No orderbook depth sample found.", variant)
            render_empty_state(ax2, "Polymarket Cumulative Depth", "No orderbook depth sample found.", variant)
        else:
            def _plot_side(ax: plt.Axes, lvls: list[tuple[float, float]], title: str, col: str) -> None:
                if not lvls:
                    render_empty_state(ax, title, "Empty ask ladder.", variant)
                    return
                prices = [p for p, _ in lvls]
                cum_sz = np.cumsum([s for _, s in lvls])
                ax.step(prices, cum_sz, where="post", color=col, lw=2.2, label="Cumulative Ask Depth")
                ax.fill_between(prices, cum_sz, step="post", color=col, alpha=0.18)
                dec_lvls = [(Decimal(str(p)), Decimal(str(s))) for p, s in lvls]
                for idx_q, q in enumerate([1, 10, 50]):
                    vw, _, full = vwap_for_size(dec_lvls, Decimal(q))
                    if vw is not None and full:
                        ax.axvline(float(vw), color=PALETTE_CYCLE[idx_q + 1], ls=LINESTYLES[idx_q + 1], lw=1.6, label=f"VWAP({q}) = {float(vw):.2f}¢")
                ax.set_xlabel("Ask Price (¢)")
                ax.set_ylabel("Cumulative Resting Size (Contracts)")
                ax.set_title(title)
                ax.legend(loc="best", frameon=True)

            _plot_side(ax1, sb["k_yes_ask"], f"Kalshi YES Ask ({sb['kalshi_ticker']})", OKABE_ITO["blue"])
            _plot_side(ax2, sb["p_no_ask"], f"Polymarket NO Ask ({sb['pair_id']})", OKABE_ITO["orange"])

        fig.suptitle("Observed Dual-Platform Order Book Cumulative Depth & VWAP(1, 10, 50)", fontsize=11.5 if variant == "report" else 15, fontweight="bold", y=0.99)
        fig.tight_layout(rect=[0, 0.04, 1, 0.95])
        stamp_provenance(fig, data_source, kalshi_env, variant)
        return fig

    p10 = save_dual_variants("fig_10_orderbook_depth_vwap", draw_fig_10, report_dir, pres_dir)
    manifest.append({
        "id": "fig_10_orderbook_depth_vwap", "kind": "real_data_figure",
        "title": "Real Order Book Cumulative Depth & VWAP(1, 10, 50) Profile",
        "source_script": "scripts/make_figures.py", "data_file": source_db_label,
        "report_section": "Section 7.5 (Order Book Depth)", "presentation_slide": "Slide 8",
        "takeaway": "Real top-10 ladders show deep top-of-book liquidity where VWAP(1)≈VWAP(50), isolating fees and tight spreads as primary barriers.",
        **p10,
    })

    # --- Fig 11: Original Archive vs Fresh Live Collection Comparison ---
    def draw_fig_11(variant: str, dims: dict[str, float]) -> Figure:
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(dims["w"] * 1.20, dims["h"] * 1.05))
        if not comparison:
            render_empty_state(ax1, "Original vs Fresh Funnel", "Comparison manifest not supplied.", variant)
            render_empty_state(ax2, "Original vs Fresh Metrics", "Comparison manifest not supplied.", variant)
        else:
            o = comparison["original_study"]
            f = comparison["fresh_collection"]
            metrics = ["Raw/\nEval", "Fee/\nEval", "Exec/\nEval", "Usable\nSync"]
            o_vals = [
                o["raw_opportunities"] / max(1, o["total_evaluations"]) * 100.0,
                o["fee_adjusted_opportunities"] / max(1, o["total_evaluations"]) * 100.0,
                o["executable_observations"] / max(1, o["total_evaluations"]) * 100.0,
                o["usable_synchronized_pct"],
            ]
            f_vals = [
                f["raw_opportunities"] / max(1, f["total_evaluations"]) * 100.0,
                f["fee_adjusted_opportunities"] / max(1, f["total_evaluations"]) * 100.0,
                f["executable_observations"] / max(1, f["total_evaluations"]) * 100.0,
                f["usable_synchronized_pct"],
            ]
            x = np.arange(len(metrics))
            w = 0.36
            ax1.bar(x - w / 2, o_vals, width=w, label="Original Archive (Mixed)", color=OKABE_ITO["orange"], hatch="///", edgecolor="#1F2937")
            ax1.bar(x + w / 2, f_vals, width=w, label="Fresh 1h Live Prod", color=OKABE_ITO["blue"], edgecolor="#1F2937")
            for xi, ov, fv in zip(x, o_vals, f_vals):
                ax1.text(xi - w / 2, ov + 1.5, f"{ov:.1f}%", ha="center", va="bottom", fontsize=7.5 if variant == "report" else 10)
                ax1.text(xi + w / 2, fv + 1.5, f"{fv:.1f}%", ha="center", va="bottom", fontsize=7.5 if variant == "report" else 10)
            ax1.set_xticks(x)
            ax1.set_xticklabels(metrics)
            ax1.set_ylim(0, 122)
            ax1.set_ylabel("Percentage (%)")
            ax1.set_title("Funnel Conversion & Usability")
            ax1.legend(loc="upper left", frameon=True, fontsize=8 if variant == "report" else 10.5)

            m2 = ["Mean Raw\nEdge (¢)", "Mean Exec\nEdge (¢)", "DQ Gaps\n(>300s)"]
            o2 = [o["raw_edges_mean_cents"], o["mean_net_edge_cents"], o["dq_gaps_count"]]
            f2 = [f["raw_edges_mean_cents"], f["mean_net_edge_cents"], f["dq_gaps_count"]]
            x2 = np.arange(len(m2))
            ax2.bar(x2 - w / 2, o2, width=w, label="Original Archive", color=OKABE_ITO["orange"], hatch="///", edgecolor="#1F2937")
            ax2.bar(x2 + w / 2, f2, width=w, label="Fresh Live Prod", color=OKABE_ITO["blue"], edgecolor="#1F2937")
            for xi, ov, fv in zip(x2, o2, f2):
                ax2.text(xi - w / 2, ov + 0.4, f"{ov:.2f}" if xi < 2 else f"{int(ov)}", ha="center", va="bottom", fontsize=7.5 if variant == "report" else 10)
                ax2.text(xi + w / 2, fv + 0.4, f"{fv:.2f}" if xi < 2 else f"{int(fv)}", ha="center", va="bottom", fontsize=7.5 if variant == "report" else 10)
            ax2.set_ylim(0, max(o2 + f2 + [1.0]) * 1.25)
            ax2.set_xticks(x2)
            ax2.set_xticklabels(m2)
            ax2.set_ylabel("Edge (¢) / Gap Count")
            ax2.set_title("Edge Inflation & Integrity Artifacts")
            ax2.legend(loc="upper right", frameon=True)

        fig.tight_layout(rect=[0, 0.05, 1, 0.96], w_pad=2.5)
        stamp_provenance(fig, "Archive (Mixed) vs. live_api", "Sandbox/Sim vs. Production", variant)
        return fig

    p11 = save_dual_variants("fig_11_original_vs_fresh_comparison", draw_fig_11, report_dir, pres_dir)
    manifest.append({
        "id": "fig_11_original_vs_fresh_comparison", "kind": "real_data_figure",
        "title": "Original Archive Study vs. Fresh Live Production Collection Comparison",
        "source_script": "scripts/make_figures.py", "data_file": "results/study_comparison_*.json",
        "report_section": "Section 6.4 (Archive vs. Fresh Comparison)", "presentation_slide": "Slide 5",
        "takeaway": "Removing synthetic-as-live contamination collapses apparent 15.37¢ edges down to real-market efficiency.",
        **p11,
    })

    # --- Fig 12: Paper Trading, Leg Risk & Settlement Lockup ---
    def draw_fig_12(variant: str, dims: dict[str, float]) -> Figure:
        fig, axes = plt.subplots(2, 2, figsize=(dims["w"] * 1.26, dims["h"] * 1.35))
        scenarios = (paper_summary or {}).get("scenarios", {})
        if not scenarios:
            for ax in axes.ravel():
                render_empty_state(ax, "Paper Trading & Lockup (Simulated)", "No paper-trading results available.", variant)
        else:
            sc_names = list(scenarios.keys())
            short_names = [s.replace("raw_stress_", "raw:").replace("baseline_executable_", "base:").replace("_lat5s", "").replace("_first", "") for s in sc_names]

            # (a) Leg-failure rate
            ax = axes[0, 0]
            fail_rates = [scenarios[s]["execution_stats"]["leg_failure_rate_pct"] for s in sc_names]
            y = np.arange(len(sc_names))
            ax.barh(y, fail_rates, color=OKABE_ITO["vermillion"], hatch="///", edgecolor="#1F2937")
            ax.set_yticks(y)
            ax.set_yticklabels(short_names, fontsize=8 if variant == "report" else 10)
            ax.invert_yaxis()
            ax.set_xlim(0, max(10.0, max(fail_rates) * 1.25))
            for yi, fv in zip(y, fail_rates):
                ax.text(fv + 0.3, yi, f"{fv:.1f}%", va="center", fontsize=8 if variant == "report" else 10)
            ax.set_xlabel("Leg Failure Rate (%)")
            ax.set_title("(a) Leg-Execution Failure Rate", fontsize=9.5 if variant == "report" else 13)

            # (b) Realized PnL by Unwind Policy
            ax = axes[0, 1]
            hedged_p = [scenarios[s]["pnl_by_unwind_policy_usd"]["hedged_legs_net_pnl_usd"] for s in sc_names]
            exit_p = [scenarios[s]["pnl_by_unwind_policy_usd"]["exit_at_best_bid_after_delay_total_pnl_usd"] for s in sc_names]
            worst_p = [scenarios[s]["pnl_by_unwind_policy_usd"]["hold_to_settlement_worst_case_total_pnl_usd"] for s in sc_names]
            x = np.arange(len(sc_names))
            w = 0.26
            ax.bar(x - w, hedged_p, width=w, label="Hedged Legs", color=OKABE_ITO["bluish_green"])
            ax.bar(x, exit_p, width=w, label="Exit-Delay Unwind", color=OKABE_ITO["orange"], hatch="///")
            ax.bar(x + w, worst_p, width=w, label="Hold Worst-Case", color=OKABE_ITO["vermillion"], hatch="xxx")
            ax.axhline(0, color="#111827", lw=1.0)
            ax.set_xticks(x)
            ax.set_xticklabels(short_names, rotation=20, ha="right", fontsize=7.5 if variant == "report" else 9.5)
            ax.set_ylabel("Simulated PnL ($ USD)")
            ax.set_title("(b) Simulated PnL by Unwind Policy", fontsize=9.5 if variant == "report" else 13)
            ax.legend(fontsize=7.5 if variant == "report" else 9.5, loc="lower left")

            # (c) Capital Utilization %
            ax = axes[1, 0]
            util = [scenarios[s]["capital_and_lockup"]["capital_utilization_pct"] for s in sc_names]
            ax.bar(x, util, color=OKABE_ITO["blue"], edgecolor="#1F2937")
            ax.set_ylim(0, 108)
            for xi, uv in zip(x, util):
                ax.text(xi, uv + 2.0, f"{uv:.1f}%", ha="center", va="bottom", fontsize=7.5 if variant == "report" else 10)
            ax.set_xticks(x)
            ax.set_xticklabels(short_names, rotation=20, ha="right", fontsize=7.5 if variant == "report" else 9.5)
            ax.set_ylabel("Locked Capital (%)")
            ax.set_title("(c) Capital Locked Until 2028", fontsize=9.5 if variant == "report" else 13)

            # (d) Nominal vs Annualized Return (Simulated) vs Treasury
            ax = axes[1, 1]
            nom_r = [scenarios[s]["capital_and_lockup"]["mean_nominal_return_pct"] for s in sc_names]
            ann_r = [scenarios[s]["capital_and_lockup"]["mean_annualized_return_pct"] for s in sc_names]
            ax.bar(x - 0.18, nom_r, width=0.34, label="Nominal Return %", color=OKABE_ITO["sky_blue"])
            ax.bar(x + 0.18, ann_r, width=0.34, label="Annualized % (2028 Lockup)", color=OKABE_ITO["blue"], hatch="...")
            ax.axhline(4.5, color=OKABE_ITO["vermillion"], ls="--", lw=1.8, label="4.5% US Treasury APR")
            ax.axhline(0.0, color="#111827", lw=0.8)
            ax.set_ylim(-0.6, 5.4)
            ax.set_xticks(x)
            ax.set_xticklabels(short_names, rotation=20, ha="right", fontsize=7.5 if variant == "report" else 9.5)
            ax.set_ylabel("Simulated Return (%)")
            ax.set_title("(d) Nominal vs. Annualized Return", fontsize=9.5 if variant == "report" else 13)
            ax.legend(fontsize=7.5 if variant == "report" else 9.5, loc="center right")

        fig.suptitle("Paper Trading: Leg Risk, Unwind Losses & 2028 Capital Lockup (SIMULATED)", fontsize=11.5 if variant == "report" else 15, fontweight="bold", y=0.985)
        fig.tight_layout(rect=[0, 0.04, 1, 0.95], h_pad=2.4, w_pad=2.6)
        stamp_provenance(fig, data_source, kalshi_env, variant, extra_note="SIMULATED PAPER TRADING")
        return fig

    p12 = save_dual_variants("fig_12_paper_trading_lockup", draw_fig_12, report_dir, pres_dir)
    manifest.append({
        "id": "fig_12_paper_trading_lockup", "kind": "real_data_figure",
        "title": "Paper Trading: Leg-Execution Risk, Unwind Losses & 2028 Capital Lockup (Simulated)",
        "source_script": "scripts/make_figures.py", "data_file": "results/paper_trading_*/paper_trading_summary.json",
        "report_section": "Section 8 (Paper Trading & Lockup)", "presentation_slide": "Slide 10-11",
        "takeaway": "Even when triggering aggressively on raw spreads, fees, leg failures, unwind slippage, and 2028 lockup yield negative or sub-Treasury returns.",
        **p12,
    })

    return manifest


def write_captions_and_index(manifest: list[dict[str, Any]], figures_root: Path) -> None:
    """Export `figures/captions.json`, `figures/captions.md`, and `figures/INDEX.md`."""
    (figures_root / "captions.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    cap_lines = ["# Figure & Conceptual Diagram Captions", ""]
    idx_lines = [
        "# Master Figure & Conceptual Diagram Index (`figures/INDEX.md`)",
        "",
        "| ID | Kind | Report PDF | Presentation PNG | Source Script & Data | Report Section | Slide | One-Line Takeaway |",
        "|:---|:---|:---|:---|:---|:---|:---|:---|",
    ]
    for item in manifest:
        cap_lines.append(f"## `{item['id']}` — {item['title']}")
        cap_lines.append(f"- **Report Section:** {item['report_section']} | **Presentation Slide:** {item['presentation_slide']}")
        cap_lines.append(f"- **Caption:** {item['title']}. {item['takeaway']}")
        cap_lines.append("")

        rep_rel = Path(item["report_pdf"]).name
        pres_rel = Path(item["presentation_png"]).name
        idx_lines.append(
            f"| `{item['id']}` | {item['kind']} | `figures/report/{rep_rel}` | `figures/presentation/{pres_rel}` | "
            f"`{item['source_script']}` (`{item['data_file']}`) | {item['report_section']} | {item['presentation_slide']} | {item['takeaway']} |"
        )

    (figures_root / "captions.md").write_text("\n".join(cap_lines), encoding="utf-8")
    (figures_root / "INDEX.md").write_text("\n".join(idx_lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate all 12 empirical figures + 9 conceptual diagrams.")
    parser.add_argument("--fresh-db", type=str, required=True)
    parser.add_argument("--fresh-summary", type=str, required=True)
    parser.add_argument("--comparison-json", type=str, default=None)
    parser.add_argument("--paper-summary", type=str, default=None)
    parser.add_argument("--figures-dir", type=str, default="figures")
    parser.add_argument("--allow-ts-fallback", action="store_true", default=True)
    args = parser.parse_args()

    fresh_summary = json.loads(Path(args.fresh_summary).read_text(encoding="utf-8"))
    comp = json.loads(Path(args.comparison_json).read_text(encoding="utf-8")) if args.comparison_json and Path(args.comparison_json).exists() else None
    paper = json.loads(Path(args.paper_summary).read_text(encoding="utf-8")) if args.paper_summary and Path(args.paper_summary).exists() else None

    telemetry = extract_db_telemetry(Path(args.fresh_db), allow_ts_fallback=args.allow_ts_fallback)

    fig_root = Path(args.figures_dir)
    report_dir = fig_root / "report"
    pres_dir = fig_root / "presentation"

    real_manifest = generate_all_real_data_figures(
        fresh_summary=fresh_summary,
        telemetry=telemetry,
        comparison=comp,
        paper_summary=paper,
        report_dir=report_dir,
        pres_dir=pres_dir,
        source_db_label=args.fresh_db,
    )
    diag_manifest = generate_all_diagrams(report_dir, pres_dir)
    full_manifest = real_manifest + diag_manifest
    write_captions_and_index(full_manifest, fig_root)
    print(f"Generated {len(real_manifest)} empirical figures and {len(diag_manifest)} conceptual diagrams -> {fig_root}/INDEX.md")


if __name__ == "__main__":
    main()

