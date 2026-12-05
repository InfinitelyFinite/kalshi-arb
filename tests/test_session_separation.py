"""Offline tests guaranteeing strict session separation between original archive and fresh DBs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from core.config_loader import load_config
from core.pair_registry import MarketPairOverride
from core.snapshot_store import SnapshotRecord, connect, ensure_schema, sync_verified_pairs, write_snapshots
from scripts.analyze_study import StudyAnalyzer
from scripts.compare_studies import build_comparison, inspect_db_provenance


def _make_isolated_db(path: Path, ask_k: str, ask_p: str, kalshi_env: str, n_steps: int) -> Path:
    conn = connect(str(path))
    ensure_schema(conn)
    pair = MarketPairOverride(
        pair_id="dem-nom-2028-sep",
        category="politics",
        status="excluded",
        exclusion_reason="fixture",
        kalshi_ticker="KXSEP-1",
        polymarket_condition_id="0x" + "b" * 64,
        polymarket_yes_token_id="201",
        polymarket_no_token_id="202",
    )
    pair.status = "verified"
    sync_verified_pairs(conn, [pair])

    t0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
    recs = []
    for i in range(n_steps):
        ts = t0 + timedelta(seconds=5 * i)
        naive = ts.replace(tzinfo=None)
        recs.append(
            SnapshotRecord(
                ts=ts, platform="kalshi", ticker="KXSEP-1",
                observed_at_utc=naive, exchange_updated_at_utc=naive,
                ask_yes=Decimal(ask_k), ask_no=Decimal("90"),
                ask_yes_size=Decimal("100"), ask_no_size=Decimal("100"),
                market_status="open", tradable=True, data_source="live_api",
                kalshi_env=kalshi_env, timestamp_source="exchange_payload",
                levels={"yes_ask": [(Decimal(ask_k), Decimal("100"))], "no_ask": [(Decimal("90"), Decimal("100"))]},
            )
        )
        recs.append(
            SnapshotRecord(
                ts=ts, platform="polymarket", ticker="0x" + "b" * 64,
                observed_at_utc=naive, exchange_updated_at_utc=naive,
                ask_yes=Decimal("90"), ask_no=Decimal(ask_p),
                ask_yes_size=Decimal("100"), ask_no_size=Decimal("100"),
                market_status="open", tradable=True, data_source="live_api",
                kalshi_env=kalshi_env, timestamp_source="exchange_payload",
                levels={"yes_ask": [(Decimal("90"), Decimal("100"))], "no_ask": [(Decimal(ask_p), Decimal("100"))]},
            )
        )
    write_snapshots(conn, recs)
    conn.close()
    return path


def test_session_separation_original_vs_fresh(tmp_path: Path) -> None:
    # Original archive fixture: artificial 15c edge, sandbox env, 3 steps
    orig_db = _make_isolated_db(tmp_path / "original.duckdb", "40", "45", "sandbox", n_steps=3)
    # Fresh live fixture: efficient market (51+51=102c -> 0 opps), production env, 5 steps
    fresh_db = _make_isolated_db(tmp_path / "fresh.duckdb", "51", "51", "production", n_steps=5)

    cfg = load_config()
    c_orig = connect(str(orig_db), read_only=True)
    orig_res = StudyAnalyzer(c_orig, cfg).run_study()
    c_orig.close()

    c_fresh = connect(str(fresh_db), read_only=True)
    fresh_res = StudyAnalyzer(c_fresh, cfg).run_study()
    c_fresh.close()

    # Verify complete isolation
    assert orig_res["metadata"]["synchronized_pair_observations"] == 3
    assert orig_res["metadata"]["kalshi_environments"] == ["sandbox"]
    assert orig_res["research_question_2_funnel"]["funnel_stages"]["4_executable_candidate_observations"] == 3

    assert fresh_res["metadata"]["synchronized_pair_observations"] == 5
    assert fresh_res["metadata"]["kalshi_environments"] == ["production"]
    assert fresh_res["research_question_2_funnel"]["funnel_stages"]["4_executable_candidate_observations"] == 0

    comp = build_comparison(
        orig_res, fresh_res, {}, {},
        inspect_db_provenance(orig_db), inspect_db_provenance(fresh_db),
    )
    assert comp["original_study"]["executable_observations"] == 3
    assert comp["fresh_collection"]["executable_observations"] == 0
    assert comp["provenance_audit"]["original_archive"]["kalshi_environments"] == ["sandbox"]
    assert comp["provenance_audit"]["fresh_collection"]["kalshi_environments"] == ["production"]

