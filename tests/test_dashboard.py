"""Offline unit & API tests for the localhost-only Monitoring Dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

from fastapi.testclient import TestClient

from core.paper_trader import MarketFrame
from dashboard.app import DashboardController, DashboardParamsModel, build_frame_state, create_app


def _sample_frames() -> list[MarketFrame]:
    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(seconds=5)
    f0 = MarketFrame(
        ts_utc=t0,
        pairs={
            "dem-nom-2028-test": {
                "kalshi": {
                    "snapshot_id": 1, "ticker": "KXTEST",
                    "ask_yes": Decimal("40"), "ask_no": Decimal("62"),
                    "yes_ask_ladder": [(Decimal("40"), Decimal("50"))],
                    "no_ask_ladder": [(Decimal("62"), Decimal("50"))],
                    "yes_bid_ladder": [(Decimal("38"), Decimal("50"))],
                    "no_bid_ladder": [(Decimal("60"), Decimal("50"))],
                    "observed_at_utc": t0, "exchange_updated_at_utc": t0,
                    "tradable": True, "data_source": "live_api",
                },
                "polymarket": {
                    "snapshot_id": 2, "ticker": "0xPOLY",
                    "ask_yes": Decimal("62"), "ask_no": Decimal("52"),
                    "yes_ask_ladder": [(Decimal("62"), Decimal("50"))],
                    "no_ask_ladder": [(Decimal("52"), Decimal("50"))],
                    "yes_bid_ladder": [(Decimal("60"), Decimal("50"))],
                    "no_bid_ladder": [(Decimal("50"), Decimal("50"))],
                    "observed_at_utc": t0, "exchange_updated_at_utc": t0 - timedelta(seconds=2),
                    "tradable": True, "data_source": "live_api",
                },
            }
        },
    )
    f1 = MarketFrame(
        ts_utc=t1,
        pairs={
            "dem-nom-2028-test": {
                "kalshi": {**f0.pairs["dem-nom-2028-test"]["kalshi"], "observed_at_utc": t1, "exchange_updated_at_utc": t1, "yes_ask_ladder": [(Decimal("52"), Decimal("50"))], "ask_yes": Decimal("52")},
                "polymarket": {**f0.pairs["dem-nom-2028-test"]["polymarket"], "observed_at_utc": t1, "exchange_updated_at_utc": t1, "no_ask_ladder": [(Decimal("52"), Decimal("50"))], "ask_no": Decimal("52")},
            }
        },
    )
    return [f0, f1]


def test_build_frame_state_exact_funnel_skew_and_depth() -> None:
    frames = _sample_frames()
    # Frame 0: Kalshi YES=40 + Poly NO=52 = 92c (8c raw edge, Kalshi fee on 40c q=10 = ceil(0.07*10*0.4*0.6*100)=17c -> 1.7c/bundle -> net=6.3c > 2c)
    state = build_frame_state(frames[0], DashboardParamsModel(size_q=10, min_edge_cents=2.0, tau_fresh_s=10.0, tau_skew_s=5.0))
    assert state["funnel"]["total_evaluations"] == 2
    assert state["funnel"]["raw_opportunities"] == 1
    assert state["funnel"]["executable_candidates"] == 1
    assert state["freshness"][0]["quote_skew_s"] == 2.0
    assert state["freshness"][0]["fresh_ok"] is True
    assert state["inspector"]["kalshi_book"]["yes_ask"][0]["price"] == 40.0


def test_dashboard_live_param_reevaluation_and_demo_replay_sequence() -> None:
    ctrl = DashboardController(mode="demo", preloaded_frames=_sample_frames())
    app = create_app(controller=ctrl, start_loop=False)
    client = TestClient(app)

    # Initial frame 0 has 1 executable candidate at E_min=2.0
    r0 = client.get("/api/state").json()
    assert r0["frame"]["funnel"]["executable_candidates"] == 1
    assert r0["meta"]["data_source_badge"] == "REPLAY DEMO"

    # Raising E_min to 10.0c dynamically re-evaluates through evaluate_opportunity -> 0 executable
    r_hi = client.post("/api/params", json={
        "size_q": 10, "tau_fresh_s": 10.0, "tau_skew_s": 5.0,
        "min_edge_cents": 10.0, "fee_scenario": "baseline", "allow_observed_ts_fallback": True,
    }).json()
    assert r_hi["frame"]["funnel"]["executable_candidates"] == 0
    assert r_hi["frame"]["scenario"]["min_edge_cents"] == 10.0

    # Reset back to E_min=2.0 and step through stored replay sequence
    client.post("/api/params", json={
        "size_q": 10, "tau_fresh_s": 10.0, "tau_skew_s": 5.0,
        "min_edge_cents": 2.0, "fee_scenario": "baseline", "allow_observed_ts_fallback": True,
    })
    s1 = client.post("/api/demo/control", json={"action": "step"}).json()
    assert s1["frame"]["funnel"]["executable_candidates"] == 1
    s2 = client.post("/api/demo/control", json={"action": "step"}).json()
    assert s2["frame"]["funnel"]["executable_candidates"] == 0  # Frame 1 has 52+52=104c -> no arb


def test_dashboard_zero_credentials_and_zero_order_endpoints() -> None:
    ctrl = DashboardController(mode="demo", preloaded_frames=_sample_frames())
    app = create_app(controller=ctrl, start_loop=False)

    # Assert ZERO order-execution routes exist anywhere in FastAPI
    route_paths = [getattr(r, "path", "") for r in app.routes]
    for forbidden in ("order", "execute", "trade", "cancel", "submit"):
        assert not any(forbidden in p.lower() for p in route_paths), f"Forbidden execution route found: {route_paths}"

    client = TestClient(app)
    state_json = json.dumps(client.get("/api/state").json()).lower()
    for secret_tok in ("private_key", "kalshi-access-signature", "kalshi_key_id", "begin rsa private key", "begin private key"):
        assert secret_tok not in state_json

