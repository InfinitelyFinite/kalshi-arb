# Limitations & Threats to Validity Register (`docs/limitations.md`)

Every limitation below is grounded directly in the `kalshi-arb` codebase and empirical datasets (`data/study_fresh_20261128.duckdb` and `data/snapshots.duckdb`):

1. **5-Second Discrete Sampling Resolution & Aliasing:**
   - `scripts/collect_study.py` polls REST endpoints at `--snapshot-interval 5` seconds (`720` batches/hour).
   - Transient arbitrage spikes lasting `< 5` seconds (especially sub-second dislocations captured by colocated HFT market makers) may appear and vanish between consecutive polls (temporal aliasing), and single-snapshot episodes have an unresolvable duration window `[0s, 5s)`. Sub-second WebSocket tick recording is required to measure millisecond half-lives.
2. **Kalshi REST Missing Book Mutation Timestamp:**
   - Kalshi's `GET /trade-api/v2/markets/orderbooks` JSON payload genuinely omits a per-book server update timestamp (`exchange_updated_at_utc = NULL`, `timestamp_source = 'rest_response_no_book_ts'`), whereas Polymarket CLOB's `POST /books` provides millisecond `timestamp` fields.
   - Under strict mode (`allow_observed_timestamp_fallback=False`), 100% of paired evaluations reject with `MISSING_TIMESTAMP`. Our primary empirical analysis therefore uses explicit `observed_at_utc` fallback for Kalshi (flagged on every evaluation) while transparently reporting strict-mode counts alongside fallback counts.
3. **Top-10 Order Book Depth Truncation:**
   - `core/snapshot_store.py` stores the top `depth_levels = 10` levels per side in `orderbook_levels` and flags `depth_truncated = True` whenever an exchange book exceeds 10 levels. While `100.0%` of observations easily fill `q ∈ {1, 10, 50}` within top-10 levels, institutional sizes (`q > 10,000`) cannot be evaluated past level 10.
4. **Excluded / Unusable Pair-Intervals:**
   - Even with `0` API errors and `100.0%` raw book availability in the fresh 1.0-hour collection, `9,486` directional evaluations (`32.9%`) failed `STALE_QUOTE` (`age > 10s`) and `4,462` (`15.5%`) failed `EXCESS_SKEW` (`|t_K - t_P| > 5s`) because Polymarket CLOB timestamps track last order-book mutation rather than heartbeat time.
5. **Temporal Autocorrelation of 5-Second Observations:**
   - Consecutive 5-second snapshots on slowly moving 2028 political markets are strongly autocorrelated. Consequently, observation-level counts (`10,862` raw observations) overstate independent trading opportunities; our Poisson confidence intervals and distinct-episode counters mitigate—but do not eliminate—serial dependence.
6. **Single-Category Concentration (2028 US Presidential Politics):**
   - All 20 verified pairs in `config/market_overrides.yaml` belong to one category (`politics`: 14 Democratic + 6 Republican 2028 nomination contracts), triggering `Pair registry: 1 categories < min_categories=3` warnings. Short-dated macro/sports/crypto markets could exhibit different spread dynamics, volatility, and lockup horizons.
7. **Single-Period Sample Window (1.0 Hour):**
   - The isolated live production collection spans 1.00 continuous wall-clock hour (`2026-11-28 15:28:32Z` to `16:28:28Z`, `19.98` valid pair-hours) during a relatively calm Saturday morning trading window. High-volatility news shocks (debates, candidate announcements, primary election nights) may briefly widen cross-platform spreads beyond our observed range.
8. **Kalshi Production vs. Sandbox Execution Environment Distinction:**
   - Read-only market data was collected from **Kalshi Production** (`api.elections.kalshi.com`), whereas authenticated order-lifecycle validation (`scripts/sandbox_validation.py`) was strictly restricted to **Kalshi Demo** (`demo-api.kalshi.co`), and Polymarket signing was construction-only (0 network calls). Real production fill latency, rate-limit throttling, and exchange matching-engine priority were not tested with live capital.
9. **Multi-Year Capital Lockup & Fee/Gas Assumptions:**
   - Annualized lockup returns assume hedged bundles are held until expected close (`2028-11-07T12:00:00Z`, ~710 days / `1.94` years) and benchmarked against a constant `4.50%` risk-free US Treasury yield. Early convergence exit (selling both legs before 2028) could shorten lockup but introduces additional two-sided bid-ask spread and taker-fee drag. Baseline Polymarket taker fees (`0.0%`) and Polygon gas (`0.0¢`) are conservative; non-zero Polygon gas or category-specific taker fees (`2%` in `higher_cost`) further erode returns.
10. **Paper-Trading Simulation Simplifications:**
    - `core/paper_trader.py` models deterministic IOC fills against visible top-10 depth with zero lookahead, but does **not** model endogenous market impact (other traders canceling quotes upon observing our Leg 1 fill), maker queue priority, hidden/iceberg liquidity, or sub-5-second order arrival dynamics.

