"""Local-only FastAPI + WebSocket Monitoring Dashboard for Defense Presentation.

DUCKDB CONCURRENCY SAFETY ARCHITECTURE:
DuckDB permits only a single read-write process handle per database file and blocks
concurrent cross-process connections when opened read-write. To guarantee the dashboard
NEVER locks, blocks, or interferes with an active ``scripts/collect_study.py`` session:
- In **Live Mode** (``mode="live"``), the dashboard runs its own lightweight read-only
  HTTP clients (``KalshiClient`` and ``PolymarketClient``) and maintains all order books
  strictly in memory, evaluating opportunities live via ``core.executability.evaluate_opportunity``.
  It opens ZERO DuckDB connections in live mode.
- In **Demo / Replay Mode** (``mode="demo"``), the dashboard loads snapshots strictly via
  ``core.snapshot_store.connect(path, read_only=True)`` (which transparently copies to a
  safe read-only snapshot if a writer lock is held) and closes the connection immediately
  after hydrating memory, then replays frames at configurable speed (1x/5x/20x/max,
  pause/resume/step) with zero internet dependency.

SECURITY GUARANTEES:
- Strictly bound to ``127.0.0.1`` (localhost) by ``scripts/run_dashboard.py``.
- ZERO credentials, API keys, private key paths, or auth headers exposed in any response.
- ZERO order-placement, order-cancellation, or live-execution endpoints or UI controls.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
from pathlib import Path
import time
from typing import Any, Optional, Sequence

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.config_loader import load_config
from core.depth import Level, kalshi_ladders, polymarket_ladders
from core.executability import (
    Classification,
    ExecutabilityParams,
    LegInput,
    OpportunityEvaluation,
    OpportunityInput,
    evaluate_opportunity,
)
from core.pair_registry import DEFAULT_OVERRIDES_PATH, RegistryThresholds, load_pair_overrides
from core.paper_trader import (
    MarketFrame,
    PaperTradingConfig,
    PaperTradingEngine,
    load_market_frames_from_duckdb,
)
from core.risk_manager import RiskLimits
from core.snapshot_store import connect
from kalshi_client.rest import KalshiClient
from polymarket_client.rest import PolymarketClient

logger = logging.getLogger("dashboard")

STATIC_DIR = Path(__file__).resolve().parent / "static"

FEE_SCENARIOS: dict[str, dict[str, Any]] = {
    "baseline": {
        "label": "Baseline (Kalshi 7% quad, Poly 0%, Gas 0¢)",
        "kalshi_taker_rate": Decimal("0.07"),
        "kalshi_multiplier": Decimal("1.0"),
        "polymarket_taker_rate": Decimal("0.0"),
        "polygon_gas_cents": Decimal("0.0"),
    },
    "lower_cost": {
        "label": "Lower-Cost / VIP (Kalshi 3.5% quad, Poly 0%, Gas 0¢)",
        "kalshi_taker_rate": Decimal("0.035"),
        "kalshi_multiplier": Decimal("1.0"),
        "polymarket_taker_rate": Decimal("0.0"),
        "polygon_gas_cents": Decimal("0.0"),
    },
    "higher_cost": {
        "label": "Higher-Cost Buffer (Kalshi 10% quad, Poly 2%, Gas 1¢)",
        "kalshi_taker_rate": Decimal("0.10"),
        "kalshi_multiplier": Decimal("1.0"),
        "polymarket_taker_rate": Decimal("0.02"),
        "polygon_gas_cents": Decimal("1.0"),
    },
}


class DashboardParamsModel(BaseModel):
    """Interactive live re-evaluation parameters controlled from the dashboard UI."""

    size_q: int = Field(default=10, ge=1, le=500)
    tau_fresh_s: float = Field(default=10.0, ge=1.0, le=300.0)
    tau_skew_s: float = Field(default=5.0, ge=0.5, le=300.0)
    min_edge_cents: float = Field(default=2.0, ge=0.0, le=50.0)
    fee_scenario: str = Field(default="baseline")
    allow_observed_ts_fallback: bool = Field(default=True)

    def to_exec_params(self) -> ExecutabilityParams:
        sc = FEE_SCENARIOS.get(self.fee_scenario, FEE_SCENARIOS["baseline"])
        return ExecutabilityParams(
            sizes=[self.size_q],
            min_edge_cents=Decimal(str(self.min_edge_cents)),
            tau_fresh_s=Decimal(str(self.tau_fresh_s)),
            tau_skew_s=Decimal(str(self.tau_skew_s)),
            clock_tolerance_s=Decimal("2.0"),
            kalshi_taker_rate=sc["kalshi_taker_rate"],
            kalshi_multiplier=sc["kalshi_multiplier"],
            polymarket_taker_rate=sc["polymarket_taker_rate"],
            polygon_gas_cents=sc["polygon_gas_cents"],
            allow_observed_timestamp_fallback=self.allow_observed_ts_fallback,
        )


class DemoControlModel(BaseModel):
    """Playback controls for offline Demo / Replay mode."""

    action: str = Field(description="pause | resume | step | reset | speed")
    speed: Optional[str] = Field(default=None, description="1x | 5x | 20x | max")


def _format_ladder(levels: Sequence[Level], limit: int = 10) -> list[dict[str, float]]:
    cum = Decimal("0")
    out: list[dict[str, float]] = []
    for price, size in list(levels)[:limit]:
        p = Decimal(str(price))
        s = Decimal(str(size))
        cum += s
        out.append({"price": float(p), "size": float(s), "cum_size": float(cum)})
    return out


def build_frame_state(
    frame: MarketFrame,
    params_model: DashboardParamsModel,
    selected_pair_id: Optional[str] = None,
) -> dict[str, Any]:
    """Pure, deterministic state builder evaluating a single ``MarketFrame`` with ``evaluate_opportunity``.

    Used identically in Live mode, Demo/Replay mode, and offline unit tests.
    """
    exec_params = params_model.to_exec_params()
    t_eval = frame.ts_utc if frame.ts_utc.tzinfo else frame.ts_utc.replace(tzinfo=timezone.utc)

    pair_ids = sorted(frame.pairs.keys())
    if not selected_pair_id or selected_pair_id not in frame.pairs:
        selected_pair_id = pair_ids[0] if pair_ids else None

    total_evals = 0
    raw_count = 0
    fee_adj_count = 0
    exec_count = 0
    reject_counts: dict[str, int] = {}
    pairs_overview: list[dict[str, Any]] = []
    freshness_rows: list[dict[str, Any]] = []
    active_candidates: list[dict[str, Any]] = []
    inspector: Optional[dict[str, Any]] = None

    for pid in pair_ids:
        pdata = frame.pairs[pid]
        k = pdata.get("kalshi")
        p = pdata.get("polymarket")
        if not k or not p:
            continue

        k_ya = k.get("yes_ask_ladder", [])
        k_na = k.get("no_ask_ladder", [])
        k_yb = k.get("yes_bid_ladder", [])
        k_nb = k.get("no_bid_ladder", [])
        p_ya = p.get("yes_ask_ladder", [])
        p_na = p.get("no_ask_ladder", [])
        p_yb = p.get("yes_bid_ladder", [])
        p_nb = p.get("no_bid_ladder", [])

        ay_k = k_ya[0][0] if k_ya else k.get("ask_yes")
        an_k = k_na[0][0] if k_na else k.get("ask_no")
        ay_p = p_ya[0][0] if p_ya else p.get("ask_yes")
        an_p = p_na[0][0] if p_na else p.get("ask_no")

        # Evaluate both directions through shared evaluate_opportunity
        leg1_d1 = LegInput(
            snapshot_id=k.get("snapshot_id"),
            platform="kalshi",
            ticker=k.get("ticker", ""),
            best_ask=Decimal(str(ay_k)) if ay_k is not None else None,
            ask_ladder=k_ya,
            depth_truncated=bool(k.get("depth_truncated", False)),
            observed_at_utc=k.get("observed_at_utc") or t_eval,
            exchange_updated_at_utc=k.get("exchange_updated_at_utc"),
            tradable=bool(k.get("tradable", True)),
            data_source=str(k.get("data_source", "live_api")),
        )
        leg2_d1 = LegInput(
            snapshot_id=p.get("snapshot_id"),
            platform="polymarket",
            ticker=p.get("ticker", ""),
            best_ask=Decimal(str(an_p)) if an_p is not None else None,
            ask_ladder=p_na,
            depth_truncated=bool(p.get("depth_truncated", False)),
            observed_at_utc=p.get("observed_at_utc") or t_eval,
            exchange_updated_at_utc=p.get("exchange_updated_at_utc"),
            tradable=bool(p.get("tradable", True)),
            data_source=str(p.get("data_source", "live_api")),
        )
        ev1 = evaluate_opportunity(
            OpportunityInput("cross", pid, pid, "kalshi_yes_polymarket_no", leg1_d1, leg2_d1, True),
            exec_params,
            t_eval=t_eval,
            size_q=params_model.size_q,
        )

        leg1_d2 = LegInput(
            snapshot_id=p.get("snapshot_id"),
            platform="polymarket",
            ticker=p.get("ticker", ""),
            best_ask=Decimal(str(ay_p)) if ay_p is not None else None,
            ask_ladder=p_ya,
            depth_truncated=bool(p.get("depth_truncated", False)),
            observed_at_utc=p.get("observed_at_utc") or t_eval,
            exchange_updated_at_utc=p.get("exchange_updated_at_utc"),
            tradable=bool(p.get("tradable", True)),
            data_source=str(p.get("data_source", "live_api")),
        )
        leg2_d2 = LegInput(
            snapshot_id=k.get("snapshot_id"),
            platform="kalshi",
            ticker=k.get("ticker", ""),
            best_ask=Decimal(str(an_k)) if an_k is not None else None,
            ask_ladder=k_na,
            depth_truncated=bool(k.get("depth_truncated", False)),
            observed_at_utc=k.get("observed_at_utc") or t_eval,
            exchange_updated_at_utc=k.get("exchange_updated_at_utc"),
            tradable=bool(k.get("tradable", True)),
            data_source=str(k.get("data_source", "live_api")),
        )
        ev2 = evaluate_opportunity(
            OpportunityInput("cross", pid, pid, "polymarket_yes_kalshi_no", leg1_d2, leg2_d2, True),
            exec_params,
            t_eval=t_eval,
            size_q=params_model.size_q,
        )

        for ev in (ev1, ev2):
            total_evals += 1
            if ev.raw_positive:
                raw_count += 1
            if ev.fee_adjusted:
                fee_adj_count += 1
            if ev.classification == Classification.EXECUTABLE_CANDIDATE:
                exec_count += 1
                active_candidates.append(
                    {
                        "pair_id": pid,
                        "direction": ev.direction,
                        "raw_edge": float(ev.raw_edge),
                        "net_edge_vwap": float(ev.net_edge_vwap or ev.net_edge_top),
                        "size_q": params_model.size_q,
                    }
                )
            elif ev.primary_reject_reason is not None:
                rkey = ev.primary_reject_reason.value
                reject_counts[rkey] = reject_counts.get(rkey, 0) + 1

        sum_d1 = float(ay_k + an_p) if (ay_k is not None and an_p is not None) else None
        sum_d2 = float(ay_p + an_k) if (ay_p is not None and an_k is not None) else None
        best_ev = ev1 if ev1.raw_edge >= ev2.raw_edge else ev2

        age_k = float(ev1.quote_age_k) if ev1.quote_age_k is not None else None
        age_p = float(ev1.quote_age_p) if ev1.quote_age_p is not None else None
        skew_s = float(ev1.quote_skew) if ev1.quote_skew is not None else None

        freshness_rows.append(
            {
                "pair_id": pid,
                "kalshi_age_s": round(age_k, 2) if age_k is not None else None,
                "polymarket_age_s": round(age_p, 2) if age_p is not None else None,
                "quote_skew_s": round(skew_s, 2) if skew_s is not None else None,
                "fresh_ok": (age_k is not None and age_p is not None and max(age_k, age_p) <= params_model.tau_fresh_s),
                "skew_ok": (skew_s is not None and skew_s <= params_model.tau_skew_s),
                "timestamp_fallback_used": ev1.timestamp_fallback_used,
            }
        )

        pairs_overview.append(
            {
                "pair_id": pid,
                "kalshi_ticker": k.get("ticker", ""),
                "kalshi_yes_ask": float(ay_k) if ay_k is not None else None,
                "kalshi_no_ask": float(an_k) if an_k is not None else None,
                "poly_yes_ask": float(ay_p) if ay_p is not None else None,
                "poly_no_ask": float(an_p) if an_p is not None else None,
                "sum_k_yes_p_no": round(sum_d1, 3) if sum_d1 is not None else None,
                "sum_p_yes_k_no": round(sum_d2, 3) if sum_d2 is not None else None,
                "best_raw_edge": round(float(best_ev.raw_edge), 3),
                "best_net_edge_vwap": round(float(best_ev.net_edge_vwap), 3) if best_ev.net_edge_vwap is not None else None,
                "classification": best_ev.classification.value,
                "primary_reject": best_ev.primary_reject_reason.value if best_ev.primary_reject_reason else None,
            }
        )

        if pid == selected_pair_id:
            inspector = {
                "pair_id": pid,
                "kalshi_ticker": k.get("ticker", ""),
                "polymarket_condition_id": p.get("ticker", ""),
                "sum_k_yes_p_no": round(sum_d1, 3) if sum_d1 is not None else None,
                "sum_p_yes_k_no": round(sum_d2, 3) if sum_d2 is not None else None,
                "eval_k_yes_p_no": {
                    "raw_edge": round(float(ev1.raw_edge), 3),
                    "net_edge_top": round(float(ev1.net_edge_top), 3),
                    "net_edge_vwap": round(float(ev1.net_edge_vwap), 3) if ev1.net_edge_vwap is not None else None,
                    "fees_cents": float(ev1.fees_cents),
                    "classification": ev1.classification.value,
                    "primary_reject": ev1.primary_reject_reason.value if ev1.primary_reject_reason else None,
                    "all_rejects": [r.value for r in ev1.all_reject_reasons],
                },
                "eval_p_yes_k_no": {
                    "raw_edge": round(float(ev2.raw_edge), 3),
                    "net_edge_top": round(float(ev2.net_edge_top), 3),
                    "net_edge_vwap": round(float(ev2.net_edge_vwap), 3) if ev2.net_edge_vwap is not None else None,
                    "fees_cents": float(ev2.fees_cents),
                    "classification": ev2.classification.value,
                    "primary_reject": ev2.primary_reject_reason.value if ev2.primary_reject_reason else None,
                    "all_rejects": [r.value for r in ev2.all_reject_reasons],
                },
                "kalshi_book": {
                    "yes_ask": _format_ladder(k_ya),
                    "yes_bid": _format_ladder(k_yb),
                    "no_ask": _format_ladder(k_na),
                    "no_bid": _format_ladder(k_nb),
                },
                "polymarket_book": {
                    "yes_ask": _format_ladder(p_ya),
                    "yes_bid": _format_ladder(p_yb),
                    "no_ask": _format_ladder(p_na),
                    "no_bid": _format_ladder(p_nb),
                },
            }

    return {
        "frame_ts_utc": t_eval.isoformat(),
        "selected_pair_id": selected_pair_id,
        "pair_ids": pair_ids,
        "scenario": {
            **params_model.model_dump(),
            "fee_scenario_label": FEE_SCENARIOS.get(params_model.fee_scenario, FEE_SCENARIOS["baseline"])["label"],
        },
        "funnel": {
            "total_evaluations": total_evals,
            "raw_opportunities": raw_count,
            "fee_adjusted_opportunities": fee_adj_count,
            "executable_candidates": exec_count,
            "reject_reasons": reject_counts,
        },
        "pairs_overview": pairs_overview,
        "inspector": inspector,
        "freshness": freshness_rows,
        "active_candidates": active_candidates,
    }


class DashboardController:
    """Manages Live or Demo/Replay feeds, Episode Tracking, Data Health, and Paper-Trading state."""

    SPEED_MAP = {"1x": 5.0, "5x": 1.0, "20x": 0.25, "max": 0.05}

    def __init__(
        self,
        mode: str = "demo",
        demo_db_path: Optional[str] = None,
        kalshi_is_sandbox: bool = False,
        poll_interval_s: float = 5.0,
        preloaded_frames: Optional[list[MarketFrame]] = None,
    ) -> None:
        self.mode = mode  # "live" or "demo"
        self.demo_db_path = demo_db_path
        self.kalshi_is_sandbox = kalshi_is_sandbox
        self.poll_interval_s = poll_interval_s

        self.params = DashboardParamsModel()
        self.selected_pair_id: Optional[str] = None

        self.data_source_badge = "LIVE API" if mode == "live" else "REPLAY DEMO"
        self.kalshi_env_badge = "SANDBOX" if kalshi_is_sandbox else "PRODUCTION"

        self.frames: list[MarketFrame] = list(preloaded_frames) if preloaded_frames is not None else []
        self.frame_index: int = 0
        self.current_frame: Optional[MarketFrame] = self.frames[0] if self.frames else None
        self.paused: bool = False
        self.speed_label: str = "5x"

        # Cumulative stats, episodes, and data health
        self.started_at = time.time()
        self.cumulative_funnel = {
            "total_evaluations": 0,
            "raw_opportunities": 0,
            "fee_adjusted_opportunities": 0,
            "executable_candidates": 0,
            "reject_reasons": {},
        }
        self.active_episodes: dict[str, dict[str, Any]] = {}
        self.recent_episodes: list[dict[str, Any]] = []
        self.health = {
            "kalshi": {"status": "IDLE", "ok_fetches": 0, "error_count": 0, "last_update_utc": None, "last_latency_ms": None},
            "polymarket": {"status": "IDLE", "ok_fetches": 0, "error_count": 0, "last_update_utc": None, "last_latency_ms": None},
        }
        self.paper_summary: dict[str, Any] = {
            "simulated": True,
            "status": "READY",
            "kalshi_cash_usd": 500.0,
            "polymarket_cash_usd": 500.0,
            "total_locked_usd": 0.0,
            "unhedged_exposure_usd": 0.0,
            "hedged_net_pnl_usd": 0.0,
            "exit_delay_total_pnl_usd": 0.0,
            "kill_switch_active": False,
            "consecutive_leg_failures": 0,
            "positions_count": 0,
            "gate_reject_counts": {},
        }
        self._clients: set[WebSocket] = set()
        self._task: Optional[asyncio.Task[Any]] = None

        if self.mode == "demo" and not self.frames and self.demo_db_path:
            self._hydrate_demo_frames(self.demo_db_path)

    def _hydrate_demo_frames(self, db_path: str) -> None:
        """Read snapshots via safe read-only snapshot connection and immediately close DuckDB."""
        p = Path(db_path)
        if not p.exists():
            logger.warning("Demo DuckDB file not found: %s", db_path)
            return
        conn = connect(str(p), read_only=True)
        try:
            frames, d_src, k_env = load_market_frames_from_duckdb(conn)
            self.frames = frames
            if k_env and k_env != "unknown":
                self.kalshi_env_badge = k_env.upper()
            if frames:
                self.current_frame = frames[0]
                self.frame_index = 0
                self.health["kalshi"]["status"] = "REPLAY_READY"
                self.health["polymarket"]["status"] = "REPLAY_READY"
                self._refresh_paper_summary_on_frames(frames[: min(len(frames), 200)])
        finally:
            conn.close()

    def _refresh_paper_summary_on_frames(self, frames: Sequence[MarketFrame]) -> None:
        if not frames:
            return
        cfg = PaperTradingConfig(
            leg_policy="thinner_book_first",
            size_q=self.params.size_q,
            leg1_latency_s=0.0,
            leg2_latency_s=5.0,
            unwind_delay_s=5.0,
            exec_params=self.params.to_exec_params(),
            risk_limits=RiskLimits(max_per_leg_timing_skew_s=Decimal(str(self.params.tau_skew_s))),
            mode="replay" if self.mode == "demo" else "forward",
            data_source="live_api",
            kalshi_env=self.kalshi_env_badge.lower(),
            trigger_on_level="executable",
        )
        eng = PaperTradingEngine(cfg)
        summary = eng.run_replay(frames)
        rm = summary["risk_manager"]
        pnl = summary["pnl_by_unwind_policy_usd"]
        self.paper_summary = {
            "simulated": True,
            "status": "ACTIVE_SIMULATION",
            "kalshi_cash_usd": rm["kalshi_cash_usd"],
            "polymarket_cash_usd": rm["polymarket_cash_usd"],
            "total_locked_usd": rm["total_locked_usd"],
            "capital_utilization_pct": rm["capital_utilization_pct"],
            "unhedged_exposure_usd": summary["unhedged_exposure"]["total_unhedged_notional_usd"],
            "hedged_net_pnl_usd": pnl["hedged_legs_net_pnl_usd"],
            "exit_delay_total_pnl_usd": pnl["exit_at_best_bid_after_delay_total_pnl_usd"],
            "kill_switch_active": rm["kill_switch_active"],
            "consecutive_leg_failures": rm["consecutive_leg_failures"],
            "positions_count": len(eng.positions),
            "leg_failure_rate_pct": summary["execution_stats"]["leg_failure_rate_pct"],
            "gate_reject_counts": rm["gate_reject_counts"],
        }

    def _update_episodes_and_funnel(self, state: dict[str, Any]) -> None:
        f = state["funnel"]
        self.cumulative_funnel["total_evaluations"] += f["total_evaluations"]
        self.cumulative_funnel["raw_opportunities"] += f["raw_opportunities"]
        self.cumulative_funnel["fee_adjusted_opportunities"] += f["fee_adjusted_opportunities"]
        self.cumulative_funnel["executable_candidates"] += f["executable_candidates"]
        for k_r, cnt in f["reject_reasons"].items():
            self.cumulative_funnel["reject_reasons"][k_r] = self.cumulative_funnel["reject_reasons"].get(k_r, 0) + cnt

        ts_iso = state["frame_ts_utc"]
        ts_dt = datetime.fromisoformat(ts_iso)
        active_now: set[str] = set()
        for cand in state["active_candidates"]:
            key = f"{cand['pair_id']}:{cand['direction']}"
            active_now.add(key)
            if key in self.active_episodes:
                ep = self.active_episodes[key]
                ep["last_seen_utc"] = ts_iso
                ep["duration_s"] = round((ts_dt - datetime.fromisoformat(ep["start_utc"])).total_seconds(), 1)
                ep["peak_edge_cents"] = max(ep["peak_edge_cents"], round(cand["net_edge_vwap"], 3))
                ep["observations"] += 1
                ep["survived_5s"] = ep["duration_s"] >= 5.0
            else:
                self.active_episodes[key] = {
                    "key": key,
                    "pair_id": cand["pair_id"],
                    "direction": cand["direction"],
                    "start_utc": ts_iso,
                    "last_seen_utc": ts_iso,
                    "duration_s": 0.0,
                    "peak_edge_cents": round(cand["net_edge_vwap"], 3),
                    "observations": 1,
                    "status": "ACTIVE",
                    "survived_5s": False,
                }

        closed = [k for k in self.active_episodes if k not in active_now]
        for k in closed:
            ep = self.active_episodes.pop(k)
            ep["status"] = "CLOSED"
            ep["duration_s"] = round((ts_dt - datetime.fromisoformat(ep["start_utc"])).total_seconds(), 1)
            ep["survived_5s"] = ep["duration_s"] >= 5.0
            self.recent_episodes.insert(0, ep)
            self.recent_episodes = self.recent_episodes[:30]

    def get_full_state(self) -> dict[str, Any]:
        """Build complete JSON state snapshot (strictly zero credentials)."""
        uptime_s = round(time.time() - self.started_at, 1)
        frame_state = (
            build_frame_state(self.current_frame, self.params, self.selected_pair_id)
            if self.current_frame is not None
            else {
                "frame_ts_utc": None,
                "selected_pair_id": None,
                "pair_ids": [],
                "scenario": {
                    **self.params.model_dump(),
                    "fee_scenario_label": FEE_SCENARIOS.get(self.params.fee_scenario, FEE_SCENARIOS["baseline"])["label"],
                },
                "funnel": {
                    "total_evaluations": 0,
                    "raw_opportunities": 0,
                    "fee_adjusted_opportunities": 0,
                    "executable_candidates": 0,
                    "reject_reasons": {},
                },
                "pairs_overview": [],
                "inspector": None,
                "freshness": [],
                "active_candidates": [],
            }
        )
        return {
            "meta": {
                "mode": self.mode,
                "data_source_badge": self.data_source_badge,
                "kalshi_env_badge": self.kalshi_env_badge,
                "read_only_notice": "READ-ONLY MONITOR — ZERO LIVE ORDER EXECUTION",
                "uptime_seconds": uptime_s,
                "demo_playback": {
                    "frame_index": self.frame_index,
                    "total_frames": len(self.frames),
                    "paused": self.paused,
                    "speed": self.speed_label,
                },
            },
            "frame": frame_state,
            "cumulative_funnel": self.cumulative_funnel,
            "episodes": {
                "active": list(self.active_episodes.values()),
                "recent": self.recent_episodes[:15],
            },
            "health": self.health,
            "paper_trading": self.paper_summary,
        }

    def step_demo_frame(self) -> dict[str, Any]:
        """Advance one frame in Demo/Replay mode and return updated state."""
        if not self.frames:
            return self.get_full_state()
        self.current_frame = self.frames[self.frame_index]
        self.health["kalshi"]["status"] = "OK_REPLAY"
        self.health["kalshi"]["ok_fetches"] += 1
        self.health["kalshi"]["last_update_utc"] = self.current_frame.ts_utc.isoformat()
        self.health["polymarket"]["status"] = "OK_REPLAY"
        self.health["polymarket"]["ok_fetches"] += 1
        self.health["polymarket"]["last_update_utc"] = self.current_frame.ts_utc.isoformat()

        frame_state = build_frame_state(self.current_frame, self.params, self.selected_pair_id)
        self._update_episodes_and_funnel(frame_state)
        self.frame_index = (self.frame_index + 1) % len(self.frames)
        return self.get_full_state()

    def reset_demo(self) -> dict[str, Any]:
        self.frame_index = 0
        self.active_episodes.clear()
        self.recent_episodes.clear()
        self.cumulative_funnel = {
            "total_evaluations": 0,
            "raw_opportunities": 0,
            "fee_adjusted_opportunities": 0,
            "executable_candidates": 0,
            "reject_reasons": {},
        }
        if self.frames:
            self.current_frame = self.frames[0]
        return self.get_full_state()

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self._clients:
            return
        msg = json.dumps(payload, default=str)
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def _run_demo_loop(self) -> None:
        while True:
            if not self.paused and self.frames:
                state = self.step_demo_frame()
                await self.broadcast(state)
            delay = self.SPEED_MAP.get(self.speed_label, 1.0)
            await asyncio.sleep(delay)

    async def _run_live_loop(self) -> None:
        cfg = load_config()
        pairs = load_pair_overrides(
            DEFAULT_OVERRIDES_PATH,
            include_excluded=False,
            thresholds=RegistryThresholds.from_config(cfg),
        )
        k_tickers = [p.kalshi_ticker for p in pairs]
        p_tokens = [t for p in pairs for t in (p.polymarket_yes_token_id, p.polymarket_no_token_id) if t]

        k_client = KalshiClient.from_config(cfg, is_sandbox=self.kalshi_is_sandbox)
        p_client = PolymarketClient.from_config(cfg)
        live_history: list[MarketFrame] = []

        async with k_client, p_client:
            while True:
                t0 = time.time()
                now_utc = datetime.now(timezone.utc)
                k_books: dict[str, Any] = {}
                p_books: dict[str, Any] = {}

                tk0 = time.time()
                try:
                    k_books = await k_client.get_orderbooks(k_tickers)
                    self.health["kalshi"]["status"] = "CONNECTED"
                    self.health["kalshi"]["ok_fetches"] += 1
                    self.health["kalshi"]["last_update_utc"] = now_utc.isoformat()
                    self.health["kalshi"]["last_latency_ms"] = round((time.time() - tk0) * 1000.0, 1)
                except Exception:
                    self.health["kalshi"]["status"] = "ERROR"
                    self.health["kalshi"]["error_count"] += 1

                tp0 = time.time()
                try:
                    p_books = await p_client.get_orderbooks(p_tokens)
                    self.health["polymarket"]["status"] = "CONNECTED"
                    self.health["polymarket"]["ok_fetches"] += 1
                    self.health["polymarket"]["last_update_utc"] = now_utc.isoformat()
                    self.health["polymarket"]["last_latency_ms"] = round((time.time() - tp0) * 1000.0, 1)
                except Exception:
                    self.health["polymarket"]["status"] = "ERROR"
                    self.health["polymarket"]["error_count"] += 1

                pair_dict: dict[str, dict[str, Any]] = {}
                for p in pairs:
                    kb = k_books.get(p.kalshi_ticker)
                    py = p_books.get(p.polymarket_yes_token_id)
                    pn = p_books.get(p.polymarket_no_token_id) if p.polymarket_no_token_id else None
                    if not kb or not py:
                        continue
                    kl = kalshi_ladders(kb)
                    pl = polymarket_ladders(py, pn)
                    pair_dict[p.pair_id] = {
                        "kalshi": {
                            "snapshot_id": None,
                            "ticker": p.kalshi_ticker,
                            "ask_yes": kl.yes_ask[0][0] if kl.yes_ask else None,
                            "ask_no": kl.no_ask[0][0] if kl.no_ask else None,
                            "yes_ask_ladder": kl.yes_ask[:10],
                            "no_ask_ladder": kl.no_ask[:10],
                            "yes_bid_ladder": kl.yes_bid[:10],
                            "no_bid_ladder": kl.no_bid[:10],
                            "observed_at_utc": now_utc,
                            "exchange_updated_at_utc": kl.exchange_updated_at,
                            "tradable": True,
                            "data_source": "live_api",
                            "depth_truncated": len(kl.yes_ask) > 10 or len(kl.no_ask) > 10,
                        },
                        "polymarket": {
                            "snapshot_id": None,
                            "ticker": p.polymarket_condition_id,
                            "ask_yes": pl.yes_ask[0][0] if pl.yes_ask else None,
                            "ask_no": pl.no_ask[0][0] if pl.no_ask else None,
                            "yes_ask_ladder": pl.yes_ask[:10],
                            "no_ask_ladder": pl.no_ask[:10],
                            "yes_bid_ladder": pl.yes_bid[:10],
                            "no_bid_ladder": pl.no_bid[:10],
                            "observed_at_utc": now_utc,
                            "exchange_updated_at_utc": pl.exchange_updated_at,
                            "tradable": True,
                            "data_source": "live_api",
                            "depth_truncated": len(pl.yes_ask) > 10 or len(pl.no_ask) > 10,
                        },
                    }

                if pair_dict:
                    frame = MarketFrame(ts_utc=now_utc, pairs=pair_dict)
                    self.current_frame = frame
                    live_history.append(frame)
                    live_history = live_history[-60:]
                    fstate = build_frame_state(frame, self.params, self.selected_pair_id)
                    self._update_episodes_and_funnel(fstate)
                    self._refresh_paper_summary_on_frames(live_history)
                    await self.broadcast(self.get_full_state())

                sleep_s = max(0.2, self.poll_interval_s - (time.time() - t0))
                await asyncio.sleep(sleep_s)

    def start_background(self) -> None:
        if self._task is None or self._task.done():
            coro = self._run_live_loop() if self.mode == "live" else self._run_demo_loop()
            self._task = asyncio.create_task(coro)

    async def stop_background(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


def create_app(controller: Optional[DashboardController] = None, start_loop: bool = True) -> FastAPI:
    """Create the read-only FastAPI monitoring application (zero order endpoints)."""
    ctrl = controller or DashboardController(mode="demo")
    app = FastAPI(
        title="Kalshi-Polymarket Arbitrage Research Monitor (Read-Only)",
        description="Localhost-only presentation & empirical monitoring dashboard. Zero live order execution.",
        version="1.0.0",
    )
    app.state.controller = ctrl

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.on_event("startup")
    async def _on_startup() -> None:
        if start_loop:
            ctrl.start_background()

    @app.on_event("shutdown")
    async def _on_shutdown() -> None:
        await ctrl.stop_background()

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/state")
    async def get_state(pair_id: Optional[str] = None) -> JSONResponse:
        if pair_id:
            ctrl.selected_pair_id = pair_id
        return JSONResponse(ctrl.get_full_state())

    @app.post("/api/params")
    async def update_params(body: DashboardParamsModel) -> JSONResponse:
        if body.fee_scenario not in FEE_SCENARIOS:
            raise HTTPException(status_code=400, detail=f"Unknown fee_scenario: {body.fee_scenario}")
        ctrl.params = body
        if ctrl.frames:
            ctrl._refresh_paper_summary_on_frames(ctrl.frames[: min(len(ctrl.frames), 200)])
        state = ctrl.get_full_state()
        await ctrl.broadcast(state)
        return JSONResponse(state)

    @app.post("/api/select-pair")
    async def select_pair(payload: dict[str, str]) -> JSONResponse:
        pid = payload.get("pair_id")
        if pid:
            ctrl.selected_pair_id = pid
        state = ctrl.get_full_state()
        await ctrl.broadcast(state)
        return JSONResponse(state)

    @app.post("/api/demo/control")
    async def demo_control(body: DemoControlModel) -> JSONResponse:
        if body.action == "pause":
            ctrl.paused = True
        elif body.action == "resume":
            ctrl.paused = False
        elif body.action == "step":
            ctrl.paused = True
            state = ctrl.step_demo_frame()
            await ctrl.broadcast(state)
            return JSONResponse(state)
        elif body.action == "reset":
            state = ctrl.reset_demo()
            await ctrl.broadcast(state)
            return JSONResponse(state)
        elif body.action == "speed" and body.speed in DashboardController.SPEED_MAP:
            ctrl.speed_label = body.speed
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported demo action: {body.action}")

        state = ctrl.get_full_state()
        await ctrl.broadcast(state)
        return JSONResponse(state)

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        ctrl._clients.add(ws)
        try:
            await ws.send_text(json.dumps(ctrl.get_full_state(), default=str))
            while True:
                _ = await ws.receive_text()
        except WebSocketDisconnect:
            ctrl._clients.discard(ws)
        except Exception:
            ctrl._clients.discard(ws)

    return app

