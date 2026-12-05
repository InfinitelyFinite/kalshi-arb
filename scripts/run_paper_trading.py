#!/usr/bin/env python3
"""Run forward or deterministic replay paper trading with RiskManager and isolated DuckDB storage.

Examples:
    # Deterministic replay across multiple leg policies and thresholds:
    python3 scripts/run_paper_trading.py --mode replay --source-db data/study_fresh_20261128.duckdb \
        --paper-db data/paper_trading_20261128.duckdb --out results/paper_trading_20261128 \
        --allow-observed-ts-fallback --seed 42

    # Short forward paper trading against live read-only APIs:
    python3 scripts/run_paper_trading.py --mode forward --duration-seconds 30 --interval 5 \
        --paper-db data/paper_trading_forward.duckdb --out results/paper_trading_forward
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
from pathlib import Path
import sys
import time
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

from core.config_loader import load_config
from core.depth import kalshi_ladders, polymarket_ladders
from core.executability import ExecutabilityParams
from core.pair_registry import DEFAULT_OVERRIDES_PATH, RegistryThresholds, load_pair_overrides
from core.paper_trader import (
    MarketFrame,
    PaperTradingConfig,
    PaperTradingEngine,
    load_market_frames_from_duckdb,
    write_paper_trading_results,
)
from core.risk_manager import RiskLimits
from core.snapshot_store import connect
from kalshi_client.rest import KalshiClient
from polymarket_client.rest import PolymarketClient

logger = logging.getLogger("run_paper_trading")


def load_settlement_map(overrides_path: str = DEFAULT_OVERRIDES_PATH) -> dict[str, datetime]:
    """Read expected settlement timestamps for all verified pairs from market_overrides.yaml."""
    cfg = load_config()
    pairs = load_pair_overrides(overrides_path, include_excluded=False, thresholds=RegistryThresholds.from_config(cfg))
    out: dict[str, datetime] = {}
    for p in pairs:
        dt = None
        if p.verification:
            raw = p.verification.kalshi_expected_close_utc or p.verification.polymarket_expected_end_utc
            if isinstance(raw, datetime):
                dt = raw
            elif raw:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        out[p.pair_id] = dt or datetime(2028, 11, 7, 12, 0, tzinfo=timezone.utc)
    return out


async def collect_forward_frames(
    duration_seconds: float,
    interval_s: float,
    is_sandbox: bool,
    overrides_path: str = DEFAULT_OVERRIDES_PATH,
) -> list[MarketFrame]:
    """Collect live read-only frames in memory for forward paper trading (never touches study DB)."""
    cfg = load_config()
    pairs = load_pair_overrides(overrides_path, include_excluded=False, thresholds=RegistryThresholds.from_config(cfg))
    settlement_map = load_settlement_map(overrides_path)
    k_tickers = [p.kalshi_ticker for p in pairs]
    p_tokens = [t for p in pairs for t in (p.polymarket_yes_token_id, p.polymarket_no_token_id) if t]

    frames: list[MarketFrame] = []
    start = time.time()
    k_client = KalshiClient.from_config(cfg, is_sandbox=is_sandbox)
    p_client = PolymarketClient.from_config(cfg)

    async with k_client, p_client:
        while True:
            step_start = time.time()
            now_utc = datetime.now(timezone.utc)
            k_books, p_books = await asyncio.gather(
                k_client.get_orderbooks(k_tickers),
                p_client.get_orderbooks(p_tokens),
            )
            pair_dict: dict[str, dict[str, Any]] = {}
            for p in pairs:
                kb = k_books.get(p.kalshi_ticker)
                py = p_books.get(p.polymarket_yes_token_id)
                pn = p_books.get(p.polymarket_no_token_id) if p.polymarket_no_token_id else None
                if not kb or not py:
                    continue
                kl = kalshi_ladders(kb)
                pl = polymarket_ladders(py, pn)
                pair_dict[p.pair_id] = {
                    "settlement_utc": settlement_map.get(p.pair_id),
                    "kalshi": {
                        "snapshot_id": None,
                        "ticker": p.kalshi_ticker,
                        "ask_yes": kl.yes_ask[0][0] if kl.yes_ask else None,
                        "ask_no": kl.no_ask[0][0] if kl.no_ask else None,
                        "yes_ask_ladder": kl.yes_ask[:10],
                        "no_ask_ladder": kl.no_ask[:10],
                        "yes_bid_ladder": kl.yes_bid[:10],
                        "no_bid_ladder": kl.no_bid[:10],
                        "observed_at_utc": now_utc,
                        "exchange_updated_at_utc": kl.exchange_updated_at,
                        "tradable": True,
                        "data_source": "live_api",
                        "depth_truncated": len(kl.yes_ask) > 10 or len(kl.no_ask) > 10,
                    },
                    "polymarket": {
                        "snapshot_id": None,
                        "ticker": p.polymarket_condition_id,
                        "ask_yes": pl.yes_ask[0][0] if pl.yes_ask else None,
                        "ask_no": pl.no_ask[0][0] if pl.no_ask else None,
                        "yes_ask_ladder": pl.yes_ask[:10],
                        "no_ask_ladder": pl.no_ask[:10],
                        "yes_bid_ladder": pl.yes_bid[:10],
                        "no_bid_ladder": pl.no_bid[:10],
                        "observed_at_utc": now_utc,
                        "exchange_updated_at_utc": pl.exchange_updated_at,
                        "tradable": True,
                        "data_source": "live_api",
                        "depth_truncated": len(pl.yes_ask) > 10 or len(pl.no_ask) > 10,
                    },
                }
            frames.append(MarketFrame(ts_utc=now_utc, pairs=pair_dict))
            if (time.time() - start) >= duration_seconds:
                break
            sleep_s = max(0.0, interval_s - (time.time() - step_start))
            if sleep_s > 0:
                await asyncio.sleep(sleep_s)

    return frames


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: Optional[list[str]] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = fieldnames or (list(rows[0].keys()) if rows else ["empty"])
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in cols})


def render_paper_trading_markdown(suite_report: dict[str, Any]) -> str:
    """Render Markdown summary report including unwind policies, capital lockup, and limitations."""
    lines = [
        "# Forward & Replay Paper Trading Report (Simulated)",
        "",
        f"- **Generated (UTC):** `{suite_report['generated_at_utc']}`",
        f"- **Mode:** `{suite_report['mode']}` | **Data Source:** `{suite_report['data_source']}` | **Kalshi Environment:** `{suite_report['kalshi_env']}`",
        f"- **Source Database:** `{suite_report['source_db']}`",
        f"- **Isolated Paper-Trading DB:** `{suite_report['paper_db']}`",
        f"- **RNG Seed:** `{suite_report['seed']}` | **Frames Evaluated:** `{suite_report['total_frames']}`",
        "",
        "> **Disclaimer:** All orders, fills, PnL, unwind losses, and annualized lockup returns below are **100% SIMULATED** against observed historical/live order books. No real orders were transmitted.",
        "",
        "## Scenario Comparison Summary",
        "",
        "| Scenario | Trigger | Policy | Leg2 Lat (s) | Signals | Allowed | Hedged | Leg Fail % | Unhedged ($) | Hedged PnL ($) | Exit-Delay PnL ($) | Hold Worst ($) | Capital Util % | Mean Ann. Return % (Sim) |",
        "|:---|:---|:---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, sc in suite_report["scenarios"].items():
        ex = sc["execution_stats"]
        unh = sc["unhedged_exposure"]
        pnl = sc["pnl_by_unwind_policy_usd"]
        cap = sc["capital_and_lockup"]
        cfg = sc["config"]
        lines.append(
            f"| `{name}` | `{cfg['trigger_on_level']}` ($E_{{\\min}}={cfg['min_edge_cents']}¢$) | `{cfg['leg_policy']}` | "
            f"{cfg['leg2_latency_s']:.1f} | {ex['signals_triggered']} | {ex['risk_allowed_orders']} | "
            f"{ex['fully_hedged_orders']} | {ex['leg_failure_rate_pct']:.1f}% | "
            f"${unh['total_unhedged_notional_usd']:.2f} | ${pnl['hedged_legs_net_pnl_usd']:.2f} | "
            f"${pnl['exit_at_best_bid_after_delay_total_pnl_usd']:.2f} | "
            f"${pnl['hold_to_settlement_worst_case_total_pnl_usd']:.2f} | "
            f"{cap['capital_utilization_pct']:.1f}% | {cap['mean_annualized_return_pct']:.2f}% |"
        )

    lines.extend([
        "",
        "## Risk Manager Gate Rejections & Kill-Switch Events",
        "",
    ])
    for name, sc in suite_report["scenarios"].items():
        rm = sc["risk_manager"]
        rejects = rm.get("gate_reject_counts") or {}
        lines.append(
            f"- **`{name}`:** Kill switch active=`{rm['kill_switch_active']}` "
            f"(consecutive leg failures={rm['consecutive_leg_failures']}), "
            f"gate rejections={rejects if rejects else 'None'}."
        )

    lines.extend([
        "",
        "## Limitations (Methodological & Simulation Caveats)",
        "",
        "1. **No Market Impact Beyond Observed Depth Consumption:** Simulated fills consume resting top-10 depth levels without modeling adverse market-maker cancelation or cross-venue repricing triggered by our own leg-1 order.",
        "2. **No Queue Priority or Hidden Liquidity:** We assume deterministic IOC taker execution against visible resting levels; maker queue dynamics, reserve/iceberg orders, and pro-rata fills are not modeled.",
        "3. **Discrete 5-Second Sampling Resolution:** Because snapshots are sampled at 5-second intervals, intra-interval fills at latencies < 5s map to the earliest observed snapshot at or after `t_submit + latency_s` (never using lookahead).",
        "4. **Timestamp Provenance Caveat:** Kalshi REST orderbook snapshots lack a per-book mutation timestamp; when `--allow-observed-ts-fallback` is enabled, local receive time `observed_at_utc` is used with explicit caveat provenance.",
        "5. **Multi-Year Capital Lockup & Settlement Mechanics:** Annualized returns assume funds remain locked until the expected November 2028 contract close (`kalshi_expected_close_utc`) with zero margin lending or early-exit liquidity profit, benchmarked against a 4.5% annualized risk-free Treasury yield.",
        "6. **Unwind Exit Modeling:** The `exit_at_best_bid_after_delay` policy exits unhedged contracts strictly against the observed bid ladder at `t_leg2 + unwind_delay_s`; any quantity exceeding visible top-10 bid depth is conservatively valued at zero salvage.",
        "",
    ])
    return "\n".join(lines)


def run_paper_trading_suite(
    frames: list[MarketFrame],
    data_source: str,
    kalshi_env: str,
    mode: str,
    source_db: str,
    paper_db: Path,
    out_dir: Path,
    seed: int = 42,
    allow_ts_fallback: bool = True,
) -> dict[str, Any]:
    """Execute baseline and stress/policy comparison paper-trading runs and export all artifacts."""
    paper_db.parent.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    pconn = connect(str(paper_db))

    base_exec = ExecutabilityParams(
        sizes=[10],
        min_edge_cents=Decimal("2.0"),
        tau_fresh_s=Decimal("10.0"),
        tau_skew_s=Decimal("5.0"),
        kalshi_taker_rate=Decimal("0.07"),
        kalshi_multiplier=Decimal("1.0"),
        polymarket_taker_rate=Decimal("0.0"),
        polygon_gas_cents=Decimal("0.0"),
        allow_observed_timestamp_fallback=allow_ts_fallback,
    )
    relaxed_raw_exec = ExecutabilityParams(
        sizes=[10],
        min_edge_cents=Decimal("0.0"),
        tau_fresh_s=Decimal("30.0"),
        tau_skew_s=Decimal("30.0"),
        kalshi_taker_rate=Decimal("0.07"),
        kalshi_multiplier=Decimal("1.0"),
        polymarket_taker_rate=Decimal("0.0"),
        polygon_gas_cents=Decimal("1.0"),
        allow_observed_timestamp_fallback=allow_ts_fallback,
    )
    risk_limits = RiskLimits(
        max_unhedged_exposure_usd=Decimal("100.00"),
        max_position_per_pair=100,
        max_total_exposure_usd=Decimal("900.00"),
        max_per_leg_timing_skew_s=Decimal("30.0"),
        daily_loss_limit_usd=Decimal("100.00"),
        kill_switch_consecutive_failures=5,
    )

    scenario_configs = {
        "baseline_executable_thinner_first": PaperTradingConfig(
            leg_policy="thinner_book_first",
            size_q=10,
            leg1_latency_s=0.0,
            leg2_latency_s=5.0,
            unwind_delay_s=5.0,
            exec_params=base_exec,
            risk_limits=RiskLimits(max_per_leg_timing_skew_s=Decimal("5.0")),
            seed=seed,
            mode=mode,
            data_source=data_source,
            kalshi_env=kalshi_env,
            trigger_on_level="executable",
            param_set_id="baseline_executable_thinner_first",
        ),
        "raw_stress_thinner_first_lat5s": PaperTradingConfig(
            leg_policy="thinner_book_first",
            size_q=10,
            leg1_latency_s=0.0,
            leg2_latency_s=5.0,
            unwind_delay_s=5.0,
            max_price_slippage_cents=Decimal("0.2"),
            exec_params=relaxed_raw_exec,
            risk_limits=risk_limits,
            seed=seed,
            mode=mode,
            data_source=data_source,
            kalshi_env=kalshi_env,
            trigger_on_level="raw",
            pair_cooldown_s=30.0,
            param_set_id="raw_stress_thinner_first_lat5s",
        ),
        "raw_stress_kalshi_first_lat5s": PaperTradingConfig(
            leg_policy="kalshi_first",
            size_q=10,
            leg1_latency_s=0.0,
            leg2_latency_s=5.0,
            unwind_delay_s=5.0,
            max_price_slippage_cents=Decimal("0.2"),
            exec_params=relaxed_raw_exec,
            risk_limits=risk_limits,
            seed=seed,
            mode=mode,
            data_source=data_source,
            kalshi_env=kalshi_env,
            trigger_on_level="raw",
            pair_cooldown_s=30.0,
            param_set_id="raw_stress_kalshi_first_lat5s",
        ),
        "raw_stress_polymarket_first_lat5s": PaperTradingConfig(
            leg_policy="polymarket_first",
            size_q=10,
            leg1_latency_s=0.0,
            leg2_latency_s=5.0,
            unwind_delay_s=5.0,
            max_price_slippage_cents=Decimal("0.2"),
            exec_params=relaxed_raw_exec,
            risk_limits=risk_limits,
            seed=seed,
            mode=mode,
            data_source=data_source,
            kalshi_env=kalshi_env,
            trigger_on_level="raw",
            pair_cooldown_s=30.0,
            param_set_id="raw_stress_polymarket_first_lat5s",
        ),
        "raw_stress_concurrent_lat5s": PaperTradingConfig(
            leg_policy="concurrent",
            size_q=10,
            leg1_latency_s=5.0,
            leg2_latency_s=5.0,
            unwind_delay_s=5.0,
            max_price_slippage_cents=Decimal("0.2"),
            exec_params=relaxed_raw_exec,
            risk_limits=risk_limits,
            seed=seed,
            mode=mode,
            data_source=data_source,
            kalshi_env=kalshi_env,
            trigger_on_level="raw",
            pair_cooldown_s=30.0,
            param_set_id="raw_stress_concurrent_lat5s",
        ),
    }

    summaries: dict[str, Any] = {}
    all_orders: list[dict[str, Any]] = []
    all_fills: list[dict[str, Any]] = []
    all_positions: list[dict[str, Any]] = []
    all_events: list[dict[str, Any]] = []
    all_exposure: list[dict[str, Any]] = []

    for name, sc_cfg in scenario_configs.items():
        engine = PaperTradingEngine(sc_cfg)
        summary = engine.run_replay(frames)
        write_paper_trading_results(pconn, engine)
        summaries[name] = summary
        all_orders.extend(engine.orders)
        all_fills.extend(engine.fills)
        all_positions.extend(engine.positions)
        for ev in engine.risk_manager.state.events:
            all_events.append(
                {
                    "param_set_id": engine.param_set_id,
                    "ts_utc": ev.ts_utc.isoformat(),
                    "event_type": ev.event_type,
                    "pair_id": ev.pair_id,
                    "reason": ev.reason,
                    "details": json.dumps(ev.details, default=str),
                }
            )
        all_exposure.extend(engine.exposure_timeseries)

    pconn.close()

    suite_report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "simulated": True,
        "mode": mode,
        "data_source": data_source,
        "kalshi_env": kalshi_env,
        "source_db": source_db,
        "paper_db": str(paper_db),
        "seed": seed,
        "total_frames": len(frames),
        "scenarios": summaries,
    }

    (out_dir / "paper_trading_summary.json").write_text(json.dumps(suite_report, indent=2, default=str), encoding="utf-8")
    (out_dir / "paper_trading_report.md").write_text(render_paper_trading_markdown(suite_report), encoding="utf-8")
    _write_csv(out_dir / "paper_orders.csv", all_orders)
    _write_csv(out_dir / "paper_fills.csv", all_fills)
    _write_csv(out_dir / "paper_positions.csv", all_positions)
    _write_csv(out_dir / "paper_events.csv", all_events)
    _write_csv(out_dir / "paper_exposure_timeseries.csv", all_exposure)

    return suite_report


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="Forward or deterministic replay paper trading simulator.")
    parser.add_argument("--mode", choices=["replay", "forward"], default="replay")
    parser.add_argument("--source-db", type=str, default="data/snapshots.duckdb", help="Source DuckDB for replay mode")
    parser.add_argument("--paper-db", type=str, default="data/paper_trading.duckdb", help="Isolated output DuckDB")
    parser.add_argument("--out", type=str, default="results/paper_trading", help="Output report directory")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument("--duration-seconds", type=float, default=30.0, help="Duration for forward mode")
    parser.add_argument("--interval", type=float, default=5.0, help="Polling interval for forward mode")
    parser.add_argument("--sandbox", action="store_true", default=False, help="Use Kalshi sandbox in forward mode")
    parser.add_argument("--allow-observed-ts-fallback", action="store_true", default=True)
    args = parser.parse_args()

    settlement_map = load_settlement_map()
    if args.mode == "replay":
        sconn = connect(args.source_db, read_only=True)
        frames, data_source, kalshi_env = load_market_frames_from_duckdb(sconn, settlement_map=settlement_map)
        sconn.close()
    else:
        frames = asyncio.run(collect_forward_frames(args.duration_seconds, args.interval, is_sandbox=args.sandbox))
        data_source = "live_api"
        kalshi_env = "sandbox" if args.sandbox else "production"

    report = run_paper_trading_suite(
        frames=frames,
        data_source=data_source,
        kalshi_env=kalshi_env,
        mode=args.mode,
        source_db=args.source_db if args.mode == "replay" else "live_api_stream",
        paper_db=Path(args.paper_db),
        out_dir=Path(args.out),
        seed=args.seed,
        allow_ts_fallback=args.allow_observed_ts_fallback,
    )
    print(render_paper_trading_markdown(report))


if __name__ == "__main__":
    main()

