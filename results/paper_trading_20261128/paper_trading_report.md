# Forward & Replay Paper Trading Report (Simulated)

- **Generated (UTC):** `2026-11-28T16:30:24.921077+00:00`
- **Mode:** `replay` | **Data Source:** `live_api` | **Kalshi Environment:** `production`
- **Source Database:** `data/study_fresh_20261128.duckdb`
- **Isolated Paper-Trading DB:** `data/paper_trading_20261128.duckdb`
- **RNG Seed:** `42` | **Frames Evaluated:** `720`

> **Disclaimer:** All orders, fills, PnL, unwind losses, and annualized lockup returns below are **100% SIMULATED** against observed historical/live order books. No real orders were transmitted.

## Scenario Comparison Summary

| Scenario | Trigger | Policy | Leg2 Lat (s) | Signals | Allowed | Hedged | Leg Fail % | Unhedged ($) | Hedged PnL ($) | Exit-Delay PnL ($) | Hold Worst ($) | Capital Util % | Mean Ann. Return % (Sim) |
|:---|:---|:---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `baseline_executable_thinner_first` | `executable` ($E_{\min}=2.0¢$) | `thinner_book_first` | 5.0 | 0 | 0 | 0 | 0.0% | $0.00 | $0.00 | $0.00 | $0.00 | 0.0% | 0.00% |
| `raw_stress_thinner_first_lat5s` | `raw` ($E_{\min}=0.0¢$) | `thinner_book_first` | 5.0 | 10417 | 89 | 89 | 0.0% | $0.00 | $-1.12 | $-1.12 | $-1.12 | 89.1% | -0.06% |
| `raw_stress_kalshi_first_lat5s` | `raw` ($E_{\min}=0.0¢$) | `kalshi_first` | 5.0 | 10417 | 89 | 89 | 0.0% | $0.00 | $-1.12 | $-1.12 | $-1.12 | 89.1% | -0.06% |
| `raw_stress_polymarket_first_lat5s` | `raw` ($E_{\min}=0.0¢$) | `polymarket_first` | 5.0 | 10417 | 89 | 89 | 0.0% | $0.00 | $-1.12 | $-1.12 | $-1.12 | 89.1% | -0.06% |
| `raw_stress_concurrent_lat5s` | `raw` ($E_{\min}=0.0¢$) | `concurrent` | 5.0 | 10417 | 89 | 89 | 0.0% | $0.00 | $-1.12 | $-1.12 | $-1.12 | 89.1% | -0.06% |

## Risk Manager Gate Rejections & Kill-Switch Events

- **`baseline_executable_thinner_first`:** Kill switch active=`False` (consecutive leg failures=0), gate rejections=None.
- **`raw_stress_thinner_first_lat5s`:** Kill switch active=`False` (consecutive leg failures=0), gate rejections={'MAX_PER_LEG_TIMING_SKEW_EXCEEDED': 241, 'INSUFFICIENT_KALSHI_CASH': 8252, 'MAX_TOTAL_EXPOSURE_EXCEEDED': 1835}.
- **`raw_stress_kalshi_first_lat5s`:** Kill switch active=`False` (consecutive leg failures=0), gate rejections={'MAX_PER_LEG_TIMING_SKEW_EXCEEDED': 241, 'INSUFFICIENT_KALSHI_CASH': 8252, 'MAX_TOTAL_EXPOSURE_EXCEEDED': 1835}.
- **`raw_stress_polymarket_first_lat5s`:** Kill switch active=`False` (consecutive leg failures=0), gate rejections={'MAX_PER_LEG_TIMING_SKEW_EXCEEDED': 241, 'INSUFFICIENT_KALSHI_CASH': 8252, 'MAX_TOTAL_EXPOSURE_EXCEEDED': 1835}.
- **`raw_stress_concurrent_lat5s`:** Kill switch active=`False` (consecutive leg failures=0), gate rejections={'MAX_PER_LEG_TIMING_SKEW_EXCEEDED': 241, 'INSUFFICIENT_KALSHI_CASH': 8252, 'MAX_TOTAL_EXPOSURE_EXCEEDED': 1835}.

## Limitations (Methodological & Simulation Caveats)

1. **No Market Impact Beyond Observed Depth Consumption:** Simulated fills consume resting top-10 depth levels without modeling adverse market-maker cancelation or cross-venue repricing triggered by our own leg-1 order.
2. **No Queue Priority or Hidden Liquidity:** We assume deterministic IOC taker execution against visible resting levels; maker queue dynamics, reserve/iceberg orders, and pro-rata fills are not modeled.
3. **Discrete 5-Second Sampling Resolution:** Because snapshots are sampled at 5-second intervals, intra-interval fills at latencies < 5s map to the earliest observed snapshot at or after `t_submit + latency_s` (never using lookahead).
4. **Timestamp Provenance Caveat:** Kalshi REST orderbook snapshots lack a per-book mutation timestamp; when `--allow-observed-ts-fallback` is enabled, local receive time `observed_at_utc` is used with explicit caveat provenance.
5. **Multi-Year Capital Lockup & Settlement Mechanics:** Annualized returns assume funds remain locked until the expected November 2028 contract close (`kalshi_expected_close_utc`) with zero margin lending or early-exit liquidity profit, benchmarked against a 4.5% annualized risk-free Treasury yield.
6. **Unwind Exit Modeling:** The `exit_at_best_bid_after_delay` policy exits unhedged contracts strictly against the observed bid ladder at `t_leg2 + unwind_delay_s`; any quantity exceeding visible top-10 bid depth is conservatively valued at zero salvage.
