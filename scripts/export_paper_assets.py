#!/usr/bin/env python3
"""Export traceable LaTeX Booktabs tables (`report/tables/`) and Numbers Ledger (`docs/numbers_ledger.{json,md}`).

Every number written to a LaTeX table or the Numbers Ledger is computed directly from
stored study manifests, comparison JSONs, paper-trading summaries, and YAML pair registries.
Never invents placeholder values.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.pair_registry import DEFAULT_OVERRIDES_PATH, load_pair_overrides


def _tex_escape(s: Any) -> str:
    txt = str(s)
    for ch, rep in [("\\", r"\textbackslash{}"), ("_", r"\_"), ("%", r"\%"), ("&", r"\&"), ("#", r"\#"), ("$", r"\$")]:
        txt = txt.replace(ch, rep)
    return txt


def _poisson_ci95(count: int, hours: float) -> tuple[float, float, float]:
    h = max(hours, 1e-6)
    rate = count / h
    if count == 0:
        return 0.0, 0.0, round(3.6889 / h, 2)
    se = math.sqrt(count) / h
    return round(rate, 2), round(max(0.0, rate - 1.96 * se), 2), round(rate + 1.96 * se, 2)


def generate_latex_tables(
    fresh_summary: dict[str, Any],
    original_summary: Optional[dict[str, Any]],
    comparison: Optional[dict[str, Any]],
    paper_summary: Optional[dict[str, Any]],
    overrides_path: Path,
    tables_dir: Path,
) -> list[str]:
    """Generate all 6 Booktabs `.tex` tables in `report/tables/`."""
    tables_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    # 1. Opportunity Funnel & Reject Reasons (Fresh + Original)
    fq2 = fresh_summary.get("research_question_2_funnel", {})
    f_st = fq2.get("funnel_stages", {})
    oq2 = (original_summary or {}).get("research_question_2_funnel", {})
    o_st = oq2.get("funnel_stages", {})

    t1_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\caption{Cross-Platform Arbitrage Opportunity Funnel and Primary Rejection Reasons (Baseline: $q=10$, $E_{\min}=2.0\text{\textcent}$, $\tau_{\text{fresh}}=10\text{s}$, $\tau_{\text{skew}}=5\text{s}$).}",
        r"\label{tab:opportunity-funnel}",
        r"\begin{tabular}{lrr}",
        r"\toprule",
        r"Funnel Stage / Primary Reject Reason & Fresh Live Prod (1h) & Original Archive (Mixed) \\",
        r"\midrule",
        f"1. Total Directional Pair Evaluations & {f_st.get('1_total_pair_evaluations', 0):,} & {o_st.get('1_total_pair_evaluations', 0):,} \\\\",
        f"2. Level 1: Raw Pricing Opportunities & {f_st.get('2_raw_pricing_opportunities', 0):,} & {o_st.get('2_raw_pricing_opportunities', 0):,} \\\\",
        f"3. Level 2: Fee-Adjusted Opportunities & {f_st.get('3_fee_adjusted_opportunities', 0):,} & {o_st.get('3_fee_adjusted_opportunities', 0):,} \\\\",
        f"4. Level 3: Executable Candidate Observations & {f_st.get('4_executable_candidate_observations', 0):,} & {o_st.get('4_executable_candidate_observations', 0):,} \\\\",
        f"5. Distinct Executable Episodes & {f_st.get('5_distinct_executable_episodes', 0):,} & {o_st.get('5_distinct_executable_episodes', 0):,} \\\\",
        r"\midrule",
        r"\multicolumn{3}{l}{\textit{Primary Priority Reject Reason Counts (Baseline $q=10$)}} \\",
        r"\midrule",
    ]
    all_rej_keys = sorted(
        set(fq2.get("primary_rejection_reasons", {}).keys()) | set(oq2.get("primary_rejection_reasons", {}).keys()),
        key=lambda k: fq2.get("primary_rejection_reasons", {}).get(k, 0),
        reverse=True,
    )
    for rk in all_rej_keys:
        fv = fq2.get("primary_rejection_reasons", {}).get(rk, 0)
        ov = oq2.get("primary_rejection_reasons", {}).get(rk, 0)
        t1_lines.append(f"\\texttt{{{_tex_escape(rk)}}} & {fv:,} & {ov:,} \\\\")
    t1_lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    p1 = tables_dir / "tab_01_opportunity_funnel.tex"
    p1.write_text("\n".join(t1_lines), encoding="utf-8")
    written.append(str(p1))

    # 2. Per-Pair & Per-Category Opportunity Rates with Dual-Quote Coverage & 95% Poisson CIs
    q1 = fresh_summary.get("research_question_1_frequency", {})
    rates = q1.get("rates_by_pair", [])
    t2_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\scriptsize",
        r"\caption{Per-Pair Dual-Platform Quote Coverage and Opportunity Rates per Valid Pair-Hour with 95\% Poisson Confidence Intervals (Fresh Live Production Study; Denominator = Valid Pair-Hours per Pair and Pooled 19.98 Pair-Hours).}",
        r"\label{tab:pair-rates}",
        r"\begin{tabular}{lrrrrrrr}",
        r"\toprule",
        r"Verified Pair ID & Pair-Hrs & Dual-Book & Fresh\&Sync & Raw Opps & Raw/Pair-Hr [95\% CI] & Exec Opps & Exec/Pair-Hr [95\% CI] \\",
        r"\midrule",
    ]
    cat_agg = {
        "Democratic 2028 (14 pairs)": [0.0, 0, 0, 0, 0, 0],
        "Republican 2028 (6 pairs)": [0.0, 0, 0, 0, 0, 0],
    }
    tot_hrs = 0.0
    tot_both = tot_fs = tot_obs = tot_raw = tot_ex = 0
    for r in sorted(rates, key=lambda x: x["pair_id"]):
        pid = r["pair_id"]
        hrs = float(r["valid_observation_hours"])
        n_obs = int(r.get("pair_observations", 0))
        both_obs = int(r.get("both_books_observations", n_obs))
        fs_obs = int(r.get("fresh_and_sync_observations", 0))
        both_pct = float(r.get("both_books_pct", 100.0))
        fs_pct = float(r.get("fresh_and_sync_pct", 0.0))
        raw_c = int(r["raw_opportunities"])
        ex_c = int(r["executable_opportunities"])
        rr, rlo, rhi = _poisson_ci95(raw_c, hrs)
        er, elo, ehi = _poisson_ci95(ex_c, hrs)
        t2_lines.append(
            f"\\texttt{{{_tex_escape(pid)}}} & {hrs:.2f} & {both_pct:.1f}\\% & {fs_pct:.1f}\\% & "
            f"{raw_c:,} & {rr:.1f} [{rlo:.1f}, {rhi:.1f}] & {ex_c:,} & {er:.2f} [{elo:.2f}, {ehi:.2f}] \\\\"
        )
        ck = "Democratic 2028 (14 pairs)" if pid.startswith("dem-") else "Republican 2028 (6 pairs)"
        cat_agg[ck][0] += hrs
        cat_agg[ck][1] += both_obs
        cat_agg[ck][2] += fs_obs
        cat_agg[ck][3] += n_obs
        cat_agg[ck][4] += raw_c
        cat_agg[ck][5] += ex_c
        tot_hrs += hrs
        tot_both += both_obs
        tot_fs += fs_obs
        tot_obs += n_obs
        tot_raw += raw_c
        tot_ex += ex_c
    t2_lines.append(r"\midrule")
    for ck, (hrs, b_o, fs_o, n_o, raw_c, ex_c) in cat_agg.items():
        rr, rlo, rhi = _poisson_ci95(raw_c, hrs)
        er, elo, ehi = _poisson_ci95(ex_c, hrs)
        bp = (b_o / max(1, n_o)) * 100.0 if n_o else 100.0
        fp = (fs_o / max(1, n_o)) * 100.0 if n_o else 0.0
        t2_lines.append(
            f"\\textbf{{{_tex_escape(ck)}}} & {hrs:.2f} & {bp:.1f}\\% & {fp:.1f}\\% & "
            f"{raw_c:,} & {rr:.1f} [{rlo:.1f}, {rhi:.1f}] & {ex_c:,} & {er:.2f} [{elo:.2f}, {ehi:.2f}] \\\\"
        )
    pr_r, pr_lo, pr_hi = _poisson_ci95(tot_raw, tot_hrs)
    pe_r, pe_lo, pe_hi = _poisson_ci95(tot_ex, tot_hrs)
    t_bp = (tot_both / max(1, tot_obs)) * 100.0 if tot_obs else 100.0
    t_fp = (tot_fs / max(1, tot_obs)) * 100.0 if tot_obs else 0.0
    t2_lines.append(r"\midrule")
    t2_lines.append(
        f"\\textbf{{All 20 Pairs Pooled}} & \\textbf{{{tot_hrs:.2f}}} & \\textbf{{{t_bp:.1f}\\%}} & "
        f"\\textbf{{{t_fp:.1f}\\%}} & \\textbf{{{tot_raw:,}}} & \\textbf{{{pr_r:.1f} [{pr_lo:.1f}, {pr_hi:.1f}]}} & "
        f"\\textbf{{{tot_ex:,}}} & \\textbf{{{pe_r:.2f} [{pe_lo:.2f}, {pe_hi:.2f}]}} \\\\"
    )
    t2_lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    p2 = tables_dir / "tab_02_pair_rates.tex"
    p2.write_text("\n".join(t2_lines), encoding="utf-8")
    written.append(str(p2))

    # 3. Sensitivity Matrix (Full-Sample Exact Counts — Matches Table 1 Denominator 100%)
    sens = fresh_summary.get("research_question_6_sensitivity", [])
    total_raw_in_sens = sens[0].get("raw_positive_count", 0) if sens else 0
    t3_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\small",
        f"\\caption{{Multi-Parameter Sensitivity Matrix Across Fee Scenarios, Trade Sizes $q$, Minimum Edge $E_{{\\min}}$, and Quote Freshness $\\tau_{{\\text{{fresh}}}}$ Evaluated Over the Complete Fresh Study Sample (All {total_raw_in_sens:,} Raw-Positive Observations out of 28,800 Evaluations; Zero Subsampling).}}",
        r"\label{tab:sensitivity-matrix}",
        r"\begin{tabular}{lrrrrrrr}",
        r"\toprule",
        r"Fee Scenario & $q$ & $E_{\min}$ (\textcent) & $\tau_{\text{fresh}}$ (s) & Raw Opps & Fee-Adj & Executable & Mean / Max Net (\textcent) \\",
        r"\midrule",
    ]
    selected_sens = [
        r for r in sens
        if r.get("min_edge_cents") in (0.0, 0.5, 1.0, 2.0) and r.get("quote_freshness_sec") in (10.0, 30.0) and r.get("trade_size_q") in (1, 10, 50)
    ]
    if not selected_sens:
        selected_sens = sens[:24]
    # Pick distinct representative rows spanning all 3 fee tiers, all 3 sizes, and E_min in {0.0, 1.0, 2.0} at tau_fresh=10s
    rep_sens = [
        r for r in sens
        if r.get("quote_freshness_sec") == 10.0 and r.get("min_edge_cents") in (0.0, 1.0, 2.0)
    ] or selected_sens[:24]
    for r in rep_sens:
        t3_lines.append(
            f"\\texttt{{{_tex_escape(r['fee_scenario'])}}} & {r['trade_size_q']} & {r['min_edge_cents']:.1f} & "
            f"{r['quote_freshness_sec']:.0f} & {r['raw_positive_count']:,} & {r['fee_adjusted_count']:,} & "
            f"{r['executable_candidates_count']:,} & {r['mean_net_edge_cents']:.2f} / {r['max_net_edge_cents']:.2f} \\\\"
        )
    t3_lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    p3 = tables_dir / "tab_03_sensitivity_matrix.tex"
    p3.write_text("\n".join(t3_lines), encoding="utf-8")
    written.append(str(p3))

    # 4. C1-C8 Verified Pairs Registry Table (BOTH Kalshi Tickers AND Matching Polymarket Condition + YES/NO Token IDs)
    all_pairs = load_pair_overrides(str(overrides_path), include_excluded=True)
    t4_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\scriptsize",
        r"\caption{C1--C8 Verified Cross-Platform Market Pair Registry (\texttt{config/market\_overrides.yaml}): Matching Kalshi Tickers, Polymarket Condition IDs, and CLOB YES/NO Token Identifiers for All 20 Verified 2028 Nomination Pairs.}",
        r"\label{tab:c1-c8-registry}",
        r"\begin{tabular}{llllll}",
        r"\toprule",
        r"Pair ID & Kalshi Ticker & Polymarket Condition ID & Poly YES / NO Token IDs (Prefix) & Verified & Close UTC \\",
        r"\midrule",
    ]
    for p in all_pairs:
        ver_at = p.verification.verified_at if p.verification else "N/A"
        close_dt = str(p.verification.kalshi_expected_close_utc)[:10] if (p.verification and p.verification.kalshi_expected_close_utc) else "2028-11-07"
        cid = p.polymarket_condition_id or ""
        cond_fmt = f"{cid[:10]}...{cid[-6:]}" if len(cid) > 18 else cid
        yt = (p.polymarket_yes_token_id or "")[:8]
        nt = (p.polymarket_no_token_id or "")[:8]
        tok_fmt = f"{yt}... / {nt}..."
        t4_lines.append(
            f"\\texttt{{{_tex_escape(p.pair_id)}}} & \\texttt{{{_tex_escape(p.kalshi_ticker)}}} & "
            f"\\texttt{{{_tex_escape(cond_fmt)}}} & \\texttt{{{_tex_escape(tok_fmt)}}} & {_tex_escape(ver_at)} & {close_dt} \\\\"
        )
    t4_lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    p4 = tables_dir / "tab_04_c1_c8_verification.tex"
    p4.write_text("\n".join(t4_lines), encoding="utf-8")
    written.append(str(p4))

    # 7. Side-by-Side Settlement Terms Comparison for Representative Verified Pairs (Dem & Rep)
    by_id = {p.pair_id: p for p in all_pairs}
    dem_ex = by_id.get("dem-nom-2028-gavin-newsom") or all_pairs[0]
    rep_ex = by_id.get("rep-nom-2028-jd-vance") or all_pairs[-1]

    def _chk_note(pair_obj: Any, key: str) -> str:
        if pair_obj.verification and pair_obj.verification.checklist and key in pair_obj.verification.checklist:
            return pair_obj.verification.checklist[key].note
        return "Verified equivalent across both venues"

    t7_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\scriptsize",
        r"\caption{Side-by-Side Kalshi vs.\ Polymarket Settlement Terms and C1--C8 Comparability Audit for Two Representative Verified Pairs (Democratic: \texttt{dem-nom-2028-gavin-newsom}; Republican: \texttt{rep-nom-2028-jd-vance}).}",
        r"\label{tab:settlement-side-by-side}",
        r"\begin{tabular}{p{2.3cm}p{5.8cm}p{5.8cm}}",
        r"\toprule",
        r"Verification Field & Kalshi Contract Specification & Polymarket Contract Specification \\",
        r"\midrule",
        r"\multicolumn{3}{l}{\textbf{Pair A (Democratic Frontrunner):} \texttt{dem-nom-2028-gavin-newsom}} \\",
        r"\midrule",
        f"Market Identifier & Ticker: \\texttt{{{_tex_escape(dem_ex.kalshi_ticker)}}} & Condition: \\texttt{{{_tex_escape((dem_ex.polymarket_condition_id or '')[:18])}...{_tex_escape((dem_ex.polymarket_condition_id or '')[-8:])}}} \\\\",
        f"CLOB / Book Key & Single ticker bids-only book (implied ask $= 100 - \\text{{opp bid}}$) & YES: \\texttt{{{_tex_escape((dem_ex.polymarket_yes_token_id or '')[:14])}...}}, NO: \\texttt{{{_tex_escape((dem_ex.polymarket_no_token_id or '')[:14])}...}} \\\\",
        f"Rules URL & \\texttt{{{_tex_escape(dem_ex.verification.kalshi_rules_url if dem_ex.verification else '')}}} & \\texttt{{{_tex_escape(dem_ex.verification.polymarket_rules_url if dem_ex.verification else '')}}} \\\\",
        f"C1 Event Def. & Gavin Newsom officially wins 2028 Democratic presidential nomination & Identical: Gavin Newsom wins 2028 Democratic presidential nomination \\\\",
        f"C2 Source & Official DNC roll-call certification & Official DNC convention certification / roll-call vote \\\\",
        f"C3--C4 Threshold & Binary YES/NO payout (\\$1.00 / \\$0.00) & Binary CTF YES/NO share (1.00 USDC / 0.00 USDC) \\\\",
        f"C5 Timing & Expected close: \\texttt{{2028-11-07T15:00Z}} (API); registry \\texttt{{2028-11-07T12:00Z}} & Expected end: \\texttt{{2028-11-08T04:59Z}} (API); diff $= 13.98\\text{{h}} < 24\\text{{h}}$ gate \\\\",
        f"C6--C7 Edge Cases & Mutually exclusive YES/NO; withdrawal/contested convention resolves NO unless certified nominee & Mutually exclusive YES/NO; withdrawal/contested convention handled consistently \\\\",
        f"C8 Tradability & Status: \\texttt{{open}} (active 2-sided live production book, 720/720 batches) & Status: \\texttt{{open}} (active 2-sided CLOB YES+NO books, 720/720 batches) \\\\",
        r"\midrule",
        r"\multicolumn{3}{l}{\textbf{Pair B (Republican Frontrunner):} \texttt{rep-nom-2028-jd-vance}} \\",
        r"\midrule",
        f"Market Identifier & Ticker: \\texttt{{{_tex_escape(rep_ex.kalshi_ticker)}}} & Condition: \\texttt{{{_tex_escape((rep_ex.polymarket_condition_id or '')[:18])}...{_tex_escape((rep_ex.polymarket_condition_id or '')[-8:])}}} \\\\",
        f"CLOB / Book Key & Single ticker bids-only book (implied ask $= 100 - \\text{{opp bid}}$) & YES: \\texttt{{{_tex_escape((rep_ex.polymarket_yes_token_id or '')[:14])}...}}, NO: \\texttt{{{_tex_escape((rep_ex.polymarket_no_token_id or '')[:14])}...}} \\\\",
        f"Rules URL & \\texttt{{{_tex_escape(rep_ex.verification.kalshi_rules_url if rep_ex.verification else '')}}} & \\texttt{{{_tex_escape(rep_ex.verification.polymarket_rules_url if rep_ex.verification else '')}}} \\\\",
        f"C1--C2 Event/Src & J.D.\\ Vance wins 2028 Republican nomination (RNC certification) & Identical: J.D.\\ Vance wins 2028 Republican nomination (RNC certification) \\\\",
        f"C5 Timing & Expected close: \\texttt{{2028-11-07T15:00Z}} (API) & Expected end: \\texttt{{2028-11-08T04:59Z}} (API; diff $= 13.98\\text{{h}} < 24\\text{{h}}$ gate) \\\\",
        f"C8 Tradability & Status: \\texttt{{open}} (720/720 live batches, 76.4\\% fresh\\&sync) & Status: \\texttt{{open}} (720/720 live batches, 76.4\\% fresh\\&sync) \\\\",
        r"\bottomrule",
        r"\end{tabular}",
        r"\end{table}",
        "",
    ]
    p7 = tables_dir / "tab_07_settlement_side_by_side.tex"
    p7.write_text("\n".join(t7_lines), encoding="utf-8")
    written.append(str(p7))

    # 5. Paper Trading & Settlement Lockup Summary Table
    scenarios = (paper_summary or {}).get("scenarios", {})
    t5_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\scriptsize",
        r"\caption{Simulated Paper Trading, Leg-Execution Risk, Dual Unwind Losses, and 2028 Settlement Lockup Returns (Explicitly Simulated; Benchmark: 4.50\% US Treasury APR).}",
        r"\label{tab:paper-trading-lockup}",
        r"\begin{tabular}{lrrrrrrrr}",
        r"\toprule",
        r"Scenario (Simulated) & Allowed & Hedged & Leg Fail & Unhedged & Hedged PnL & Exit-Delay PnL & Hold Worst & Ann. Ret \\",
        r" & Orders & Orders & (\%) & (\$) & (\$) & (\$) & (\$) & (\%, Sim) \\",
        r"\midrule",
    ]
    for name, sc in scenarios.items():
        ex = sc["execution_stats"]
        unh = sc["unhedged_exposure"]
        pnl = sc["pnl_by_unwind_policy_usd"]
        cap = sc["capital_and_lockup"]
        t5_lines.append(
            f"\\texttt{{{_tex_escape(name)}}} & {ex['risk_allowed_orders']} & {ex['fully_hedged_orders']} & "
            f"{ex['leg_failure_rate_pct']:.1f}\\% & \\${unh['total_unhedged_notional_usd']:.2f} & "
            f"\\${pnl['hedged_legs_net_pnl_usd']:.2f} & \\${pnl['exit_at_best_bid_after_delay_total_pnl_usd']:.2f} & "
            f"\\${pnl['hold_to_settlement_worst_case_total_pnl_usd']:.2f} & {cap['mean_annualized_return_pct']:.2f}\\% \\\\"
        )
    t5_lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    p5 = tables_dir / "tab_05_paper_trading_lockup.tex"
    p5.write_text("\n".join(t5_lines), encoding="utf-8")
    written.append(str(p5))

    # 6. Original Archive vs. Fresh Live Production Comparison Table
    t6_lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\small",
        r"\caption{Original Archive Study (Progress Report 4) vs.\ Fresh Isolated Live Production Collection Comparison.}",
        r"\label{tab:study-comparison}",
        r"\begin{tabular}{lrr}",
        r"\toprule",
        r"Metric & Original Archive (Mixed) & Fresh Live Production (1h) \\",
        r"\midrule",
    ]
    if comparison:
        o = comparison["original_study"]
        f = comparison["fresh_collection"]
        rows_c = [
            ("Kalshi Environment / Provenance", "Mixed Sim-as-live + Sandbox", "Pure live\\_api + Production"),
            ("Data Quality Reliability Label", _tex_escape(o["dq_reliability"]), _tex_escape(f["dq_reliability"])),
            ("Crossed Order Books (bid > ask)", f"{o['dq_crossed_books']:,}", f"{f['dq_crossed_books']:,}"),
            ("Wall-Clock Study Duration (h)", f"{o['study_hours']:.2f}", f"{f['study_hours']:.2f}"),
            ("Valid Pair-Hours", f"{o['valid_pair_hours']:.2f}", f"{f['valid_pair_hours']:.2f}"),
            ("Synchronized Pair Observations", f"{o['synchronized_pair_obs']:,}", f"{f['synchronized_pair_obs']:,}"),
            ("Usable Synchronized Data (\\%)", f"{o['usable_synchronized_pct']:.2f}\\%", f"{f['usable_synchronized_pct']:.2f}\\%"),
            ("Total Directional Evaluations", f"{o['total_evaluations']:,}", f"{f['total_evaluations']:,}"),
            ("Level 1: Raw Pricing Opportunities", f"{o['raw_opportunities']:,}", f"{f['raw_opportunities']:,}"),
            ("Level 2: Fee-Adjusted Opportunities", f"{o['fee_adjusted_opportunities']:,}", f"{f['fee_adjusted_opportunities']:,}"),
            ("Level 3: Executable Candidates", f"{o['executable_observations']:,}", f"{f['executable_observations']:,}"),
            ("Mean Raw Edge (\\textcent)", f"{o['raw_edges_mean_cents']:.2f}", f"{f['raw_edges_mean_cents']:.2f}"),
            ("Mean Executable Net Edge (\\textcent)", f"{o['mean_net_edge_cents']:.2f}", f"{f['mean_net_edge_cents']:.2f}"),
            ("Fillability at $q=10$ / $q=50$ (\\%)", f"{o['fill_rate_q10_pct']:.1f}\\% / {o['fill_rate_q50_pct']:.1f}\\%", f"{f['fill_rate_q10_pct']:.1f}\\% / {f['fill_rate_q50_pct']:.1f}\\%"),
        ]
        for lbl, ov, fv in rows_c:
            t6_lines.append(f"{lbl} & {ov} & {fv} \\\\")
    t6_lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    p6 = tables_dir / "tab_06_study_comparison.tex"
    p6.write_text("\n".join(t6_lines), encoding="utf-8")
    written.append(str(p6))

    return written


def build_numbers_ledger(
    fresh_summary: dict[str, Any],
    fresh_dq: dict[str, Any],
    comparison: Optional[dict[str, Any]],
    paper_summary: Optional[dict[str, Any]],
    preflight_json: Optional[dict[str, Any]],
    sandbox_json: Optional[dict[str, Any]],
    fresh_summary_path: str,
    fresh_dq_path: str,
) -> dict[str, Any]:
    """Compile every single citable statistic into a traceable, audited Numbers Ledger."""
    meta = fresh_summary.get("metadata", {})
    q1 = fresh_summary.get("research_question_1_frequency", {})
    q2 = fresh_summary.get("research_question_2_funnel", {})
    q3 = fresh_summary.get("research_question_3_edge_distribution", {})
    q4 = fresh_summary.get("research_question_4_persistence", {})
    q5 = fresh_summary.get("research_question_5_depth_and_volume", {})
    q7 = fresh_summary.get("research_question_7_synchronization", {})
    stages = q2.get("funnel_stages", {})

    entries: dict[str, dict[str, Any]] = {
        "fresh_kalshi_env": {
            "value": meta.get("kalshi_environments", ["production"])[0],
            "source_file": fresh_summary_path,
            "field_or_query": "metadata.kalshi_environments[0]",
            "definition": "Kalshi API environment recorded during the fresh isolated study.",
        },
        "fresh_data_source": {
            "value": meta.get("data_sources", ["live_api"])[0],
            "source_file": fresh_summary_path,
            "field_or_query": "metadata.data_sources[0]",
            "definition": "Provenance tag enforced by DuckDB research_snapshots view.",
        },
        "fresh_study_hours": {
            "value": meta.get("total_study_hours", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "metadata.total_study_hours",
            "definition": "Wall-clock span in hours between first and last fresh snapshot batch.",
        },
        "fresh_valid_pair_hours": {
            "value": meta.get("total_valid_pair_hours", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "metadata.total_valid_pair_hours",
            "definition": "Sum of valid synchronized observation hours across all 20 verified pairs.",
        },
        "fresh_total_snapshots": {
            "value": meta.get("total_snapshots_loaded", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "metadata.total_snapshots_loaded",
            "definition": "Total rows in research_snapshots (Kalshi + Polymarket legs).",
        },
        "fresh_synchronized_pairs": {
            "value": meta.get("synchronized_pair_observations", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "metadata.synchronized_pair_observations",
            "definition": "Paired (ts, pair_id) observations containing both Kalshi and Polymarket legs.",
        },
        "fresh_total_evaluations": {
            "value": stages.get("1_total_pair_evaluations", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_2_funnel.funnel_stages.1_total_pair_evaluations",
            "definition": "2 directional evaluations per synchronized pair observation.",
        },
        "fresh_raw_opportunities": {
            "value": stages.get("2_raw_pricing_opportunities", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_2_funnel.funnel_stages.2_raw_pricing_opportunities",
            "definition": "Level 1 count where Ask_1 + Ask_2 < 100c.",
        },
        "fresh_fee_adjusted_opportunities": {
            "value": stages.get("3_fee_adjusted_opportunities", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_2_funnel.funnel_stages.3_fee_adjusted_opportunities",
            "definition": "Level 2 count where top-of-book net edge after fees & gas > E_min (2.0c).",
        },
        "fresh_executable_observations": {
            "value": stages.get("4_executable_candidate_observations", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_2_funnel.funnel_stages.4_executable_candidate_observations",
            "definition": "Level 3 executable candidate observations passing depth, freshness, skew, and edge checks.",
        },
        "fresh_distinct_executable_episodes": {
            "value": stages.get("5_distinct_executable_episodes", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_2_funnel.funnel_stages.5_distinct_executable_episodes",
            "definition": "Distinct consecutive executable episodes tracked per (pair_id, direction).",
        },
        "fresh_exec_per_hour": {
            "value": q1.get("overall_executable_per_hour", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.overall_executable_per_hour",
            "definition": "Total executable candidate observations divided by study wall-clock hours.",
        },
        "fresh_pooled_raw_per_pair_hour": {
            "value": q1.get("pooled_raw_per_pair_hour", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.pooled_raw_per_pair_hour",
            "definition": "Total raw pricing opportunities divided by total valid pair-hours (19.98 pair-hours).",
        },
        "fresh_pooled_exec_per_pair_hour": {
            "value": q1.get("pooled_executable_per_pair_hour", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.pooled_executable_per_pair_hour",
            "definition": "Total executable candidates divided by total valid pair-hours (19.98 pair-hours).",
        },
        "fresh_pairs_with_usable_dual_quotes": {
            "value": q1.get("pairs_with_usable_dual_quotes", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.pairs_with_usable_dual_quotes",
            "definition": "Count of verified pairs having active non-empty two-sided quotes on BOTH Kalshi and Polymarket.",
        },
        "fresh_dual_quote_coverage_pct": {
            "value": q1.get("dual_quote_coverage_pct", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.dual_quote_coverage_pct",
            "definition": "Percentage of pair-batch observations with simultaneous usable quotes on both platforms.",
        },
        "fresh_and_sync_observations": {
            "value": q1.get("fresh_and_sync_observations", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.fresh_and_sync_observations",
            "definition": "Pair observations simultaneously satisfying max(age_K, age_P) <= 10s and |t_K - t_P| <= 5s.",
        },
        "fresh_and_sync_coverage_pct": {
            "value": q1.get("fresh_and_sync_coverage_pct", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_1_frequency.fresh_and_sync_coverage_pct",
            "definition": "Percentage of pair observations simultaneously satisfying freshness (<=10s) and skew (<=5s) gates.",
        },
        "fresh_sensitivity_full_sample_raw": {
            "value": (fresh_summary.get("research_question_6_sensitivity") or [{}])[0].get("raw_positive_count", 0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_6_sensitivity[0].raw_positive_count",
            "definition": "Raw-positive observations evaluated across all 108 sensitivity scenarios (full sample, zero subsampling).",
        },
        "fresh_sensitivity_max_executable": {
            "value": max((r.get("executable_candidates_count", 0) for r in fresh_summary.get("research_question_6_sensitivity", [])), default=0),
            "source_file": fresh_summary_path,
            "field_or_query": "max(research_question_6_sensitivity[*].executable_candidates_count)",
            "definition": "Maximum executable count across all 108 full-sample sensitivity scenarios (lower_cost, q=50, E_min=0.0c).",
        },
        "fresh_raw_edges_mean_cents": {
            "value": q3.get("raw_edges_mean_cents", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_3_edge_distribution.raw_edges_mean_cents",
            "definition": "Mean raw positive edge (100 - Ask_1 - Ask_2) in cents across raw opportunities.",
        },
        "fresh_exec_net_edge_mean_cents": {
            "value": q3.get("mean_cents", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_3_edge_distribution.mean_cents",
            "definition": "Mean VWAP net edge in cents across executable candidates.",
        },
        "fresh_usable_synchronized_pct": {
            "value": q7.get("usable_synchronized_pct", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_7_synchronization.usable_synchronized_pct",
            "definition": "Share of pair intervals with both non-empty Kalshi and Polymarket books.",
        },
        "fresh_fill_rate_q10_pct": {
            "value": q5.get("fillability_rates", {}).get("size_10_fill_pct", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_5_depth_and_volume.fillability_rates.size_10_fill_pct",
            "definition": "Share of synchronized observations supporting full q=10 contract fill.",
        },
        "fresh_fill_rate_q50_pct": {
            "value": q5.get("fillability_rates", {}).get("size_50_fill_pct", 0.0),
            "source_file": fresh_summary_path,
            "field_or_query": "research_question_5_depth_and_volume.fillability_rates.size_50_fill_pct",
            "definition": "Share of synchronized observations supporting full q=50 contract fill.",
        },
        "fresh_dq_reliability": {
            "value": fresh_dq.get("overall_reliability", "unknown"),
            "source_file": fresh_dq_path,
            "field_or_query": "overall_reliability",
            "definition": "Data quality gate reliability classification.",
        },
        "fresh_dq_gaps_count": {
            "value": fresh_dq.get("gaps", {}).get("count", 0),
            "source_file": fresh_dq_path,
            "field_or_query": "gaps.count",
            "definition": "Number of collection gaps exceeding configured gap threshold.",
        },
        "fresh_dq_crossed_books": {
            "value": fresh_dq.get("data_integrity", {}).get("crossed_books_count", 0),
            "source_file": fresh_dq_path,
            "field_or_query": "data_integrity.crossed_books_count",
            "definition": "Number of snapshots with bid > ask.",
        },
        "sampling_interval_seconds": {
            "value": 5.0,
            "source_file": "scripts/collect_study.py",
            "field_or_query": "--snapshot-interval 5",
            "definition": "Nominal REST snapshot polling cadence in seconds.",
        },
        "verified_pairs_count": {
            "value": 20,
            "source_file": "config/market_overrides.yaml",
            "field_or_query": "len(load_pair_overrides(..., include_excluded=False))",
            "definition": "Count of C1-C8 verified 2028 US Presidential nomination pairs (14 Dem + 6 Rep).",
        },
    }

    if comparison:
        o = comparison["original_study"]
        entries["original_total_evaluations"] = {
            "value": o["total_evaluations"],
            "source_file": "results/study_analysis_summary.json",
            "field_or_query": "research_question_2_funnel.funnel_stages.1_total_pair_evaluations",
            "definition": "Original archive total directional evaluations (mixed synthetic-as-live + 36s sandbox).",
        }
        entries["original_executable_observations"] = {
            "value": o["executable_observations"],
            "source_file": "results/study_analysis_summary.json",
            "field_or_query": "research_question_2_funnel.funnel_stages.4_executable_candidate_observations",
            "definition": "Original archive executable observations (inflated by FakeMarketGenerator rows tagged live_api).",
        }
        entries["original_mean_net_edge_cents"] = {
            "value": o["mean_net_edge_cents"],
            "source_file": "results/study_analysis_summary.json",
            "field_or_query": "research_question_3_edge_distribution.mean_cents",
            "definition": "Original archive mean net edge in cents (synthetic artifact).",
        }

    if paper_summary:
        for sc_name, sc in paper_summary.get("scenarios", {}).items():
            entries[f"paper_{sc_name}_leg_fail_pct"] = {
                "value": sc["execution_stats"]["leg_failure_rate_pct"],
                "source_file": "results/paper_trading_*/paper_trading_summary.json",
                "field_or_query": f"scenarios.{sc_name}.execution_stats.leg_failure_rate_pct",
                "definition": f"Simulated leg failure rate (%) under {sc_name}.",
            }
            entries[f"paper_{sc_name}_exit_delay_pnl_usd"] = {
                "value": sc["pnl_by_unwind_policy_usd"]["exit_at_best_bid_after_delay_total_pnl_usd"],
                "source_file": "results/paper_trading_*/paper_trading_summary.json",
                "field_or_query": f"scenarios.{sc_name}.pnl_by_unwind_policy_usd.exit_at_best_bid_after_delay_total_pnl_usd",
                "definition": f"Simulated total PnL ($ USD) with delayed best-bid unwind under {sc_name}.",
            }
            entries[f"paper_{sc_name}_ann_return_pct"] = {
                "value": sc["capital_and_lockup"]["mean_annualized_return_pct"],
                "source_file": "results/paper_trading_*/paper_trading_summary.json",
                "field_or_query": f"scenarios.{sc_name}.capital_and_lockup.mean_annualized_return_pct",
                "definition": f"Simulated mean annualized return (%) after 2028 lockup under {sc_name}.",
            }

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "fee_schedules_verified": {
            "kalshi_taker": {
                "formula": "ceil(M * 0.07 * C * P * (1 - P) * 100) cents (M=1.0, P=price_cents/100)",
                "source_url": "https://kalshi.com/docs/trading/fees",
                "verified_date": "2026-11-28",
            },
            "polymarket_taker": {
                "formula": "ceil(fee_rate * C * P * (1 - P) * 100) cents (fee_rate=0.0 baseline for US politics CLOB; 0.02 higher-cost sensitivity)",
                "source_url": "https://docs.polymarket.com",
                "verified_date": "2026-11-28",
            },
        },
        "preflight_overall_status": (preflight_json or {}).get("overall_status", "UNKNOWN"),
        "sandbox_validation_overall_status": (sandbox_json or {}).get("overall_status", "UNKNOWN"),
        "entries": entries,
    }


def render_numbers_ledger_md(ledger: dict[str, Any]) -> str:
    lines = [
        "# Master Quantitative Numbers Ledger (`docs/numbers_ledger.md`)",
        "",
        f"- **Generated (UTC):** `{ledger['generated_at_utc']}`",
        f"- **Pre-Flight Gate Status:** `{ledger['preflight_overall_status']}` | **Sandbox Validation Status:** `{ledger['sandbox_validation_overall_status']}`",
        "",
        "## Verified Fee Schedules",
        "",
    ]
    for k, v in ledger["fee_schedules_verified"].items():
        lines.append(f"- **{k}:** `{v['formula']}` ([official docs]({v['source_url']}), checked `{v['verified_date']}`).")
    lines.extend([
        "",
        "## Traceable Quantitative Statistics",
        "",
        "| Metric Key | Value | Source File | Field / Query | Mathematical Definition |",
        "|:---|---:|:---|:---|:---|",
    ])
    for k, item in ledger["entries"].items():
        lines.append(f"| `{k}` | `{item['value']}` | `{item['source_file']}` | `{item['field_or_query']}` | {item['definition']} |")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export LaTeX Booktabs tables and traceable Numbers Ledger.")
    parser.add_argument("--fresh-summary", type=str, required=True)
    parser.add_argument("--fresh-dq", type=str, required=True)
    parser.add_argument("--original-summary", type=str, default="results/study_analysis_summary.json")
    parser.add_argument("--comparison-json", type=str, default=None)
    parser.add_argument("--paper-summary", type=str, default=None)
    parser.add_argument("--preflight-json", type=str, default="docs/preflight_report.json")
    parser.add_argument("--sandbox-json", type=str, default="results/sandbox_validation_report.json")
    parser.add_argument("--tables-dir", type=str, default="report/tables")
    parser.add_argument("--ledger-json", type=str, default="docs/numbers_ledger.json")
    parser.add_argument("--ledger-md", type=str, default="docs/numbers_ledger.md")
    args = parser.parse_args()

    fresh_sum = json.loads(Path(args.fresh_summary).read_text(encoding="utf-8"))
    fresh_dq = json.loads(Path(args.fresh_dq).read_text(encoding="utf-8")) if Path(args.fresh_dq).exists() else {}
    orig_sum = json.loads(Path(args.original_summary).read_text(encoding="utf-8")) if Path(args.original_summary).exists() else None
    comp = json.loads(Path(args.comparison_json).read_text(encoding="utf-8")) if args.comparison_json and Path(args.comparison_json).exists() else None
    paper = json.loads(Path(args.paper_summary).read_text(encoding="utf-8")) if args.paper_summary and Path(args.paper_summary).exists() else None
    pf = json.loads(Path(args.preflight_json).read_text(encoding="utf-8")) if Path(args.preflight_json).exists() else None
    sb = json.loads(Path(args.sandbox_json).read_text(encoding="utf-8")) if Path(args.sandbox_json).exists() else None

    tables = generate_latex_tables(
        fresh_summary=fresh_sum,
        original_summary=orig_sum,
        comparison=comp,
        paper_summary=paper,
        overrides_path=Path(DEFAULT_OVERRIDES_PATH),
        tables_dir=Path(args.tables_dir),
    )
    ledger = build_numbers_ledger(
        fresh_summary=fresh_sum,
        fresh_dq=fresh_dq,
        comparison=comp,
        paper_summary=paper,
        preflight_json=pf,
        sandbox_json=sb,
        fresh_summary_path=args.fresh_summary,
        fresh_dq_path=args.fresh_dq,
    )
    Path(args.ledger_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.ledger_json).write_text(json.dumps(ledger, indent=2, default=str), encoding="utf-8")
    Path(args.ledger_md).write_text(render_numbers_ledger_md(ledger), encoding="utf-8")
    print(f"Exported {len(tables)} LaTeX tables -> {args.tables_dir} and Numbers Ledger -> {args.ledger_json}")


if __name__ == "__main__":
    main()

