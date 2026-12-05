# Pre-Flight Data Quality & Pipeline Verification Report

- **Generated (UTC):** `2026-11-28T15:28:05.445628+00:00`
- **Overall Gate Result:** **`PASS`**
- **Selected Kalshi Environment:** `production` (recommended flag: `--prod`)
- **Scratch Database (Isolated):** `data/preflight_scratch.duckdb`
- **Burst Configuration:** `4` cycles × `5.0s` across `20` verified pairs

## Pass / Fail Verification Summary

| Check ID | Verification Gate | Status | Summary |
|:---|:---|:---:|:---|
| `PF-1` | Endpoint & Auth Health | **PASS** | Kalshi (production, https://api.elections.kalshi.com/trade-api/v2): 20/20 active books; Polymarket CLOB (https://clob.polymarket.com): 40/40 active token books across all 4 cycles (0 errors). |
| `PF-2` | Raw-vs.-Stored Integrity | **PASS** | Verified 40/40 legs (Kalshi derived asks, Polymarket cent conversion, depth ordering): 0 mismatches |
| `PF-3` | Timestamp & Freshness Integrity | **PASS** | All observed_at_utc populated; Polymarket exchange timestamps present; Kalshi REST no-book-ts honestly stored as NULL with provenance tag and verified under strict & explicit-fallback modes. |
| `PF-4` | Cadence & Completeness | **PASS** | 4/4 complete cycles, 160/160 research_snapshots, 80/80 synchronized pairs, 0 errors. |
| `PF-5` | Environment & Provenance Tagging | **PASS** | kalshi_env='production', data_source='live_api' verified across study_sessions and snapshots; offline sim defaults to 'synthetic' and blocks 'live_api'. |

## Kalshi Production Availability Probe

- **Attempted Production Probe:** `True`
- **Production Available:** `True`
- **Production Books Returned:** `20/20`
- **Error (if any):** `None`

## Timestamp Provenance & `MISSING_TIMESTAMP` Diagnosis

Kalshi's REST batched orderbook endpoint (`GET /trade-api/v2/markets/orderbooks`) returns `orderbook_fp` price/size ladders without a per-book server mutation timestamp (only the HTTP `Date` response header is present). Polymarket's CLOB endpoint (`POST /books`) includes millisecond-precision `timestamp` fields.

**Design Decision (Scientific Honesty):**
1. `orderbook_snapshots.exchange_updated_at_utc` is NEVER silently fabricated with local receive time; Kalshi REST rows store `NULL` with `timestamp_source = 'rest_response_no_book_ts'`, while Polymarket CLOB rows store the exact exchange timestamp with `timestamp_source = 'exchange_payload'`.
2. `core/executability.py` preserves strict default behavior (`allow_observed_timestamp_fallback=False`, emitting `MISSING_TIMESTAMP` when an exchange book timestamp is absent) so all existing tests and strict audits remain intact.
3. When evaluating REST-collected Kalshi snapshots in empirical analysis, `--allow-observed-ts-fallback` explicitly opts in to using `observed_at_utc` for legs lacking a payload timestamp while setting `timestamp_fallback_used=True` and recording `timestamp_source_1/2` on every `OpportunityEvaluation`.
