"""Offline unit tests for pre-flight data quality verification (`scripts/preflight_check.py`)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.pair_registry import MarketPairOverride
from core.snapshot_store import SnapshotRecord, connect, ensure_schema, sync_verified_pairs, write_snapshots
from scripts.collect_market_snapshots import resolve_data_source
from scripts.collect_study import ensure_sessions_schema, register_session
from scripts.preflight_check import (
    verify_cadence_and_completeness,
    verify_provenance_tagging,
    verify_raw_vs_stored_integrity,
    verify_timestamp_and_freshness,
)


def _make_pair() -> MarketPairOverride:
    p = MarketPairOverride(
        pair_id="dem-nom-2028-test",
        category="politics",
        status="excluded",
        exclusion_reason="fixture",
        kalshi_ticker="KXPRESNOMD-28-TEST",
        polymarket_condition_id="0x" + "a" * 64,
        polymarket_yes_token_id="1001",
        polymarket_no_token_id="1002",
    )
    p.status = "verified"
    return p


def _make_raw_books(ts: datetime):
    k_book = MagicMock()
    k_book.yes_bid_levels = [(Decimal("40"), Decimal("50")), (Decimal("38"), Decimal("100"))]
    k_book.no_bid_levels = [(Decimal("58"), Decimal("60")), (Decimal("55"), Decimal("100"))]
    k_book.exchange_updated_at = None  # Kalshi REST omits book timestamp

    p_yes = MagicMock()
    p_yes.ask_levels = [(Decimal("43"), Decimal("80")), (Decimal("45"), Decimal("120"))]
    p_yes.bid_levels = [(Decimal("41"), Decimal("70"))]
    p_yes.exchange_updated_at = ts

    p_no = MagicMock()
    p_no.ask_levels = [(Decimal("59"), Decimal("90")), (Decimal("61"), Decimal("150"))]
    p_no.bid_levels = [(Decimal("57"), Decimal("75"))]
    p_no.exchange_updated_at = ts
    return {"KXPRESNOMD-28-TEST": k_book}, {"1001": p_yes, "1002": p_no}


def _populate_good_db(tmp_path: Path, cycles: int = 3):
    db = tmp_path / "pf_good.duckdb"
    conn = connect(str(db))
    ensure_schema(conn)
    ensure_sessions_schema(conn)
    pair = _make_pair()
    sync_verified_pairs(conn, [pair])
    register_session(conn, "sess-pf-1", 0.01, 5.0, "config/market_overrides.yaml", 1, kalshi_env="production", data_source="live_api")

    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    raw_k, raw_p = {}, {}
    last_ts = t0
    for i in range(cycles):
        ts = t0 + timedelta(seconds=5 * i)
        last_ts = ts
        raw_k, raw_p = _make_raw_books(ts)
        naive = ts.replace(tzinfo=None)
        recs = [
            SnapshotRecord(
                ts=ts, platform="kalshi", ticker=pair.kalshi_ticker,
                observed_at_utc=naive, exchange_updated_at_utc=None,
                ask_yes=Decimal("42"), ask_no=Decimal("60"),
                ask_yes_size=Decimal("60"), ask_no_size=Decimal("50"),
                bid_yes=Decimal("40"), bid_no=Decimal("58"),
                bid_yes_size=Decimal("50"), bid_no_size=Decimal("60"),
                market_status="open", tradable=True, data_source="live_api",
                kalshi_env="production", timestamp_source="rest_response_no_book_ts",
                levels={
                    "yes_ask": [(Decimal("42"), Decimal("60")), (Decimal("45"), Decimal("100"))],
                    "no_ask": [(Decimal("60"), Decimal("50")), (Decimal("62"), Decimal("100"))],
                    "yes_bid": [(Decimal("40"), Decimal("50")), (Decimal("38"), Decimal("100"))],
                    "no_bid": [(Decimal("58"), Decimal("60")), (Decimal("55"), Decimal("100"))],
                },
            ),
            SnapshotRecord(
                ts=ts, platform="polymarket", ticker=pair.polymarket_condition_id,
                observed_at_utc=naive, exchange_updated_at_utc=naive,
                ask_yes=Decimal("43"), ask_no=Decimal("59"),
                ask_yes_size=Decimal("80"), ask_no_size=Decimal("90"),
                bid_yes=Decimal("41"), bid_no=Decimal("57"),
                bid_yes_size=Decimal("70"), bid_no_size=Decimal("75"),
                market_status="open", tradable=True, data_source="live_api",
                kalshi_env="production", timestamp_source="exchange_payload",
                levels={
                    "yes_ask": [(Decimal("43"), Decimal("80")), (Decimal("45"), Decimal("120"))],
                    "no_ask": [(Decimal("59"), Decimal("90")), (Decimal("61"), Decimal("150"))],
                    "yes_bid": [(Decimal("41"), Decimal("70"))],
                    "no_bid": [(Decimal("57"), Decimal("75"))],
                },
            ),
        ]
        write_snapshots(conn, recs)
    return conn, pair, raw_k, raw_p, last_ts


def test_preflight_all_checks_pass_on_valid_fixture(tmp_path: Path) -> None:
    conn, pair, raw_k, raw_p, last_ts = _populate_good_db(tmp_path, cycles=3)
    try:
        r2 = verify_raw_vs_stored_integrity(conn, raw_k, raw_p, [pair], batch_ts=last_ts)
        assert r2.passed, r2.details
        r3 = verify_timestamp_and_freshness(conn)
        assert r3.passed, r3.details
        assert r3.details["executability_check"]["strict_missing_ts_reject"] is True
        assert r3.details["executability_check"]["fallback_flagged"] is True
        r4 = verify_cadence_and_completeness(conn, expected_cycles=3, expected_pairs=1, error_count=0)
        assert r4.passed, r4.details
        r5 = verify_provenance_tagging(conn, expected_kalshi_env="production", expected_data_source="live_api")
        assert r5.passed, r5.details
    finally:
        conn.close()


def test_preflight_detects_mismatched_derived_ask(tmp_path: Path) -> None:
    conn, pair, raw_k, raw_p, last_ts = _populate_good_db(tmp_path, cycles=2)
    try:
        # Corrupt Kalshi stored ask_yes (raw no_bid=58 => derived ask_yes must be 42, not 44)
        conn.execute("UPDATE orderbook_snapshots SET ask_yes = 44 WHERE platform = 'kalshi'")
        r2 = verify_raw_vs_stored_integrity(conn, raw_k, raw_p, [pair], batch_ts=last_ts)
        assert not r2.passed
        assert any("derived ask_yes mismatch" in m for m in r2.details["mismatches"])
    finally:
        conn.close()


def test_preflight_detects_missing_cycles_and_errors(tmp_path: Path) -> None:
    conn, pair, _, _, _ = _populate_good_db(tmp_path, cycles=2)
    try:
        r4_missing = verify_cadence_and_completeness(conn, expected_cycles=4, expected_pairs=1, error_count=0)
        assert not r4_missing.passed
        assert any("distinct_batches=2 != expected_cycles=4" in i for i in r4_missing.details["issues"])

        r4_err = verify_cadence_and_completeness(conn, expected_cycles=2, expected_pairs=1, error_count=1)
        assert not r4_err.passed
        assert any("error_count=1" in i for i in r4_err.details["issues"])
    finally:
        conn.close()


def test_preflight_detects_missing_polymarket_timestamp(tmp_path: Path) -> None:
    conn, _, _, _, _ = _populate_good_db(tmp_path, cycles=2)
    try:
        conn.execute("UPDATE orderbook_snapshots SET exchange_updated_at_utc = NULL WHERE platform = 'polymarket'")
        r3 = verify_timestamp_and_freshness(conn)
        assert not r3.passed
        assert any("polymarket:" in i for i in r3.details["issues"])
    finally:
        conn.close()


def test_collect_market_snapshots_offline_default_guard() -> None:
    assert resolve_data_source(live=False, requested=None) == "synthetic"
    assert resolve_data_source(live=True, requested=None) == "live_api"
    with pytest.raises(ValueError, match="Refusing to tag offline simulated snapshots"):
        resolve_data_source(live=False, requested="live_api")

