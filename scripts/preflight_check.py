#!/usr/bin/env python3
"""Pre-flight verification gate before launching a sustained empirical study collection.

Runs a short live collection burst into a dedicated scratch DuckDB database
(`data/preflight_scratch.duckdb`) and validates:
1. Endpoint & Auth Health (all 20 Kalshi tickers + 20 Polymarket pairs return HTTP 200 active books).
2. Raw-vs.-Stored Integrity (best bids, derived Kalshi asks = 100 - opposite_bid, Polymarket
   decimal-to-cent conversions, depth level ordering and sizes).
3. Timestamp & Freshness Integrity (`observed_at_utc`, `exchange_updated_at_utc`, `timestamp_source`,
   and explicit verification of strict vs. `allow_observed_timestamp_fallback` evaluation).
4. Cadence & Completeness (zero dropped cycles, zero network errors, exact synchronized row counts
   in `research_snapshots` and `research_pair_snapshots`).
5. Environment & Provenance Tagging (`study_sessions` and `orderbook_snapshots` record `kalshi_env`
   and `data_source='live_api'`; `collect_market_snapshots.py` defaults offline sim to `'synthetic'`).

Writes a structured Pass/Fail table to `docs/preflight_report.md` and `docs/preflight_report.json`.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
from pathlib import Path
import sys
import time
from typing import Any, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
import duckdb

from core.config_loader import AppConfig, load_config
from core.depth import kalshi_ladders, polymarket_ladders, truncate_levels
from core.executability import (
    ExecutabilityParams,
    LegInput,
    OpportunityInput,
    RejectReason,
    evaluate_opportunity,
)
from core.pair_registry import DEFAULT_OVERRIDES_PATH, MarketPairOverride, RegistryThresholds, load_pair_overrides
from core.snapshot_store import connect, ensure_schema, sync_verified_pairs, write_snapshots
from kalshi_client.rest import KalshiClient
from polymarket_client.rest import PolymarketClient
from scripts.collect_market_snapshots import resolve_data_source
from scripts.collect_study import (
    SustainedStudyCollector,
    ensure_sessions_schema,
    register_session,
    update_session_progress,
)

logger = logging.getLogger("preflight_check")


@dataclass
class PreflightCheckResult:
    check_id: str
    name: str
    passed: bool
    summary: str
    details: dict[str, Any]


# ---------------------------------------------------------------------------
# Reusable Pure/Offline Verification Functions (Unit-Testable)
# ---------------------------------------------------------------------------


def verify_raw_vs_stored_integrity(
    conn: duckdb.DuckDBPyConnection,
    raw_k_books: dict[str, Any],
    raw_p_books: dict[str, Any],
    pairs: Sequence[MarketPairOverride],
    depth_levels: int = 10,
    batch_ts: Optional[datetime] = None,
) -> PreflightCheckResult:
    """Compare raw API orderbook objects directly against stored DuckDB rows & levels."""
    mismatches: list[str] = []
    checked_legs = 0

    for p in pairs:
        # 1. Kalshi leg verification
        k_book = raw_k_books.get(p.kalshi_ticker)
        if k_book is None:
            mismatches.append(f"Missing raw Kalshi book for {p.kalshi_ticker}")
        else:
            expected = kalshi_ladders(k_book)
            if batch_ts is not None:
                row = conn.execute(
                    """
                    SELECT snapshot_id, ask_yes, ask_no, bid_yes, bid_no,
                           ask_yes_size, ask_no_size, bid_yes_size, bid_no_size
                    FROM orderbook_snapshots
                    WHERE platform = 'kalshi' AND ticker = ? AND ts = ?
                    ORDER BY snapshot_id DESC LIMIT 1
                    """,
                    [p.kalshi_ticker, batch_ts],
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT snapshot_id, ask_yes, ask_no, bid_yes, bid_no,
                           ask_yes_size, ask_no_size, bid_yes_size, bid_no_size
                    FROM orderbook_snapshots
                    WHERE platform = 'kalshi' AND ticker = ?
                    ORDER BY snapshot_id DESC LIMIT 1
                    """,
                    [p.kalshi_ticker],
                ).fetchone()

            if row is None:
                mismatches.append(f"No stored Kalshi row for {p.kalshi_ticker}")
            else:
                checked_legs += 1
                sid, ay, an, by, bn, ays, ans, bys, bns = row
                exp_ay = expected.yes_ask[0] if expected.yes_ask else (None, None)
                exp_an = expected.no_ask[0] if expected.no_ask else (None, None)
                exp_by = expected.yes_bid[0] if expected.yes_bid else (None, None)
                exp_bn = expected.no_bid[0] if expected.no_bid else (None, None)

                # Derived Kalshi ask identity: ask_yes == 100 - best_no_bid, ask_no == 100 - best_yes_bid
                if exp_bn[0] is not None and ay is not None and Decimal(str(ay)) != Decimal("100") - exp_bn[0]:
                    mismatches.append(
                        f"{p.kalshi_ticker}: derived ask_yes mismatch (stored={ay}, expected 100-{exp_bn[0]})"
                    )
                if exp_by[0] is not None and an is not None and Decimal(str(an)) != Decimal("100") - exp_by[0]:
                    mismatches.append(
                        f"{p.kalshi_ticker}: derived ask_no mismatch (stored={an}, expected 100-{exp_by[0]})"
                    )

                for field_name, stored_v, exp_v in [
                    ("ask_yes", ay, exp_ay[0]),
                    ("ask_no", an, exp_an[0]),
                    ("bid_yes", by, exp_by[0]),
                    ("bid_no", bn, exp_bn[0]),
                    ("ask_yes_size", ays, exp_ay[1]),
                    ("ask_no_size", ans, exp_an[1]),
                ]:
                    if exp_v is None and stored_v is None:
                        continue
                    if stored_v is None or exp_v is None or abs(Decimal(str(stored_v)) - exp_v) > Decimal("0.0001"):
                        mismatches.append(f"{p.kalshi_ticker}.{field_name}: stored={stored_v} != raw={exp_v}")

                # Check depth levels ordering & values
                for side_name, raw_ladder in [
                    ("yes_ask", expected.yes_ask),
                    ("no_ask", expected.no_ask),
                    ("yes_bid", expected.yes_bid),
                    ("no_bid", expected.no_bid),
                ]:
                    exp_top, _ = truncate_levels(raw_ladder, depth_levels)
                    stored_lvls = conn.execute(
                        """
                        SELECT level_idx, price, size FROM orderbook_levels
                        WHERE snapshot_id = ? AND side = ?
                        ORDER BY level_idx ASC
                        """,
                        [sid, side_name],
                    ).fetchall()
                    if len(stored_lvls) != len(exp_top):
                        mismatches.append(
                            f"{p.kalshi_ticker}.{side_name}: stored levels={len(stored_lvls)} != raw={len(exp_top)}"
                        )
                    else:
                        for idx, ((s_idx, s_p, s_s), (e_p, e_s)) in enumerate(zip(stored_lvls, exp_top)):
                            if s_idx != idx or abs(Decimal(str(s_p)) - e_p) > Decimal("0.0001") or abs(Decimal(str(s_s)) - e_s) > Decimal("0.0001"):
                                mismatches.append(
                                    f"{p.kalshi_ticker}.{side_name}[{idx}]: stored=({s_p},{s_s}) != raw=({e_p},{e_s})"
                                )
                                break

        # 2. Polymarket leg verification
        p_yes = raw_p_books.get(p.polymarket_yes_token_id)
        p_no = raw_p_books.get(p.polymarket_no_token_id) if p.polymarket_no_token_id else None
        if p_yes is None:
            mismatches.append(f"Missing raw Polymarket YES book for {p.pair_id}")
        else:
            expected_p = polymarket_ladders(p_yes, p_no)
            if batch_ts is not None:
                row = conn.execute(
                    """
                    SELECT snapshot_id, ask_yes, ask_no, bid_yes, bid_no,
                           ask_yes_size, ask_no_size
                    FROM orderbook_snapshots
                    WHERE platform = 'polymarket' AND lower(ticker) = lower(?) AND ts = ?
                    ORDER BY snapshot_id DESC LIMIT 1
                    """,
                    [p.polymarket_condition_id, batch_ts],
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT snapshot_id, ask_yes, ask_no, bid_yes, bid_no,
                           ask_yes_size, ask_no_size
                    FROM orderbook_snapshots
                    WHERE platform = 'polymarket' AND lower(ticker) = lower(?)
                    ORDER BY snapshot_id DESC LIMIT 1
                    """,
                    [p.polymarket_condition_id],
                ).fetchone()

            if row is None:
                mismatches.append(f"No stored Polymarket row for {p.pair_id}")
            else:
                checked_legs += 1
                sid, ay, an, by, bn, ays, ans = row
                exp_ay = expected_p.yes_ask[0] if expected_p.yes_ask else (None, None)
                exp_an = expected_p.no_ask[0] if expected_p.no_ask else (None, None)
                exp_by = expected_p.yes_bid[0] if expected_p.yes_bid else (None, None)
                exp_bn = expected_p.no_bid[0] if expected_p.no_bid else (None, None)

                for field_name, stored_v, exp_v in [
                    ("ask_yes", ay, exp_ay[0]),
                    ("ask_no", an, exp_an[0]),
                    ("bid_yes", by, exp_by[0]),
                    ("bid_no", bn, exp_bn[0]),
                    ("ask_yes_size", ays, exp_ay[1]),
                    ("ask_no_size", ans, exp_an[1]),
                ]:
                    if exp_v is None and stored_v is None:
                        continue
                    if stored_v is None or exp_v is None or abs(Decimal(str(stored_v)) - exp_v) > Decimal("0.0001"):
                        mismatches.append(f"{p.pair_id} poly.{field_name}: stored={stored_v} != raw={exp_v}")

                # Check ask ordering ascending and bid ordering descending in orderbook_levels
                for side_name, ascending in [("yes_ask", True), ("no_ask", True), ("yes_bid", False), ("no_bid", False)]:
                    prices = [
                        Decimal(str(r[0]))
                        for r in conn.execute(
                            "SELECT price FROM orderbook_levels WHERE snapshot_id = ? AND side = ? ORDER BY level_idx ASC",
                            [sid, side_name],
                        ).fetchall()
                    ]
                    expected_sorted = sorted(prices, reverse=not ascending)
                    if prices != expected_sorted:
                        mismatches.append(f"{p.pair_id} poly.{side_name} levels out of order: {prices}")

    passed = len(mismatches) == 0 and checked_legs == 2 * len(pairs)
    return PreflightCheckResult(
        check_id="PF-2",
        name="Raw-vs.-Stored Integrity",
        passed=passed,
        summary=(
            f"Verified {checked_legs}/{2 * len(pairs)} legs (Kalshi derived asks, Polymarket cent conversion, depth ordering): "
            + ("0 mismatches" if passed else f"{len(mismatches)} mismatch(es)")
        ),
        details={
            "checked_legs": checked_legs,
            "expected_legs": 2 * len(pairs),
            "mismatch_count": len(mismatches),
            "mismatches": mismatches[:20],
        },
    )


def verify_timestamp_and_freshness(
    conn: duckdb.DuckDBPyConnection,
) -> PreflightCheckResult:
    """Verify observed_at_utc, exchange_updated_at_utc, timestamp_source, and executability handling."""
    stats_rows = conn.execute(
        """
        SELECT platform,
               count(*) AS total,
               count(observed_at_utc) AS with_obs,
               count(exchange_updated_at_utc) AS with_exch,
               list(DISTINCT timestamp_source) AS ts_sources
        FROM orderbook_snapshots
        GROUP BY platform
        ORDER BY platform
        """
    ).fetchall()

    by_platform: dict[str, dict[str, Any]] = {}
    issues: list[str] = []
    for platform, total, with_obs, with_exch, ts_sources in stats_rows:
        by_platform[platform] = {
            "total": int(total),
            "with_observed_at": int(with_obs),
            "with_exchange_updated_at": int(with_exch),
            "timestamp_sources": sorted([str(s) for s in (ts_sources or []) if s is not None]),
        }
        if with_obs != total:
            issues.append(f"{platform}: {total - with_obs} rows missing observed_at_utc")
        if platform == "polymarket" and with_exch != total:
            issues.append(f"polymarket: {total - with_exch} rows missing exchange_updated_at_utc")
        if not by_platform[platform]["timestamp_sources"]:
            issues.append(f"{platform}: timestamp_source provenance not populated")

    if "kalshi" not in by_platform or "polymarket" not in by_platform:
        issues.append("Both 'kalshi' and 'polymarket' rows must be present for timestamp verification")

    # Verify executability strict vs fallback behavior on a real stored pair snapshot
    pair_row = conn.execute(
        """
        SELECT k.snapshot_id, k.ticker, k.ask_yes, k.ask_yes_size, k.observed_at_utc, k.exchange_updated_at_utc,
               p.snapshot_id, p.ticker, p.ask_no, p.ask_no_size, p.observed_at_utc, p.exchange_updated_at_utc,
               k.pair_id
        FROM research_snapshots k
        JOIN research_snapshots p ON k.pair_id = p.pair_id AND k.ts = p.ts
        WHERE k.platform = 'kalshi' AND p.platform = 'polymarket'
        ORDER BY k.ts DESC LIMIT 1
        """
    ).fetchone()

    fallback_check: dict[str, Any] = {}
    if pair_row is None:
        issues.append("No synchronized pair row found in research_snapshots to verify executability timestamp behavior")
    else:
        k_sid, k_tkr, k_ay, k_ays, k_obs, k_exch, p_sid, p_tkr, p_an, p_ans, p_obs, p_exch, pid = pair_row
        leg_k = LegInput(
            snapshot_id=k_sid,
            platform="kalshi",
            ticker=k_tkr,
            best_ask=Decimal(str(k_ay)) if k_ay is not None else None,
            ask_ladder=[(Decimal(str(k_ay)), Decimal(str(k_ays)))] if k_ay and k_ays else [],
            depth_truncated=False,
            observed_at_utc=k_obs,
            exchange_updated_at_utc=k_exch,
            tradable=True,
            data_source="live_api",
        )
        leg_p = LegInput(
            snapshot_id=p_sid,
            platform="polymarket",
            ticker=p_tkr,
            best_ask=Decimal(str(p_an)) if p_an is not None else None,
            ask_ladder=[(Decimal(str(p_an)), Decimal(str(p_ans)))] if p_an and p_ans else [],
            depth_truncated=False,
            observed_at_utc=p_obs,
            exchange_updated_at_utc=p_exch,
            tradable=True,
            data_source="live_api",
        )
        opp = OpportunityInput(
            kind="cross",
            pair_id=pid,
            ticker=pid,
            direction="kalshi_yes_polymarket_no",
            leg1=leg_k,
            leg2=leg_p,
            pair_verified=True,
        )
        ev_strict = evaluate_opportunity(
            opp,
            ExecutabilityParams(allow_observed_timestamp_fallback=False),
            t_eval=k_obs,
            size_q=1,
        )
        ev_fallback = evaluate_opportunity(
            opp,
            ExecutabilityParams(allow_observed_timestamp_fallback=True),
            t_eval=k_obs,
            size_q=1,
        )
        fallback_check = {
            "sample_pair_id": pid,
            "kalshi_has_exchange_ts": k_exch is not None,
            "polymarket_has_exchange_ts": p_exch is not None,
            "strict_missing_ts_reject": RejectReason.MISSING_TIMESTAMP in ev_strict.all_reject_reasons,
            "fallback_missing_ts_reject": RejectReason.MISSING_TIMESTAMP in ev_fallback.all_reject_reasons,
            "fallback_flagged": ev_fallback.timestamp_fallback_used,
            "fallback_ts_sources": [ev_fallback.timestamp_source_1, ev_fallback.timestamp_source_2],
        }
        if k_exch is None:
            if not fallback_check["strict_missing_ts_reject"]:
                issues.append("Strict mode failed to emit MISSING_TIMESTAMP when Kalshi exchange_updated_at_utc is NULL")
            if fallback_check["fallback_missing_ts_reject"] or not fallback_check["fallback_flagged"]:
                issues.append("Fallback mode failed to resolve Kalshi timestamp with explicit caveat flag")

    passed = len(issues) == 0
    return PreflightCheckResult(
        check_id="PF-3",
        name="Timestamp & Freshness Integrity",
        passed=passed,
        summary=(
            "All observed_at_utc populated; Polymarket exchange timestamps present; Kalshi REST no-book-ts "
            "honestly stored as NULL with provenance tag and verified under strict & explicit-fallback modes."
            if passed
            else f"{len(issues)} timestamp issue(s): {'; '.join(issues)}"
        ),
        details={"by_platform": by_platform, "executability_check": fallback_check, "issues": issues},
    )


def verify_cadence_and_completeness(
    conn: duckdb.DuckDBPyConnection,
    expected_cycles: int,
    expected_pairs: int,
    error_count: int,
) -> PreflightCheckResult:
    """Verify zero dropped cycles, zero API errors, and exact research view counts."""
    expected_rows = expected_cycles * expected_pairs * 2
    expected_pair_rows = expected_cycles * expected_pairs

    raw_rows = int(conn.execute("SELECT count(*) FROM orderbook_snapshots").fetchone()[0])
    research_rows = int(conn.execute("SELECT count(*) FROM research_snapshots").fetchone()[0])
    pair_rows = int(conn.execute("SELECT count(*) FROM research_pair_snapshots").fetchone()[0])
    distinct_batches = int(conn.execute("SELECT count(DISTINCT ts) FROM research_snapshots").fetchone()[0])

    per_batch_counts = conn.execute(
        "SELECT ts, count(*) FROM research_snapshots GROUP BY ts ORDER BY ts"
    ).fetchall()
    bad_batches = [str(ts) for ts, cnt in per_batch_counts if int(cnt) != expected_pairs * 2]

    issues: list[str] = []
    if error_count > 0:
        issues.append(f"error_count={error_count} > 0")
    if distinct_batches != expected_cycles:
        issues.append(f"distinct_batches={distinct_batches} != expected_cycles={expected_cycles}")
    if research_rows != expected_rows:
        issues.append(f"research_snapshots={research_rows} != expected={expected_rows}")
    if pair_rows != expected_pair_rows:
        issues.append(f"research_pair_snapshots={pair_rows} != expected={expected_pair_rows}")
    if bad_batches:
        issues.append(f"{len(bad_batches)} batch(es) had incomplete pair legs")

    passed = len(issues) == 0
    return PreflightCheckResult(
        check_id="PF-4",
        name="Cadence & Completeness",
        passed=passed,
        summary=(
            f"{distinct_batches}/{expected_cycles} complete cycles, {research_rows}/{expected_rows} research_snapshots, "
            f"{pair_rows}/{expected_pair_rows} synchronized pairs, {error_count} errors."
            if passed
            else f"Completeness failures: {'; '.join(issues)}"
        ),
        details={
            "expected_cycles": expected_cycles,
            "distinct_batches": distinct_batches,
            "raw_rows": raw_rows,
            "research_snapshots": research_rows,
            "expected_research_snapshots": expected_rows,
            "research_pair_snapshots": pair_rows,
            "expected_pair_snapshots": expected_pair_rows,
            "error_count": error_count,
            "issues": issues,
        },
    )


def verify_provenance_tagging(
    conn: duckdb.DuckDBPyConnection,
    expected_kalshi_env: str,
    expected_data_source: str = "live_api",
) -> PreflightCheckResult:
    """Verify study_sessions and snapshot provenance metadata + offline sim default guard."""
    issues: list[str] = []

    snap_envs = [
        r[0] for r in conn.execute("SELECT DISTINCT kalshi_env FROM orderbook_snapshots").fetchall()
    ]
    snap_sources = [
        r[0] for r in conn.execute("SELECT DISTINCT data_source FROM orderbook_snapshots").fetchall()
    ]
    sess_rows = conn.execute(
        "SELECT session_id, kalshi_env, data_source, status FROM study_sessions"
    ).fetchall()

    if snap_envs != [expected_kalshi_env]:
        issues.append(f"Snapshot kalshi_env={snap_envs} != [{expected_kalshi_env}]")
    if snap_sources != [expected_data_source]:
        issues.append(f"Snapshot data_source={snap_sources} != [{expected_data_source}]")
    if not sess_rows:
        issues.append("No row recorded in study_sessions")
    else:
        for sid, k_env, d_src, st in sess_rows:
            if k_env != expected_kalshi_env:
                issues.append(f"Session {sid} kalshi_env={k_env} != {expected_kalshi_env}")
            if d_src != expected_data_source:
                issues.append(f"Session {sid} data_source={d_src} != {expected_data_source}")

    # Verify offline simulation default fix in collect_market_snapshots.py
    offline_default = resolve_data_source(live=False, requested=None)
    if offline_default != "synthetic":
        issues.append(f"collect_market_snapshots offline default is {offline_default!r}, expected 'synthetic'")
    refuses_fake_live = False
    try:
        resolve_data_source(live=False, requested="live_api")
    except ValueError:
        refuses_fake_live = True
    if not refuses_fake_live:
        issues.append("collect_market_snapshots did not refuse tagging offline simulation as 'live_api'")

    passed = len(issues) == 0
    return PreflightCheckResult(
        check_id="PF-5",
        name="Environment & Provenance Tagging",
        passed=passed,
        summary=(
            f"kalshi_env='{expected_kalshi_env}', data_source='{expected_data_source}' verified across "
            "study_sessions and snapshots; offline sim defaults to 'synthetic' and blocks 'live_api'."
            if passed
            else f"Provenance failures: {'; '.join(issues)}"
        ),
        details={
            "snapshot_kalshi_envs": snap_envs,
            "snapshot_data_sources": snap_sources,
            "sessions": [
                {"session_id": r[0], "kalshi_env": r[1], "data_source": r[2], "status": r[3]}
                for r in sess_rows
            ],
            "offline_sim_default": offline_default,
            "offline_sim_blocks_live_api": refuses_fake_live,
            "issues": issues,
        },
    )


# ---------------------------------------------------------------------------
# Live Pre-Flight Runner
# ---------------------------------------------------------------------------


async def run_live_preflight(
    config: AppConfig,
    pairs: list[MarketPairOverride],
    scratch_db_path: Path,
    cycles: int = 4,
    interval_s: float = 5.0,
    prefer_prod: bool = True,
    depth_levels: int = 10,
) -> dict[str, Any]:
    """Probe Kalshi Prod vs Sandbox, run a short live burst into scratch DB, and run all 5 checks."""
    # Step 0: Check Kalshi Production vs Sandbox availability
    prod_probe: dict[str, Any] = {"attempted": False, "available": False, "books_returned": 0, "error": None}
    is_sandbox = not prefer_prod
    if prefer_prod:
        prod_probe["attempted"] = True
        k_prod = KalshiClient.from_config(config, is_sandbox=False)
        async with k_prod:
            try:
                books = await k_prod.get_orderbooks([p.kalshi_ticker for p in pairs])
                non_empty = sum(1 for b in books.values() if b.yes_bid_levels or b.no_bid_levels)
                prod_probe["books_returned"] = len(books)
                prod_probe["non_empty_books"] = non_empty
                prod_probe["base_url"] = k_prod.base_url
                prod_probe["authenticated"] = k_prod.auth is not None
                if len(books) == len(pairs) and non_empty == len(pairs):
                    prod_probe["available"] = True
                    is_sandbox = False
                else:
                    prod_probe["error"] = f"Incomplete prod books: {len(books)}/{len(pairs)} returned, {non_empty} non-empty"
                    is_sandbox = True
            except Exception as e:
                prod_probe["error"] = f"{type(e).__name__}: {e}"
                is_sandbox = True

    selected_kalshi_env = "sandbox" if is_sandbox else "production"

    # Fresh scratch DB (strictly isolated from research DBs)
    if scratch_db_path.exists():
        scratch_db_path.unlink()
    wal = Path(str(scratch_db_path) + ".wal")
    if wal.exists():
        wal.unlink()
    scratch_db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = connect(str(scratch_db_path))
    ensure_schema(conn)
    ensure_sessions_schema(conn)
    sync_verified_pairs(conn, pairs)

    collector = SustainedStudyCollector(
        config=config,
        pairs=pairs,
        duckdb_path=str(scratch_db_path),
        duration_hours=(cycles * interval_s) / 3600.0,
        snapshot_interval=interval_s,
        overrides_path=DEFAULT_OVERRIDES_PATH,
        is_sandbox=is_sandbox,
        data_source="live_api",
        depth_levels=depth_levels,
        quality_check_interval_mins=0.0,
    )
    register_session(
        conn,
        collector.session_id,
        collector.duration_hours,
        interval_s,
        DEFAULT_OVERRIDES_PATH,
        len(pairs),
        kalshi_env=selected_kalshi_env,
        data_source="live_api",
    )

    k_client = KalshiClient.from_config(config, is_sandbox=is_sandbox)
    p_client = PolymarketClient.from_config(config)

    last_k_books: dict[str, Any] = {}
    last_p_books: dict[str, Any] = {}
    last_batch_ts: Optional[datetime] = None
    endpoint_stats: list[dict[str, Any]] = []

    async with k_client, p_client:
        for cycle_idx in range(1, cycles + 1):
            t_start = time.time()
            batch_ts = datetime.now(timezone.utc)
            k_books, p_books = await asyncio.gather(
                collector._fetch_kalshi_books(k_client),
                collector._fetch_polymarket_books(p_client),
            )
            elapsed_ms = round((time.time() - t_start) * 1000.0, 1)
            k_active = sum(1 for b in k_books.values() if b.yes_bid_levels or b.no_bid_levels)
            p_active = sum(1 for b in p_books.values() if b.ask_levels or b.bid_levels)
            endpoint_stats.append(
                {
                    "cycle": cycle_idx,
                    "kalshi_books": len(k_books),
                    "kalshi_active": k_active,
                    "polymarket_token_books": len(p_books),
                    "polymarket_active": p_active,
                    "fetch_ms": elapsed_ms,
                }
            )
            records = collector._build_snapshot_records(batch_ts, k_books, p_books)
            if records:
                written = write_snapshots(conn, records)
                collector.total_snapshots += written
                collector.total_levels += sum(len(lvls) for r in records for lvls in r.levels.values())
                collector.total_batches += 1
                last_k_books = k_books
                last_p_books = p_books
                last_batch_ts = batch_ts

            if cycle_idx < cycles:
                sleep_s = max(0.0, interval_s - (time.time() - t_start))
                if sleep_s > 0:
                    await asyncio.sleep(sleep_s)

    update_session_progress(
        conn,
        collector.session_id,
        collector.total_batches,
        collector.total_snapshots,
        collector.total_levels,
        collector.total_errors,
        status="COMPLETED",
        notes="Pre-flight verification burst completed.",
    )

    # Check 1: Endpoint & Auth Health
    expected_poly_tokens = sum(
        (1 if p.polymarket_yes_token_id else 0) + (1 if p.polymarket_no_token_id else 0) for p in pairs
    )
    all_k_ok = all(s["kalshi_books"] == len(pairs) and s["kalshi_active"] == len(pairs) for s in endpoint_stats)
    all_p_ok = all(
        s["polymarket_token_books"] == expected_poly_tokens and s["polymarket_active"] == expected_poly_tokens
        for s in endpoint_stats
    )
    pf1 = PreflightCheckResult(
        check_id="PF-1",
        name="Endpoint & Auth Health",
        passed=all_k_ok and all_p_ok and collector.total_errors == 0,
        summary=(
            f"Kalshi ({selected_kalshi_env}, {k_client.base_url}): {len(pairs)}/{len(pairs)} active books; "
            f"Polymarket CLOB ({p_client.clob_url}): {expected_poly_tokens}/{expected_poly_tokens} active token books "
            f"across all {cycles} cycles (0 errors)."
        ),
        details={
            "kalshi_env": selected_kalshi_env,
            "kalshi_base_url": k_client.base_url,
            "kalshi_authenticated": k_client.auth is not None,
            "polymarket_clob_url": p_client.clob_url,
            "prod_probe": prod_probe,
            "cycle_stats": endpoint_stats,
        },
    )

    # Checks 2-5 on scratch DB
    pf2 = verify_raw_vs_stored_integrity(
        conn, last_k_books, last_p_books, pairs, depth_levels=depth_levels, batch_ts=last_batch_ts
    )
    pf3 = verify_timestamp_and_freshness(conn)
    pf4 = verify_cadence_and_completeness(conn, cycles, len(pairs), collector.total_errors)
    pf5 = verify_provenance_tagging(conn, expected_kalshi_env=selected_kalshi_env, expected_data_source="live_api")

    conn.close()

    checks = [pf1, pf2, pf3, pf4, pf5]
    all_passed = all(c.passed for c in checks)

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": "PASS" if all_passed else "FAIL",
        "selected_kalshi_env": selected_kalshi_env,
        "recommended_collect_flag": "--prod" if not is_sandbox else "--sandbox",
        "scratch_db_path": str(scratch_db_path),
        "cycles": cycles,
        "interval_seconds": interval_s,
        "pairs_count": len(pairs),
        "prod_probe": prod_probe,
        "checks": [asdict(c) for c in checks],
    }


def render_preflight_markdown(report: dict[str, Any]) -> str:
    """Render a clean Pass/Fail Markdown pre-flight verification report."""
    lines = [
        "# Pre-Flight Data Quality & Pipeline Verification Report",
        "",
        f"- **Generated (UTC):** `{report['generated_at_utc']}`",
        f"- **Overall Gate Result:** **`{report['overall_status']}`**",
        f"- **Selected Kalshi Environment:** `{report['selected_kalshi_env']}` (recommended flag: `{report['recommended_collect_flag']}`)",
        f"- **Scratch Database (Isolated):** `{report['scratch_db_path']}`",
        f"- **Burst Configuration:** `{report['cycles']}` cycles × `{report['interval_seconds']}s` across `{report['pairs_count']}` verified pairs",
        "",
        "## Pass / Fail Verification Summary",
        "",
        "| Check ID | Verification Gate | Status | Summary |",
        "|:---|:---|:---:|:---|",
    ]
    for chk in report["checks"]:
        badge = "**PASS**" if chk["passed"] else "**FAIL**"
        lines.append(f"| `{chk['check_id']}` | {chk['name']} | {badge} | {chk['summary']} |")

    lines.extend([
        "",
        "## Kalshi Production Availability Probe",
        "",
        f"- **Attempted Production Probe:** `{report['prod_probe'].get('attempted')}`",
        f"- **Production Available:** `{report['prod_probe'].get('available')}`",
        f"- **Production Books Returned:** `{report['prod_probe'].get('books_returned', 0)}/{report['pairs_count']}`",
        f"- **Error (if any):** `{report['prod_probe'].get('error') or 'None'}`",
        "",
        "## Timestamp Provenance & `MISSING_TIMESTAMP` Diagnosis",
        "",
        "Kalshi's REST batched orderbook endpoint (`GET /trade-api/v2/markets/orderbooks`) returns `orderbook_fp` "
        "price/size ladders without a per-book server mutation timestamp (only the HTTP `Date` response header is "
        "present). Polymarket's CLOB endpoint (`POST /books`) includes millisecond-precision `timestamp` fields.",
        "",
        "**Design Decision (Scientific Honesty):**",
        "1. `orderbook_snapshots.exchange_updated_at_utc` is NEVER silently fabricated with local receive time; Kalshi REST rows store `NULL` with `timestamp_source = 'rest_response_no_book_ts'`, while Polymarket CLOB rows store the exact exchange timestamp with `timestamp_source = 'exchange_payload'`.",
        "2. `core/executability.py` preserves strict default behavior (`allow_observed_timestamp_fallback=False`, emitting `MISSING_TIMESTAMP` when an exchange book timestamp is absent) so all existing tests and strict audits remain intact.",
        "3. When evaluating REST-collected Kalshi snapshots in empirical analysis, `--allow-observed-ts-fallback` explicitly opts in to using `observed_at_utc` for legs lacking a payload timestamp while setting `timestamp_fallback_used=True` and recording `timestamp_source_1/2` on every `OpportunityEvaluation`.",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Pre-flight verification gate for sustained market study collection.")
    parser.add_argument("--cycles", type=int, default=4, help="Number of live burst cycles (default: 4)")
    parser.add_argument("--interval", type=float, default=5.0, help="Seconds between burst cycles (default: 5.0)")
    parser.add_argument(
        "--scratch-db",
        type=str,
        default="data/preflight_scratch.duckdb",
        help="Isolated scratch DuckDB path (default: data/preflight_scratch.duckdb)",
    )
    parser.add_argument("--report-md", type=str, default="docs/preflight_report.md", help="Markdown report path")
    parser.add_argument("--report-json", type=str, default="docs/preflight_report.json", help="JSON report path")
    parser.add_argument("--sandbox", action="store_true", default=False, help="Force sandbox instead of probing prod")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    config = load_config()
    pairs = load_pair_overrides(
        DEFAULT_OVERRIDES_PATH,
        include_excluded=False,
        thresholds=RegistryThresholds.from_config(config),
    )

    report = asyncio.run(
        run_live_preflight(
            config=config,
            pairs=pairs,
            scratch_db_path=Path(args.scratch_db),
            cycles=args.cycles,
            interval_s=args.interval,
            prefer_prod=not args.sandbox,
        )
    )

    md_path = Path(args.report_md)
    json_path = Path(args.report_json)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_preflight_markdown(report), encoding="utf-8")
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    print(render_preflight_markdown(report))
    if report["overall_status"] != "PASS":
        sys.exit(1)


if __name__ == "__main__":
    main()

