"""Comprehensive offline unit tests for RiskManager and PaperTradingEngine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import random

import pytest

from core.executability import ExecutabilityParams
from core.paper_trader import (
    MarketFrame,
    PaperTradingConfig,
    PaperTradingEngine,
    _choose_leg_order,
    compute_lockup_metrics,
    simulate_buy_fill,
    write_paper_trading_results,
)
from core.risk_manager import RiskLimits, RiskManager, RiskOrderRequest
from core.snapshot_store import connect, ensure_schema


def _frame(
    ts: datetime,
    k_yes_asks,
    p_no_asks,
    k_yes_bids=None,
    p_no_bids=None,
    pair_id: str = "dem-nom-2028-test",
    settlement_utc: datetime = datetime(2028, 11, 7, 12, 0, tzinfo=timezone.utc),
) -> MarketFrame:
    return MarketFrame(
        ts_utc=ts,
        pairs={
            pair_id: {
                "settlement_utc": settlement_utc,
                "kalshi": {
                    "snapshot_id": 1,
                    "ticker": "KXTEST",
                    "ask_yes": k_yes_asks[0][0] if k_yes_asks else None,
                    "ask_no": Decimal("99"),
                    "yes_ask_ladder": k_yes_asks,
                    "no_ask_ladder": [(Decimal("99"), Decimal("100"))],
                    "yes_bid_ladder": k_yes_bids if k_yes_bids is not None else [(Decimal("38"), Decimal("100"))],
                    "no_bid_ladder": [(Decimal("1"), Decimal("100"))],
                    "observed_at_utc": ts,
                    "exchange_updated_at_utc": ts,
                    "tradable": True,
                    "data_source": "live_api",
                },
                "polymarket": {
                    "snapshot_id": 2,
                    "ticker": "0xPOLY",
                    "ask_yes": Decimal("99"),
                    "ask_no": p_no_asks[0][0] if p_no_asks else None,
                    "yes_ask_ladder": [(Decimal("99"), Decimal("100"))],
                    "no_ask_ladder": p_no_asks,
                    "yes_bid_ladder": [(Decimal("1"), Decimal("100"))],
                    "no_bid_ladder": p_no_bids if p_no_bids is not None else [(Decimal("48"), Decimal("100"))],
                    "observed_at_utc": ts,
                    "exchange_updated_at_utc": ts,
                    "tradable": True,
                    "data_source": "live_api",
                },
            }
        },
    )


def test_leg_policy_ordering() -> None:
    rng = random.Random(42)
    k = {"platform": "kalshi", "ask_ladder": [(Decimal("40"), Decimal("50"))]}
    p = {"platform": "polymarket", "ask_ladder": [(Decimal("50"), Decimal("15"))]}
    assert _choose_leg_order("thinner_book_first", k, p, rng)[0]["platform"] == "polymarket"
    assert _choose_leg_order("kalshi_first", k, p, rng)[0]["platform"] == "kalshi"
    assert _choose_leg_order("polymarket_first", k, p, rng)[0]["platform"] == "polymarket"
    assert _choose_leg_order("concurrent", k, p, rng)[0]["platform"] == "kalshi"


def test_partial_fill_multi_level_depth() -> None:
    params = ExecutabilityParams(kalshi_taker_rate=Decimal("0.0"), polymarket_taker_rate=Decimal("0.0"))
    ladder = [(Decimal("40"), Decimal("4")), (Decimal("42"), Decimal("3")), (Decimal("50"), Decimal("20"))]
    # Limit 43c fills 4@40 + 3@42 = 7 contracts (partial out of 10), VWAP = (160+126)/7 = 40.8571...
    fill = simulate_buy_fill(ladder, Decimal("10"), Decimal("43"), "kalshi", params)
    assert fill.filled_qty == Decimal("7")
    assert fill.levels_consumed == 2
    assert round(fill.vwap_cents, 4) == Decimal("40.8571")


def test_zero_lookahead_and_hand_verified_unhedged_unwind_pnl() -> None:
    """Leg 1 fills 10@40c on Kalshi at t0; at t0+5s Polymarket ask jumps above limit -> Leg 2 misses!
    Then at t0+10s (unwind delay 5s), Kalshi bid ladder has 10@35c -> hand-verified unwind loss = -$0.50.
    Also verifies zero lookahead: engine submits at t0 based ONLY on t0's favorable book.
    """
    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=5)
    t2 = t0 + timedelta(seconds=10)

    frames = [
        # t0: 40 + 50 = 90c (10c raw edge) -> decision submits!
        _frame(t0, [(Decimal("40"), Decimal("20"))], [(Decimal("50"), Decimal("20"))], k_yes_bids=[(Decimal("38"), Decimal("20"))]),
        # t1 (t0+5s): Polymarket ask jumped to 65c (> limit 50.5c) -> Leg 2 misses!
        _frame(t1, [(Decimal("40"), Decimal("20"))], [(Decimal("65"), Decimal("20"))], k_yes_bids=[(Decimal("36"), Decimal("20"))]),
        # t2 (t1+5s unwind): Kalshi YES bid is 35c -> exiting 10 contracts yields $3.50 vs $4.00 entry = -$0.50
        _frame(t2, [(Decimal("40"), Decimal("20"))], [(Decimal("65"), Decimal("20"))], k_yes_bids=[(Decimal("35"), Decimal("20"))]),
    ]
    cfg = PaperTradingConfig(
        leg_policy="kalshi_first",
        size_q=10,
        leg1_latency_s=0.0,
        leg2_latency_s=5.0,
        unwind_delay_s=5.0,
        max_price_slippage_cents=Decimal("0.5"),
        exec_params=ExecutabilityParams(min_edge_cents=Decimal("2.0"), kalshi_taker_rate=Decimal("0.0"), polymarket_taker_rate=Decimal("0.0")),
        seed=42,
    )
    eng = PaperTradingEngine(cfg)
    summary = eng.run_replay(frames)

    assert summary["execution_stats"]["signals_triggered"] == 1
    assert summary["execution_stats"]["partial_unhedged_orders"] == 1
    assert summary["execution_stats"]["leg_failure_rate_pct"] == 100.0
    assert len(eng.positions) == 1
    pos = eng.positions[0]
    assert pos["hedged_qty"] == 0.0
    assert pos["unhedged_qty"] == 10.0
    assert pos["unhedged_platform"] == "kalshi"
    # Entry cost = 10 * 40c = $4.00; Exit at 35c = $3.50 -> exact realized loss = -$0.50
    assert pos["unwind_exit_delay_pnl_usd"] == pytest.approx(-0.50, abs=1e-6)
    # Worst-case hold-to-settlement loss = -$4.00
    assert pos["unwind_hold_worst_case_pnl_usd"] == pytest.approx(-4.00, abs=1e-6)
    # Expected mark-to-mid at entry: mid=(40+38)/2=39c -> 10*(39-40) = -$0.10
    assert pos["unwind_hold_expected_pnl_usd"] == pytest.approx(-0.10, abs=1e-6)


def test_lockup_annualized_return_math() -> None:
    t0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    t_settle = datetime(2028, 11, 7, 12, 0, tzinfo=timezone.utc)  # ~710 days = 1.9439 years
    m = compute_lockup_metrics(t0, t_settle, Decimal("98"), Decimal("2"), risk_free_annual_rate=0.045)
    assert m["simulated"] is True
    assert m["lockup_days"] == pytest.approx(710.0, abs=0.1)
    assert m["nominal_return_pct"] == pytest.approx(2.0408, abs=0.01)
    # (1 + 2/98)^(1/1.9439) - 1 ≈ 1.044% APR << 4.5% Treasury
    assert 0.9 < m["annualized_return_pct"] < 1.2
    assert m["excess_vs_treasury_pct"] < 0.0


def test_risk_manager_all_gates_and_kill_switch() -> None:
    t0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    rm = RiskManager(
        limits=RiskLimits(
            max_unhedged_exposure_usd=Decimal("10.00"),
            max_position_per_pair=20,
            max_total_exposure_usd=Decimal("50.00"),
            max_per_leg_timing_skew_s=Decimal("5.0"),
            daily_loss_limit_usd=Decimal("25.00"),
            kill_switch_consecutive_failures=2,
        ),
        kalshi_starting_cash_usd=Decimal("30.00"),
        polymarket_starting_cash_usd=Decimal("30.00"),
    )
    ok_req = RiskOrderRequest("p1", "d1", 10, Decimal("5"), Decimal("5"), Decimal("1.0"), t0)
    allowed, reason, _ = rm.check_order(ok_req)
    assert allowed is True and reason == "ALLOWED"

    # Insufficient Kalshi cash
    a, r, _ = rm.check_order(RiskOrderRequest("p1", "d1", 10, Decimal("35"), Decimal("5"), Decimal("1.0"), t0))
    assert not a and r == "INSUFFICIENT_KALSHI_CASH"

    # Insufficient Polymarket cash
    a, r, _ = rm.check_order(RiskOrderRequest("p1", "d1", 10, Decimal("5"), Decimal("35"), Decimal("1.0"), t0))
    assert not a and r == "INSUFFICIENT_POLYMARKET_CASH"

    # Timing skew exceeded
    a, r, _ = rm.check_order(RiskOrderRequest("p1", "d1", 10, Decimal("5"), Decimal("5"), Decimal("8.0"), t0))
    assert not a and r == "MAX_PER_LEG_TIMING_SKEW_EXCEEDED"

    # Unhedged limit exceeded
    a, r, _ = rm.check_order(RiskOrderRequest("p1", "d1", 10, Decimal("5"), Decimal("5"), Decimal("1.0"), t0, projected_unhedged_usd=Decimal("15")))
    assert not a and r == "MAX_UNHEDGED_EXPOSURE_EXCEEDED"

    # Position per pair exceeded
    a, r, _ = rm.check_order(RiskOrderRequest("p1", "d1", 25, Decimal("5"), Decimal("5"), Decimal("1.0"), t0))
    assert not a and r == "MAX_POSITION_PER_PAIR_EXCEEDED"

    # Max total exposure exceeded
    rm.state.total_exposure_usd = Decimal("45.00")
    a, r, _ = rm.check_order(ok_req)
    assert not a and r == "MAX_TOTAL_EXPOSURE_EXCEEDED"
    rm.state.total_exposure_usd = Decimal("0.00")

    # Daily loss limit exceeded
    rm.state.realized_pnl_today_usd = Decimal("-25.00")
    a, r, _ = rm.check_order(ok_req)
    assert not a and r == "DAILY_LOSS_LIMIT_EXCEEDED"
    rm.state.realized_pnl_today_usd = Decimal("0.00")

    # Kill switch after 2 consecutive failures + explicit reset
    assert rm.record_leg_outcome(False, "p1", t0, "fail1") is False
    assert rm.record_leg_outcome(False, "p1", t0, "fail2") is True
    a, r, _ = rm.check_order(ok_req)
    assert not a and r == "KILL_SWITCH_ACTIVE"
    rm.reset_kill_switch("tester", "verified fix", t0)
    a, r, _ = rm.check_order(ok_req)
    assert a is True and r == "ALLOWED"


def test_deterministic_replay_idempotent_writes_and_research_isolation(tmp_path: Path) -> None:
    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=5)
    frames = [
        _frame(t0, [(Decimal("45"), Decimal("50"))], [(Decimal("50"), Decimal("50"))]),
        _frame(t1, [(Decimal("45"), Decimal("50"))], [(Decimal("50"), Decimal("50"))]),
    ]
    cfg = PaperTradingConfig(
        leg_policy="thinner_book_first",
        size_q=10,
        leg1_latency_s=0.0,
        leg2_latency_s=5.0,
        exec_params=ExecutabilityParams(min_edge_cents=Decimal("2.0"), kalshi_taker_rate=Decimal("0.0")),
        seed=123,
        param_set_id="det_test_1",
    )
    e1 = PaperTradingEngine(cfg)
    s1 = e1.run_replay(frames)
    e2 = PaperTradingEngine(cfg)
    s2 = e2.run_replay(frames)
    assert s1 == s2

    # Idempotent DuckDB persistence + zero contamination of orderbook_snapshots / research_snapshots
    db = tmp_path / "paper_iso.duckdb"
    conn = connect(str(db))
    ensure_schema(conn)
    c1 = write_paper_trading_results(conn, e1)
    c2 = write_paper_trading_results(conn, e1)
    assert c1 == c2
    assert conn.execute("SELECT count(*) FROM paper_orders WHERE param_set_id = 'det_test_1'").fetchone()[0] == len(e1.orders)
    assert conn.execute("SELECT count(*) FROM orderbook_snapshots").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM research_snapshots").fetchone()[0] == 0
    conn.close()

