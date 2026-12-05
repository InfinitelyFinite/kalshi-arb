"""Offline tests for figure generation, zero-opportunity graceful handling, LaTeX tables, and Numbers Ledger."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

from core.config_loader import load_config
from core.pair_registry import DEFAULT_OVERRIDES_PATH, MarketPairOverride
from core.snapshot_store import SnapshotRecord, connect, ensure_schema, sync_verified_pairs, write_snapshots
from figures.diagrams_src.generate_diagrams import generate_all_diagrams
from scripts.analyze_study import StudyAnalyzer
from scripts.export_paper_assets import build_numbers_ledger, generate_latex_tables
from scripts.make_figures import extract_db_telemetry, generate_all_real_data_figures, write_captions_and_index


def _build_zero_opportunity_fixture_db(tmp_path: Path) -> Path:
    db = tmp_path / "zero_opp.duckdb"
    conn = connect(str(db))
    ensure_schema(conn)
    pair = MarketPairOverride(
        pair_id="dem-nom-2028-gavin-newsom",
        category="politics",
        status="excluded",
        exclusion_reason="fixture",
        kalshi_ticker="KXPRESNOMD-28-GN",
        polymarket_condition_id="0x0f49db97f71c68b1e42a6d16e3de93d85dbf7d4148e3f018eb79e88554be9f75",
        polymarket_yes_token_id="101",
        polymarket_no_token_id="102",
    )
    pair.status = "verified"
    sync_verified_pairs(conn, [pair])

    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    recs: list[SnapshotRecord] = []
    for i in range(4):
        ts = t0 + timedelta(seconds=5 * i)
        naive = ts.replace(tzinfo=None)
        # Sums = 52 + 52 = 104c -> strictly 0 raw & 0 executable opportunities
        recs.append(
            SnapshotRecord(
                ts=ts, platform="kalshi", ticker=pair.kalshi_ticker,
                observed_at_utc=naive, exchange_updated_at_utc=None,
                ask_yes=Decimal("52"), ask_no=Decimal("52"),
                ask_yes_size=Decimal("100"), ask_no_size=Decimal("100"),
                bid_yes=Decimal("48"), bid_no=Decimal("48"),
                bid_yes_size=Decimal("100"), bid_no_size=Decimal("100"),
                market_status="open", tradable=True, data_source="live_api",
                kalshi_env="production", timestamp_source="rest_response_no_book_ts",
                levels={"yes_ask": [(Decimal("52"), Decimal("100"))], "no_ask": [(Decimal("52"), Decimal("100"))]},
            )
        )
        recs.append(
            SnapshotRecord(
                ts=ts, platform="polymarket", ticker=pair.polymarket_condition_id,
                observed_at_utc=naive, exchange_updated_at_utc=naive,
                ask_yes=Decimal("52"), ask_no=Decimal("52"),
                ask_yes_size=Decimal("100"), ask_no_size=Decimal("100"),
                bid_yes=Decimal("48"), bid_no=Decimal("48"),
                bid_yes_size=Decimal("100"), bid_no_size=Decimal("100"),
                market_status="open", tradable=True, data_source="live_api",
                kalshi_env="production", timestamp_source="exchange_payload",
                levels={"yes_ask": [(Decimal("52"), Decimal("100"))], "no_ask": [(Decimal("52"), Decimal("100"))]},
            )
        )
    write_snapshots(conn, recs)
    conn.close()
    return db


def test_all_figures_diagrams_tables_and_ledger_on_zero_opp_fixture(tmp_path: Path) -> None:
    db = _build_zero_opportunity_fixture_db(tmp_path)
    cfg = load_config()
    conn = connect(str(db), read_only=True)
    summary = StudyAnalyzer(conn, cfg, allow_observed_ts_fallback=True).run_study()
    conn.close()

    assert summary["research_question_2_funnel"]["funnel_stages"]["4_executable_candidate_observations"] == 0

    telemetry = extract_db_telemetry(db, allow_ts_fallback=True)
    fig_root = tmp_path / "figures"
    rep_dir = fig_root / "report"
    pres_dir = fig_root / "presentation"

    real_m = generate_all_real_data_figures(summary, telemetry, None, None, rep_dir, pres_dir, str(db))
    diag_m = generate_all_diagrams(rep_dir, pres_dir)
    write_captions_and_index(real_m + diag_m, fig_root)

    assert len(real_m) == 12
    assert len(diag_m) == 9
    for item in real_m + diag_m:
        assert Path(item["report_pdf"]).exists()
        assert Path(item["report_png"]).exists()
        assert Path(item["presentation_png"]).exists()
        assert Path(item["presentation_svg"]).exists()
    assert (fig_root / "INDEX.md").exists()
    assert (fig_root / "captions.json").exists()

    # Export all 7 LaTeX tables and verify Numbers Ledger exact consistency
    tables_dir = tmp_path / "tables"
    tables = generate_latex_tables(summary, summary, None, None, Path(DEFAULT_OVERRIDES_PATH), tables_dir)
    assert len(tables) == 7
    for tp in tables:
        assert Path(tp).exists()
        assert r"\toprule" in Path(tp).read_text(encoding="utf-8")

    ledger = build_numbers_ledger(summary, {"overall_reliability": "usable"}, None, None, {"overall_status": "PASS"}, {"overall_status": "PASS"}, "fresh.json", "dq.json")
    assert ledger["entries"]["fresh_total_evaluations"]["value"] == summary["research_question_2_funnel"]["funnel_stages"]["1_total_pair_evaluations"]
    assert ledger["entries"]["fresh_executable_observations"]["value"] == 0
    assert ledger["entries"]["fresh_kalshi_env"]["value"] == "production"

