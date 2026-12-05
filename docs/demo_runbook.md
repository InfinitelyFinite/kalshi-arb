# Defense Live & Offline Demo Runbook (`kalshi-arb`)

> **Safety Notice:** The monitoring dashboard is strictly bound to `127.0.0.1` (`localhost`), exposes **zero credentials**, and contains **zero order-placement or execution routes**. It is 100% safe for live projection during the Fisk University CSCI-411 defense.

---

## 1. Quick-Start Launch Commands (Copy & Paste)

### Option A: Offline Demo / Replay Mode (**Recommended Primary Defense Mode — Zero Wi-Fi Risk**)
Replays the isolated 1-hour live production study (`data/study_fresh_20261128.duckdb`) at adjustable speed (`1x`, `5x`, `20x`, `max`) with Pause/Step/Reset controls:
```bash
cd /Users/sujalbhattarai/Desktop/kalshi-arb
python3 scripts/run_dashboard.py \
  --mode demo \
  --db data/study_fresh_20261128.duckdb \
  --port 8050
```
Then open in Chrome/Safari: **http://127.0.0.1:8050**

### Option B: Live Read-Only Production Mode (Requires Campus Wi-Fi & `.env`)
Runs its own lightweight read-only API clients in memory (never opens or locks any collector DuckDB file):
```bash
cd /Users/sujalbhattarai/Desktop/kalshi-arb
python3 scripts/run_dashboard.py \
  --mode live \
  --prod \
  --interval 5 \
  --port 8050
```
Then open in Chrome/Safari: **http://127.0.0.1:8050**

---

## 2. DuckDB Concurrency Safety Explanation (For Faculty Q&A)
- DuckDB enforces a single read-write file lock per database file and blocks concurrent cross-process readers when an active writer holds the file.
- **In Live Mode**, `dashboard/app.py` opens **zero DuckDB connections**; it polls Kalshi and Polymarket via its own read-only async clients and evaluates order books in memory through `core/executability.py`.
- **In Demo Mode**, `dashboard/app.py` opens the target `.duckdb` strictly via `core.snapshot_store.connect(..., read_only=True)` (which safely copies to a temporary read-only snapshot if locked), hydrates in-memory `MarketFrame` objects, and closes the connection immediately.

---

## 3. Guided Defense Walkthrough (3–4 Minutes)

1. **Top Provenance & Safety Badges:** Point out the persistent top-bar badges (`REPLAY DEMO` vs. `LIVE API`, `KALSHI: PRODUCTION`, and `READ-ONLY MONITOR — NO LIVE EXECUTION`). Emphasize scientific transparency.
2. **Panel 1 — Pair Inspector & Dual Order Books:**
   - Select a high-liquidity frontrunner (e.g., `dem-nom-2028-gavin-newsom` or `rep-nom-2028-jd-vance`).
   - Show side-by-side Kalshi implied YES/NO asks (`100 - opposite_bid`) vs. Polymarket CLOB YES/NO asks, cumulative depth, and both cross-platform sums hovering near `100¢`.
3. **Panel 2 — Opportunity Funnel & Priority Reject Reasons:**
   - Highlight the drop-off from Total Evaluations → Raw Pricing → Fee-Adjusted → Executable Candidates and the priority reject codes (`NO_RAW_EDGE`, `BELOW_MIN_EDGE_AFTER_COSTS`, `STALE_QUOTE`, `EXCESS_SKEW`).
4. **Live Q&A Interactive Re-Evaluation:**
   - Demonstrate live sensitivity by lowering `E_min` from `2.0¢` to `0.0¢`, switching `Fee Scenario` from `Baseline` to `Higher-Cost`, or increasing `Size q` from `1` → `10` → `50`, and clicking **Re-Evaluate** — proving every change runs through the exact same `evaluate_opportunity()` engine used in the paper.
5. **Panels 3–6 — Paper Trading, Freshness/Skew, Episodes & Health:**
   - Show simulated Kalshi/Polymarket capital constraints, kill-switch status, Polymarket quote age vs. `tau_fresh`, and zero-outage feed telemetry.

---

## 4. Offline Fallback Plan (If Campus Wi-Fi or APIs Fail)
1. Press `Ctrl+C` in the terminal running Live Mode (if started).
2. Immediately launch **Option A (Offline Demo Mode)** against `data/study_fresh_20261128.duckdb` — requires **zero internet access** and replays real recorded production order books smoothly.
3. If even `python3` or localhost browser fails, open the pre-rendered 16:9 presentation slides/charts directly from `figures/presentation/` (`*.png` and `*.svg`).

