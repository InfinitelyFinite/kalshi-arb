"""Depth-aware forward and replay paper-trading engine with zero lookahead.

Uses the exact same ``evaluate_opportunity`` logic, Kalshi/Polymarket quadratic fee
formulas, and Polygon gas parameters as the research engine (`core/executability.py`),
while modeling:
- Configurable leg-submission policies (`thinner_book_first`, `kalshi_first`,
  `polymarket_first`, `concurrent`).
- Strictly zero-lookahead order fills against observed future order books at
  ``t_submit + latency_s`` walking ``orderbook_levels`` with partial fills.
- Leg-execution risk, unhedged exposure tracking, and dual unwind valuations:
  ``hold_to_settlement`` vs. ``exit_at_best_bid_after_delay``.
- Per-platform capital constraints (Kalshi USD, Polymarket USDC) and multi-year
  capital lockup until expected contract settlement (e.g., November 2028), computing
  simulated nominal and annualized returns.
- Explicit pre-trade risk gates via ``RiskManager.check_order(...)``.
- Isolated, idempotent DuckDB persistence in dedicated ``paper_*`` tables (never
  touching ``research_snapshots`` or research opportunity tables).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
import random
from typing import Any, Optional, Sequence

import duckdb

from core.depth import Level, clean_levels
from core.executability import (
    Classification,
    ExecutabilityParams,
    LegInput,
    OpportunityEvaluation,
    OpportunityInput,
    compute_leg_fee,
    evaluate_opportunity,
)
from core.risk_manager import RiskLimits, RiskManager, RiskOrderRequest

CENTS_100 = Decimal("100")
VALID_LEG_POLICIES = ("thinner_book_first", "kalshi_first", "polymarket_first", "concurrent")


@dataclass(frozen=True)
class PaperTradingConfig:
    """Configuration for a deterministic paper-trading simulation run."""

    leg_policy: str = "thinner_book_first"
    size_q: int = 10
    leg1_latency_s: float = 0.0
    leg2_latency_s: float = 5.0
    unwind_delay_s: float = 5.0
    max_price_slippage_cents: Decimal = Decimal("0.5")
    kalshi_starting_cash_usd: Decimal = Decimal("500.00")
    polymarket_starting_cash_usd: Decimal = Decimal("500.00")
    exec_params: ExecutabilityParams = field(default_factory=ExecutabilityParams)
    risk_limits: RiskLimits = field(default_factory=RiskLimits)
    seed: int = 42
    mode: str = "replay"  # "replay" or "forward"
    data_source: str = "live_api"
    kalshi_env: str = "production"
    # Optional cooldown (seconds) per pair+direction to avoid firing on every 5s tick of same book
    pair_cooldown_s: float = 5.0
    risk_free_annual_rate: float = 0.045
    # Allow triggering on fee-adjusted/raw signals in stress tests when baseline executable == 0
    trigger_on_level: str = "executable"  # "executable" | "fee_adjusted" | "raw"
    param_set_id: Optional[str] = None

    def resolved_param_set_id(self) -> str:
        if self.param_set_id:
            return self.param_set_id
        payload = {
            "leg_policy": self.leg_policy,
            "size_q": self.size_q,
            "leg1_latency_s": self.leg1_latency_s,
            "leg2_latency_s": self.leg2_latency_s,
            "unwind_delay_s": self.unwind_delay_s,
            "max_price_slippage_cents": str(self.max_price_slippage_cents),
            "kalshi_starting_cash_usd": str(self.kalshi_starting_cash_usd),
            "polymarket_starting_cash_usd": str(self.polymarket_starting_cash_usd),
            "min_edge_cents": str(self.exec_params.min_edge_cents),
            "tau_fresh_s": str(self.exec_params.tau_fresh_s),
            "tau_skew_s": str(self.exec_params.tau_skew_s),
            "kalshi_taker_rate": str(self.exec_params.kalshi_taker_rate),
            "polymarket_taker_rate": str(self.exec_params.polymarket_taker_rate),
            "polygon_gas_cents": str(self.exec_params.polygon_gas_cents),
            "allow_ts_fallback": self.exec_params.allow_observed_timestamp_fallback,
            "seed": self.seed,
            "mode": self.mode,
            "data_source": self.data_source,
            "kalshi_env": self.kalshi_env,
            "trigger_on_level": self.trigger_on_level,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        return f"pt_{self.leg_policy}_{self.trigger_on_level}_q{self.size_q}_{digest}"


@dataclass
class MarketFrame:
    """One synchronized timestamp slice across all verified pairs (zero-lookahead unit)."""

    ts_utc: datetime
    pairs: dict[str, dict[str, Any]]  # pair_id -> {"kalshi": {...}, "polymarket": {...}, "settlement_utc": datetime}


@dataclass
class SimulatedFill:
    """Result of walking an order book ladder up to a limit price."""

    filled_qty: Decimal
    vwap_cents: Optional[Decimal]
    levels_consumed: int
    fee_cents: Decimal
    gas_cents: Decimal
    cost_usd: Decimal


def _to_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def simulate_buy_fill(
    ask_ladder: Sequence[Level],
    want_qty: Decimal,
    limit_price_cents: Optional[Decimal],
    platform: str,
    exec_params: ExecutabilityParams,
    include_gas: bool = False,
) -> SimulatedFill:
    """Walk an ask ladder (lowest ask first) with optional IOC limit price; allows partial fills."""
    cleaned = clean_levels(ask_ladder, ascending=True)
    remaining = Decimal(str(want_qty))
    filled = Decimal("0")
    cost_cents = Decimal("0")
    levels_used = 0

    for price, size in cleaned:
        if limit_price_cents is not None and price > limit_price_cents:
            break
        if remaining <= 0:
            break
        take = size if size < remaining else remaining
        cost_cents += take * price
        filled += take
        remaining -= take
        levels_used += 1

    if filled <= 0:
        return SimulatedFill(
            filled_qty=Decimal("0"),
            vwap_cents=None,
            levels_consumed=0,
            fee_cents=Decimal("0"),
            gas_cents=Decimal("0"),
            cost_usd=Decimal("0"),
        )

    vwap = cost_cents / filled
    fee_cents = compute_leg_fee(platform, vwap, filled, exec_params)
    gas_cents = exec_params.polygon_gas_cents if (include_gas and platform.lower() == "polymarket") else Decimal("0")
    cost_usd = (cost_cents + fee_cents + gas_cents) / CENTS_100
    return SimulatedFill(
        filled_qty=filled,
        vwap_cents=vwap,
        levels_consumed=levels_used,
        fee_cents=fee_cents,
        gas_cents=gas_cents,
        cost_usd=cost_usd,
    )


def simulate_sell_unwind(
    bid_ladder: Sequence[Level],
    sell_qty: Decimal,
    platform: str,
    exec_params: ExecutabilityParams,
) -> tuple[Decimal, Optional[Decimal], Decimal, Decimal]:
    """Walk a bid ladder (highest bid first) to exit an unhedged position.

    Returns: ``(exited_qty, exit_vwap_cents, exit_fee_cents, net_proceeds_usd)``.
    """
    cleaned = clean_levels(bid_ladder, ascending=False)
    remaining = Decimal(str(sell_qty))
    exited = Decimal("0")
    gross_cents = Decimal("0")

    for price, size in cleaned:
        if remaining <= 0:
            break
        take = size if size < remaining else remaining
        gross_cents += take * price
        exited += take
        remaining -= take

    if exited <= 0:
        return Decimal("0"), None, Decimal("0"), Decimal("0")

    exit_vwap = gross_cents / exited
    exit_fee = compute_leg_fee(platform, exit_vwap, exited, exec_params)
    gas = exec_params.polygon_gas_cents if platform.lower() == "polymarket" else Decimal("0")
    net_proceeds_usd = max(Decimal("0"), (gross_cents - exit_fee - gas) / CENTS_100)
    return exited, exit_vwap, exit_fee + gas, net_proceeds_usd


def compute_lockup_metrics(
    entry_utc: datetime,
    settlement_utc: datetime,
    bundle_cost_cents: Decimal,
    net_profit_cents_per_bundle: Decimal,
    risk_free_annual_rate: float = 0.045,
) -> dict[str, Any]:
    """Compute capital lockup duration and simulated nominal vs. annualized returns."""
    t_entry = _to_aware_utc(entry_utc)
    t_settle = _to_aware_utc(settlement_utc)
    lockup_days = max(1.0, (t_settle - t_entry).total_seconds() / 86400.0)
    lockup_years = lockup_days / 365.25

    if bundle_cost_cents <= 0:
        return {
            "simulated": True,
            "lockup_days": round(lockup_days, 2),
            "lockup_years": round(lockup_years, 4),
            "nominal_return_pct": 0.0,
            "annualized_return_pct": 0.0,
            "excess_vs_treasury_pct": round(-risk_free_annual_rate * 100.0, 4),
        }

    nominal_ret = float(net_profit_cents_per_bundle / bundle_cost_cents)
    if 1.0 + nominal_ret <= 0:
        ann_ret = -1.0
    else:
        ann_ret = math.pow(1.0 + nominal_ret, 1.0 / lockup_years) - 1.0

    return {
        "simulated": True,
        "lockup_days": round(lockup_days, 2),
        "lockup_years": round(lockup_years, 4),
        "nominal_return_pct": round(nominal_ret * 100.0, 4),
        "annualized_return_pct": round(ann_ret * 100.0, 4),
        "excess_vs_treasury_pct": round((ann_ret - risk_free_annual_rate) * 100.0, 4),
    }


def _choose_leg_order(
    leg_policy: str,
    leg1_desc: dict[str, Any],
    leg2_desc: dict[str, Any],
    rng: random.Random,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Order the two legs according to the configured submission policy."""
    if leg_policy not in VALID_LEG_POLICIES:
        raise ValueError(f"Invalid leg_policy {leg_policy!r}; expected one of {VALID_LEG_POLICIES}")
    if leg_policy == "kalshi_first":
        return (leg1_desc, leg2_desc) if leg1_desc["platform"] == "kalshi" else (leg2_desc, leg1_desc)
    if leg_policy == "polymarket_first":
        return (leg1_desc, leg2_desc) if leg1_desc["platform"] == "polymarket" else (leg2_desc, leg1_desc)
    if leg_policy == "thinner_book_first":
        d1 = sum(sz for _, sz in leg1_desc["ask_ladder"])
        d2 = sum(sz for _, sz in leg2_desc["ask_ladder"])
        if d1 < d2:
            return leg1_desc, leg2_desc
        if d2 < d1:
            return leg2_desc, leg1_desc
        return (leg1_desc, leg2_desc) if rng.random() < 0.5 else (leg2_desc, leg1_desc)
    # concurrent: deterministic order by platform name
    return (leg1_desc, leg2_desc) if leg1_desc["platform"] <= leg2_desc["platform"] else (leg2_desc, leg1_desc)


def _find_frame_at_or_after(frames: Sequence[MarketFrame], start_idx: int, target_ts: datetime) -> Optional[MarketFrame]:
    """Return earliest frame at index >= start_idx with ts_utc >= target_ts (strictly causal)."""
    target_utc = _to_aware_utc(target_ts)
    for idx in range(start_idx, len(frames)):
        if _to_aware_utc(frames[idx].ts_utc) >= target_utc:
            return frames[idx]
    return None


class PaperTradingEngine:
    """Deterministic depth-aware paper-trading engine with RiskManager and DuckDB isolation."""

    def __init__(self, config: PaperTradingConfig) -> None:
        if config.leg_policy not in VALID_LEG_POLICIES:
            raise ValueError(f"Unsupported leg_policy: {config.leg_policy}")
        self.config = config
        self.param_set_id = config.resolved_param_set_id()
        self.rng = random.Random(config.seed)
        self.risk_manager = RiskManager(
            limits=config.risk_limits,
            kalshi_starting_cash_usd=config.kalshi_starting_cash_usd,
            polymarket_starting_cash_usd=config.polymarket_starting_cash_usd,
        )
        self.orders: list[dict[str, Any]] = []
        self.fills: list[dict[str, Any]] = []
        self.positions: list[dict[str, Any]] = []
        self.exposure_timeseries: list[dict[str, Any]] = []
        self._last_trade_by_key: dict[tuple[str, str], datetime] = {}
        self._order_seq = 0
        self._fill_seq = 0

    def _next_order_id(self) -> str:
        self._order_seq += 1
        return f"{self.param_set_id}_ord_{self._order_seq:06d}"

    def _next_fill_id(self) -> str:
        self._fill_seq += 1
        return f"{self.param_set_id}_fill_{self._fill_seq:06d}"

    def _signal_triggers(self, ev: OpportunityEvaluation) -> bool:
        lvl = self.config.trigger_on_level
        if lvl == "executable":
            return ev.classification == Classification.EXECUTABLE_CANDIDATE
        if lvl == "fee_adjusted":
            return ev.fee_adjusted and ev.net_edge_vwap is not None and ev.net_edge_vwap > self.config.exec_params.min_edge_cents
        if lvl == "raw":
            return ev.raw_positive
        raise ValueError(f"Unknown trigger_on_level: {lvl}")

    def _build_pair_evals(
        self,
        ts_utc: datetime,
        pair_id: str,
        pair_data: dict[str, Any],
    ) -> list[tuple[OpportunityEvaluation, dict[str, Any], dict[str, Any]]]:
        """Evaluate both cross-platform directions using the shared core `evaluate_opportunity`."""
        k = pair_data["kalshi"]
        p = pair_data["polymarket"]

        k_yes_asks = k.get("yes_ask_ladder", [])
        k_no_asks = k.get("no_ask_ladder", [])
        p_yes_asks = p.get("yes_ask_ladder", [])
        p_no_asks = p.get("no_ask_ladder", [])

        k_ay = k_yes_asks[0][0] if k_yes_asks else k.get("ask_yes")
        k_an = k_no_asks[0][0] if k_no_asks else k.get("ask_no")
        p_ay = p_yes_asks[0][0] if p_yes_asks else p.get("ask_yes")
        p_an = p_no_asks[0][0] if p_no_asks else p.get("ask_no")

        results: list[tuple[OpportunityEvaluation, dict[str, Any], dict[str, Any]]] = []

        # Direction 1: Kalshi YES + Polymarket NO
        leg1_d1 = LegInput(
            snapshot_id=k.get("snapshot_id"),
            platform="kalshi",
            ticker=k.get("ticker", ""),
            best_ask=Decimal(str(k_ay)) if k_ay is not None else None,
            ask_ladder=k_yes_asks,
            depth_truncated=bool(k.get("depth_truncated", False)),
            observed_at_utc=k.get("observed_at_utc") or ts_utc,
            exchange_updated_at_utc=k.get("exchange_updated_at_utc"),
            tradable=bool(k.get("tradable", True)),
            data_source=k.get("data_source", self.config.data_source),
        )
        leg2_d1 = LegInput(
            snapshot_id=p.get("snapshot_id"),
            platform="polymarket",
            ticker=p.get("ticker", ""),
            best_ask=Decimal(str(p_an)) if p_an is not None else None,
            ask_ladder=p_no_asks,
            depth_truncated=bool(p.get("depth_truncated", False)),
            observed_at_utc=p.get("observed_at_utc") or ts_utc,
            exchange_updated_at_utc=p.get("exchange_updated_at_utc"),
            tradable=bool(p.get("tradable", True)),
            data_source=p.get("data_source", self.config.data_source),
        )
        opp1 = OpportunityInput(
            kind="cross",
            pair_id=pair_id,
            ticker=pair_id,
            direction="kalshi_yes_polymarket_no",
            leg1=leg1_d1,
            leg2=leg2_d1,
            pair_verified=True,
        )
        ev1 = evaluate_opportunity(opp1, self.config.exec_params, t_eval=ts_utc, size_q=self.config.size_q)
        results.append(
            (
                ev1,
                {
                    "platform": "kalshi",
                    "ticker": leg1_d1.ticker,
                    "side": "yes",
                    "ask_key": "yes_ask_ladder",
                    "bid_key": "yes_bid_ladder",
                    "ask_ladder": k_yes_asks,
                    "bid_ladder": k.get("yes_bid_ladder", []),
                    "best_ask": leg1_d1.best_ask,
                },
                {
                    "platform": "polymarket",
                    "ticker": leg2_d1.ticker,
                    "side": "no",
                    "ask_key": "no_ask_ladder",
                    "bid_key": "no_bid_ladder",
                    "ask_ladder": p_no_asks,
                    "bid_ladder": p.get("no_bid_ladder", []),
                    "best_ask": leg2_d1.best_ask,
                },
            )
        )

        # Direction 2: Polymarket YES + Kalshi NO
        leg1_d2 = LegInput(
            snapshot_id=p.get("snapshot_id"),
            platform="polymarket",
            ticker=p.get("ticker", ""),
            best_ask=Decimal(str(p_ay)) if p_ay is not None else None,
            ask_ladder=p_yes_asks,
            depth_truncated=bool(p.get("depth_truncated", False)),
            observed_at_utc=p.get("observed_at_utc") or ts_utc,
            exchange_updated_at_utc=p.get("exchange_updated_at_utc"),
            tradable=bool(p.get("tradable", True)),
            data_source=p.get("data_source", self.config.data_source),
        )
        leg2_d2 = LegInput(
            snapshot_id=k.get("snapshot_id"),
            platform="kalshi",
            ticker=k.get("ticker", ""),
            best_ask=Decimal(str(k_an)) if k_an is not None else None,
            ask_ladder=k_no_asks,
            depth_truncated=bool(k.get("depth_truncated", False)),
            observed_at_utc=k.get("observed_at_utc") or ts_utc,
            exchange_updated_at_utc=k.get("exchange_updated_at_utc"),
            tradable=bool(k.get("tradable", True)),
            data_source=k.get("data_source", self.config.data_source),
        )
        opp2 = OpportunityInput(
            kind="cross",
            pair_id=pair_id,
            ticker=pair_id,
            direction="polymarket_yes_kalshi_no",
            leg1=leg1_d2,
            leg2=leg2_d2,
            pair_verified=True,
        )
        ev2 = evaluate_opportunity(opp2, self.config.exec_params, t_eval=ts_utc, size_q=self.config.size_q)
        results.append(
            (
                ev2,
                {
                    "platform": "polymarket",
                    "ticker": leg1_d2.ticker,
                    "side": "yes",
                    "ask_key": "yes_ask_ladder",
                    "bid_key": "yes_bid_ladder",
                    "ask_ladder": p_yes_asks,
                    "bid_ladder": p.get("yes_bid_ladder", []),
                    "best_ask": leg1_d2.best_ask,
                },
                {
                    "platform": "kalshi",
                    "ticker": leg2_d2.ticker,
                    "side": "no",
                    "ask_key": "no_ask_ladder",
                    "bid_key": "no_bid_ladder",
                    "ask_ladder": k_no_asks,
                    "bid_ladder": k.get("no_bid_ladder", []),
                    "best_ask": leg2_d2.best_ask,
                },
            )
        )
        return results

    def run_replay(self, frames: Sequence[MarketFrame]) -> dict[str, Any]:
        """Run deterministic zero-lookahead replay over chronologically ordered ``MarketFrame``s."""
        ordered = sorted(frames, key=lambda f: _to_aware_utc(f.ts_utc))
        total_evals = 0
        signals_triggered = 0
        risk_allowed_count = 0
        risk_rejected_count = 0

        for idx, frame in enumerate(ordered):
            t_dec = _to_aware_utc(frame.ts_utc)

            for pair_id in sorted(frame.pairs.keys()):
                pair_data = frame.pairs[pair_id]
                if "kalshi" not in pair_data or "polymarket" not in pair_data:
                    continue

                settlement_utc = _to_aware_utc(
                    pair_data.get("settlement_utc") or datetime(2028, 11, 7, 12, 0, tzinfo=timezone.utc)
                )

                for ev, leg_a, leg_b in self._build_pair_evals(t_dec, pair_id, pair_data):
                    total_evals += 1
                    if not self._signal_triggers(ev):
                        continue

                    # Cooldown check per pair+direction
                    cd_key = (pair_id, ev.direction)
                    last_t = self._last_trade_by_key.get(cd_key)
                    if last_t is not None and (t_dec - last_t).total_seconds() < self.config.pair_cooldown_s:
                        continue

                    signals_triggered += 1
                    first_leg, second_leg = _choose_leg_order(self.config.leg_policy, leg_a, leg_b, self.rng)

                    # Pre-trade cost estimate from decision-time books ONLY (zero lookahead!)
                    q_dec = Decimal(self.config.size_q)
                    est_k_ask = leg_a["best_ask"] if leg_a["platform"] == "kalshi" else leg_b["best_ask"]
                    est_p_ask = leg_a["best_ask"] if leg_a["platform"] == "polymarket" else leg_b["best_ask"]
                    if est_k_ask is None or est_p_ask is None:
                        continue
                    est_k_fee = compute_leg_fee("kalshi", est_k_ask, q_dec, self.config.exec_params)
                    est_p_fee = compute_leg_fee("polymarket", est_p_ask, q_dec, self.config.exec_params)
                    est_k_usd = (est_k_ask * q_dec + est_k_fee) / CENTS_100
                    est_p_usd = (est_p_ask * q_dec + est_p_fee + self.config.exec_params.polygon_gas_cents) / CENTS_100

                    risk_req = RiskOrderRequest(
                        pair_id=pair_id,
                        direction=ev.direction,
                        size_q=self.config.size_q,
                        kalshi_cost_usd=est_k_usd,
                        polymarket_cost_usd=est_p_usd,
                        quote_skew_s=ev.quote_skew,
                        timestamp_utc=t_dec,
                    )
                    allowed, reason, details = self.risk_manager.check_order(risk_req)

                    order_id = self._next_order_id()
                    order_rec: dict[str, Any] = {
                        "order_id": order_id,
                        "param_set_id": self.param_set_id,
                        "mode": self.config.mode,
                        "data_source": self.config.data_source,
                        "kalshi_env": self.config.kalshi_env,
                        "decision_ts_utc": t_dec.isoformat(),
                        "pair_id": pair_id,
                        "direction": ev.direction,
                        "leg_policy": self.config.leg_policy,
                        "requested_qty": self.config.size_q,
                        "decision_raw_edge_cents": float(ev.raw_edge),
                        "decision_net_edge_vwap_cents": float(ev.net_edge_vwap) if ev.net_edge_vwap is not None else None,
                        "decision_classification": ev.classification.value,
                        "risk_allowed": allowed,
                        "risk_reason": reason,
                        "first_leg_platform": first_leg["platform"],
                        "second_leg_platform": second_leg["platform"],
                        "status": "REJECTED_BY_RISK" if not allowed else "SUBMITTED",
                    }
                    self.orders.append(order_rec)

                    if not allowed:
                        risk_rejected_count += 1
                        continue

                    risk_allowed_count += 1
                    self._last_trade_by_key[cd_key] = t_dec

                    # --- Execute Leg 1 against observed book at t_decision + leg1_latency_s ---
                    t_leg1_target = t_dec + timedelta(seconds=self.config.leg1_latency_s)
                    f1 = _find_frame_at_or_after(ordered, idx, t_leg1_target)
                    l1_ladder = (
                        f1.pairs.get(pair_id, {}).get(first_leg["platform"], {}).get(first_leg["ask_key"], [])
                        if f1 is not None
                        else []
                    )
                    l1_limit = (
                        first_leg["best_ask"] + self.config.max_price_slippage_cents
                        if first_leg["best_ask"] is not None
                        else None
                    )
                    fill1 = simulate_buy_fill(
                        l1_ladder,
                        q_dec,
                        l1_limit,
                        first_leg["platform"],
                        self.config.exec_params,
                        include_gas=True,
                    )
                    t_leg1_exec = _to_aware_utc(f1.ts_utc) if f1 is not None else t_leg1_target

                    self.fills.append(
                        {
                            "fill_id": self._next_fill_id(),
                            "order_id": order_id,
                            "param_set_id": self.param_set_id,
                            "mode": self.config.mode,
                            "data_source": self.config.data_source,
                            "kalshi_env": self.config.kalshi_env,
                            "pair_id": pair_id,
                            "leg_num": 1,
                            "platform": first_leg["platform"],
                            "side": first_leg["side"],
                            "exec_ts_utc": t_leg1_exec.isoformat(),
                            "requested_qty": float(q_dec),
                            "filled_qty": float(fill1.filled_qty),
                            "vwap_cents": float(fill1.vwap_cents) if fill1.vwap_cents is not None else None,
                            "fee_cents": float(fill1.fee_cents),
                            "gas_cents": float(fill1.gas_cents),
                            "cost_usd": float(fill1.cost_usd),
                            "levels_consumed": fill1.levels_consumed,
                        }
                    )

                    # --- Execute Leg 2 against observed book at causal execution timestamp ---
                    if self.config.leg_policy == "concurrent":
                        t_leg2_target = t_dec + timedelta(seconds=self.config.leg2_latency_s)
                        submit_leg2 = True
                        leg2_want = q_dec
                    else:
                        t_leg2_target = t_leg1_exec + timedelta(seconds=self.config.leg2_latency_s)
                        submit_leg2 = fill1.filled_qty > 0
                        leg2_want = fill1.filled_qty

                    if submit_leg2 and leg2_want > 0:
                        f2 = _find_frame_at_or_after(ordered, idx, t_leg2_target)
                        l2_ladder = (
                            f2.pairs.get(pair_id, {}).get(second_leg["platform"], {}).get(second_leg["ask_key"], [])
                            if f2 is not None
                            else []
                        )
                        l2_limit = (
                            second_leg["best_ask"] + self.config.max_price_slippage_cents
                            if second_leg["best_ask"] is not None
                            else None
                        )
                        fill2 = simulate_buy_fill(
                            l2_ladder,
                            leg2_want,
                            l2_limit,
                            second_leg["platform"],
                            self.config.exec_params,
                            include_gas=True,
                        )
                        t_leg2_exec = _to_aware_utc(f2.ts_utc) if f2 is not None else t_leg2_target
                    else:
                        fill2 = SimulatedFill(Decimal("0"), None, 0, Decimal("0"), Decimal("0"), Decimal("0"))
                        t_leg2_exec = t_leg2_target

                    self.fills.append(
                        {
                            "fill_id": self._next_fill_id(),
                            "order_id": order_id,
                            "param_set_id": self.param_set_id,
                            "mode": self.config.mode,
                            "data_source": self.config.data_source,
                            "kalshi_env": self.config.kalshi_env,
                            "pair_id": pair_id,
                            "leg_num": 2,
                            "platform": second_leg["platform"],
                            "side": second_leg["side"],
                            "exec_ts_utc": t_leg2_exec.isoformat(),
                            "requested_qty": float(leg2_want),
                            "filled_qty": float(fill2.filled_qty),
                            "vwap_cents": float(fill2.vwap_cents) if fill2.vwap_cents is not None else None,
                            "fee_cents": float(fill2.fee_cents),
                            "gas_cents": float(fill2.gas_cents),
                            "cost_usd": float(fill2.cost_usd),
                            "levels_consumed": fill2.levels_consumed,
                        }
                    )

                    # --- Reconcile Hedged vs. Unhedged Exposure & Unwind Scenarios ---
                    hedged_qty = min(fill1.filled_qty, fill2.filled_qty)
                    unhedged_qty = abs(fill1.filled_qty - fill2.filled_qty)
                    leg_failed = (fill1.filled_qty < q_dec) or (fill2.filled_qty < fill1.filled_qty) or (hedged_qty <= 0)

                    # Per-platform capital spent
                    k_spent = fill1.cost_usd if first_leg["platform"] == "kalshi" else fill2.cost_usd
                    p_spent = fill1.cost_usd if first_leg["platform"] == "polymarket" else fill2.cost_usd

                    # Hedged economics + settlement lockup
                    hedged_pnl_usd = Decimal("0")
                    lockup_info: dict[str, Any] = {}
                    if hedged_qty > 0 and fill1.vwap_cents is not None and fill2.vwap_cents is not None:
                        bundle_cost_cents = fill1.vwap_cents + fill2.vwap_cents
                        # Pro-rata fees on hedged portion
                        f1_hedged_fee = fill1.fee_cents * (hedged_qty / fill1.filled_qty)
                        f2_hedged_fee = fill2.fee_cents * (hedged_qty / fill2.filled_qty)
                        total_hedged_gas = fill1.gas_cents + fill2.gas_cents
                        per_bundle_cost = bundle_cost_cents + (f1_hedged_fee + f2_hedged_fee + total_hedged_gas) / hedged_qty
                        net_profit_per_bundle = CENTS_100 - per_bundle_cost
                        hedged_pnl_usd = (net_profit_per_bundle * hedged_qty) / CENTS_100
                        lockup_info = compute_lockup_metrics(
                            entry_utc=t_dec,
                            settlement_utc=settlement_utc,
                            bundle_cost_cents=per_bundle_cost,
                            net_profit_cents_per_bundle=net_profit_per_bundle,
                            risk_free_annual_rate=self.config.risk_free_annual_rate,
                        )

                    # Unhedged exposure & both unwind policies
                    unhedged_platform: Optional[str] = None
                    unhedged_side: Optional[str] = None
                    unhedged_entry_vwap: Optional[Decimal] = None
                    unhedged_cost_usd = Decimal("0")
                    hold_expected_pnl_usd = Decimal("0")
                    hold_worst_case_pnl_usd = Decimal("0")
                    exit_delay_pnl_usd = Decimal("0")
                    exit_vwap_cents: Optional[Decimal] = None
                    exit_filled_qty = Decimal("0")

                    if unhedged_qty > 0:
                        over_leg = first_leg if fill1.filled_qty > fill2.filled_qty else second_leg
                        over_fill = fill1 if fill1.filled_qty > fill2.filled_qty else fill2
                        unhedged_platform = over_leg["platform"]
                        unhedged_side = over_leg["side"]
                        unhedged_entry_vwap = over_fill.vwap_cents
                        entry_fee_share = over_fill.fee_cents * (unhedged_qty / over_fill.filled_qty)
                        unhedged_cost_usd = ((unhedged_entry_vwap or Decimal("0")) * unhedged_qty + entry_fee_share) / CENTS_100

                        # Policy A: hold_to_settlement
                        # Expected mark-to-mid at entry vs worst-case 0c settlement
                        best_bid_now = over_leg["bid_ladder"][0][0] if over_leg["bid_ladder"] else Decimal("0")
                        mid_now = ((unhedged_entry_vwap or Decimal("0")) + best_bid_now) / Decimal("2")
                        hold_expected_pnl_usd = ((mid_now - (unhedged_entry_vwap or Decimal("0"))) * unhedged_qty - entry_fee_share) / CENTS_100
                        hold_worst_case_pnl_usd = -unhedged_cost_usd

                        # Policy B: exit_at_best_bid_after_delay
                        t_unwind_target = t_leg2_exec + timedelta(seconds=self.config.unwind_delay_s)
                        f_unwind = _find_frame_at_or_after(ordered, idx, t_unwind_target)
                        bid_ladder_unwind = (
                            f_unwind.pairs.get(pair_id, {}).get(unhedged_platform, {}).get(over_leg["bid_key"], [])
                            if f_unwind is not None
                            else []
                        )
                        exit_filled_qty, exit_vwap_cents, exit_fee_cents, net_proceeds_usd = simulate_sell_unwind(
                            bid_ladder_unwind,
                            unhedged_qty,
                            unhedged_platform,
                            self.config.exec_params,
                        )
                        exit_delay_pnl_usd = net_proceeds_usd - unhedged_cost_usd
                        # Note: if bid book could not absorb all unhedged_qty, remainder stays unexited (valued at 0 proceeds)

                    # Reserve capital & update RiskManager state
                    self.risk_manager.reserve_capital(
                        pair_id=pair_id,
                        filled_contracts=int(hedged_qty),
                        kalshi_spent_usd=k_spent,
                        polymarket_spent_usd=p_spent,
                        unhedged_notional_usd=unhedged_cost_usd,
                    )
                    if unhedged_qty > 0 and unhedged_platform is not None:
                        # Under delayed exit simulation, track realized unwind loss toward daily loss limit
                        self.risk_manager.release_unhedged_exposure(
                            platform=unhedged_platform,
                            entry_cost_usd=unhedged_cost_usd,
                            exit_proceeds_usd=unhedged_cost_usd + exit_delay_pnl_usd,
                            realized_pnl_usd=exit_delay_pnl_usd,
                        )

                    if leg_failed:
                        order_rec["status"] = "PARTIAL_UNHEDGED" if unhedged_qty > 0 else "MISSED_BOTH_LEGS"
                        self.risk_manager.record_leg_outcome(
                            success=False,
                            pair_id=pair_id,
                            ts_utc=t_leg2_exec,
                            detail=f"filled1={fill1.filled_qty}, filled2={fill2.filled_qty}, unhedged={unhedged_qty}",
                        )
                    else:
                        order_rec["status"] = "FILLED_HEDGED"
                        self.risk_manager.record_leg_outcome(success=True, pair_id=pair_id, ts_utc=t_leg2_exec)

                    self.positions.append(
                        {
                            "order_id": order_id,
                            "param_set_id": self.param_set_id,
                            "mode": self.config.mode,
                            "data_source": self.config.data_source,
                            "kalshi_env": self.config.kalshi_env,
                            "entry_ts_utc": t_dec.isoformat(),
                            "settlement_utc": settlement_utc.isoformat(),
                            "pair_id": pair_id,
                            "direction": ev.direction,
                            "hedged_qty": float(hedged_qty),
                            "unhedged_qty": float(unhedged_qty),
                            "unhedged_platform": unhedged_platform,
                            "unhedged_side": unhedged_side,
                            "unhedged_entry_vwap_cents": float(unhedged_entry_vwap) if unhedged_entry_vwap is not None else None,
                            "unhedged_cost_usd": float(unhedged_cost_usd),
                            "kalshi_locked_usd": float(k_spent),
                            "polymarket_locked_usd": float(p_spent),
                            "hedged_net_pnl_usd": float(hedged_pnl_usd),
                            "unwind_hold_expected_pnl_usd": float(hold_expected_pnl_usd),
                            "unwind_hold_worst_case_pnl_usd": float(hold_worst_case_pnl_usd),
                            "unwind_exit_delay_pnl_usd": float(exit_delay_pnl_usd),
                            "unwind_exit_vwap_cents": float(exit_vwap_cents) if exit_vwap_cents is not None else None,
                            "unwind_exit_filled_qty": float(exit_filled_qty),
                            "lockup_days": lockup_info.get("lockup_days"),
                            "nominal_return_pct": lockup_info.get("nominal_return_pct"),
                            "annualized_return_pct": lockup_info.get("annualized_return_pct"),
                            "excess_vs_treasury_pct": lockup_info.get("excess_vs_treasury_pct"),
                            "simulated": True,
                        }
                    )

            # Record exposure snapshot at each frame timestamp
            st = self.risk_manager.snapshot_status()
            self.exposure_timeseries.append(
                {
                    "param_set_id": self.param_set_id,
                    "mode": self.config.mode,
                    "data_source": self.config.data_source,
                    "kalshi_env": self.config.kalshi_env,
                    "ts_utc": t_dec.isoformat(),
                    "kalshi_cash_usd": st["kalshi_cash_usd"],
                    "polymarket_cash_usd": st["polymarket_cash_usd"],
                    "kalshi_locked_usd": st["kalshi_locked_usd"],
                    "polymarket_locked_usd": st["polymarket_locked_usd"],
                    "total_locked_usd": st["total_locked_usd"],
                    "unhedged_exposure_usd": st["unhedged_exposure_usd"],
                    "realized_pnl_usd": st["realized_pnl_today_usd"],
                    "kill_switch_active": st["kill_switch_active"],
                }
            )

        return self.compile_summary(
            total_frames=len(ordered),
            total_evaluations=total_evals,
            signals_triggered=signals_triggered,
            risk_allowed_count=risk_allowed_count,
            risk_rejected_count=risk_rejected_count,
        )

    def compile_summary(
        self,
        total_frames: int,
        total_evaluations: int,
        signals_triggered: int,
        risk_allowed_count: int,
        risk_rejected_count: int,
    ) -> dict[str, Any]:
        """Compile comprehensive paper-trading metrics (all explicitly labeled simulated)."""
        submitted = [o for o in self.orders if o["risk_allowed"]]
        hedged_orders = [o for o in submitted if o["status"] == "FILLED_HEDGED"]
        partial_unhedged = [o for o in submitted if o["status"] == "PARTIAL_UNHEDGED"]
        missed_both = [o for o in submitted if o["status"] == "MISSED_BOTH_LEGS"]

        leg_failure_count = len(partial_unhedged) + len(missed_both)
        leg_failure_rate_pct = round((leg_failure_count / max(1, len(submitted))) * 100.0, 2) if submitted else 0.0

        total_hedged_pnl = sum(p["hedged_net_pnl_usd"] for p in self.positions)
        total_unwind_hold_exp = sum(p["unwind_hold_expected_pnl_usd"] for p in self.positions)
        total_unwind_hold_worst = sum(p["unwind_hold_worst_case_pnl_usd"] for p in self.positions)
        total_unwind_exit_delay = sum(p["unwind_exit_delay_pnl_usd"] for p in self.positions)

        total_pnl_hold_expected = total_hedged_pnl + total_unwind_hold_exp
        total_pnl_hold_worst = total_hedged_pnl + total_unwind_hold_worst
        total_pnl_exit_delay = total_hedged_pnl + total_unwind_exit_delay

        unhedged_notionals = [p["unhedged_cost_usd"] for p in self.positions if p["unhedged_qty"] > 0]
        nom_rets = [p["nominal_return_pct"] for p in self.positions if p["nominal_return_pct"] is not None]
        ann_rets = [p["annualized_return_pct"] for p in self.positions if p["annualized_return_pct"] is not None]
        lockup_days_list = [p["lockup_days"] for p in self.positions if p["lockup_days"] is not None]

        risk_status = self.risk_manager.snapshot_status()

        return {
            "simulated": True,
            "param_set_id": self.param_set_id,
            "mode": self.config.mode,
            "data_source": self.config.data_source,
            "kalshi_env": self.config.kalshi_env,
            "config": {
                "leg_policy": self.config.leg_policy,
                "size_q": self.config.size_q,
                "leg1_latency_s": self.config.leg1_latency_s,
                "leg2_latency_s": self.config.leg2_latency_s,
                "unwind_delay_s": self.config.unwind_delay_s,
                "max_price_slippage_cents": float(self.config.max_price_slippage_cents),
                "min_edge_cents": float(self.config.exec_params.min_edge_cents),
                "trigger_on_level": self.config.trigger_on_level,
                "seed": self.config.seed,
                "kalshi_starting_cash_usd": float(self.config.kalshi_starting_cash_usd),
                "polymarket_starting_cash_usd": float(self.config.polymarket_starting_cash_usd),
            },
            "execution_stats": {
                "total_frames": total_frames,
                "total_evaluations": total_evaluations,
                "signals_triggered": signals_triggered,
                "risk_allowed_orders": risk_allowed_count,
                "risk_rejected_orders": risk_rejected_count,
                "fully_hedged_orders": len(hedged_orders),
                "partial_unhedged_orders": len(partial_unhedged),
                "missed_both_legs_orders": len(missed_both),
                "leg_failure_rate_pct": leg_failure_rate_pct,
            },
            "unhedged_exposure": {
                "unhedged_events_count": len(unhedged_notionals),
                "total_unhedged_notional_usd": round(sum(unhedged_notionals), 4),
                "max_single_unhedged_usd": round(max(unhedged_notionals), 4) if unhedged_notionals else 0.0,
                "mean_unhedged_usd": round(sum(unhedged_notionals) / len(unhedged_notionals), 4) if unhedged_notionals else 0.0,
            },
            "pnl_by_unwind_policy_usd": {
                "hedged_legs_net_pnl_usd": round(total_hedged_pnl, 4),
                "hold_to_settlement_expected_total_pnl_usd": round(total_pnl_hold_expected, 4),
                "hold_to_settlement_worst_case_total_pnl_usd": round(total_pnl_hold_worst, 4),
                "exit_at_best_bid_after_delay_total_pnl_usd": round(total_pnl_exit_delay, 4),
                "unwind_loss_hold_expected_usd": round(total_unwind_hold_exp, 4),
                "unwind_loss_hold_worst_case_usd": round(total_unwind_hold_worst, 4),
                "unwind_loss_exit_delay_usd": round(total_unwind_exit_delay, 4),
            },
            "capital_and_lockup": {
                "simulated": True,
                "kalshi_remaining_cash_usd": risk_status["kalshi_cash_usd"],
                "polymarket_remaining_cash_usd": risk_status["polymarket_cash_usd"],
                "total_locked_capital_usd": risk_status["total_locked_usd"],
                "capital_utilization_pct": risk_status["capital_utilization_pct"],
                "mean_lockup_days": round(sum(lockup_days_list) / len(lockup_days_list), 1) if lockup_days_list else 0.0,
                "mean_nominal_return_pct": round(sum(nom_rets) / len(nom_rets), 4) if nom_rets else 0.0,
                "mean_annualized_return_pct": round(sum(ann_rets) / len(ann_rets), 4) if ann_rets else 0.0,
                "risk_free_benchmark_annual_pct": round(self.config.risk_free_annual_rate * 100.0, 2),
            },
            "risk_manager": risk_status,
            "events_count": len(self.risk_manager.state.events),
        }


# ---------------------------------------------------------------------------
# Isolated Paper-Trading DuckDB Schema & Idempotent Persistence
# ---------------------------------------------------------------------------


def ensure_paper_trading_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """Create isolated ``paper_*`` tables. Never touches research snapshot tables."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS paper_orders (
            order_id VARCHAR PRIMARY KEY,
            param_set_id VARCHAR,
            mode VARCHAR,
            data_source VARCHAR,
            kalshi_env VARCHAR,
            decision_ts_utc VARCHAR,
            pair_id VARCHAR,
            direction VARCHAR,
            leg_policy VARCHAR,
            requested_qty INTEGER,
            decision_raw_edge_cents DOUBLE,
            decision_net_edge_vwap_cents DOUBLE,
            decision_classification VARCHAR,
            risk_allowed BOOLEAN,
            risk_reason VARCHAR,
            first_leg_platform VARCHAR,
            second_leg_platform VARCHAR,
            status VARCHAR
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS paper_fills (
            fill_id VARCHAR PRIMARY KEY,
            order_id VARCHAR,
            param_set_id VARCHAR,
            mode VARCHAR,
            data_source VARCHAR,
            kalshi_env VARCHAR,
            pair_id VARCHAR,
            leg_num INTEGER,
            platform VARCHAR,
            side VARCHAR,
            exec_ts_utc VARCHAR,
            requested_qty DOUBLE,
            filled_qty DOUBLE,
            vwap_cents DOUBLE,
            fee_cents DOUBLE,
            gas_cents DOUBLE,
            cost_usd DOUBLE,
            levels_consumed INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS paper_positions (
            order_id VARCHAR PRIMARY KEY,
            param_set_id VARCHAR,
            mode VARCHAR,
            data_source VARCHAR,
            kalshi_env VARCHAR,
            entry_ts_utc VARCHAR,
            settlement_utc VARCHAR,
            pair_id VARCHAR,
            direction VARCHAR,
            hedged_qty DOUBLE,
            unhedged_qty DOUBLE,
            unhedged_platform VARCHAR,
            unhedged_side VARCHAR,
            unhedged_entry_vwap_cents DOUBLE,
            unhedged_cost_usd DOUBLE,
            kalshi_locked_usd DOUBLE,
            polymarket_locked_usd DOUBLE,
            hedged_net_pnl_usd DOUBLE,
            unwind_hold_expected_pnl_usd DOUBLE,
            unwind_hold_worst_case_pnl_usd DOUBLE,
            unwind_exit_delay_pnl_usd DOUBLE,
            unwind_exit_vwap_cents DOUBLE,
            unwind_exit_filled_qty DOUBLE,
            lockup_days DOUBLE,
            nominal_return_pct DOUBLE,
            annualized_return_pct DOUBLE,
            excess_vs_treasury_pct DOUBLE,
            simulated BOOLEAN
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS paper_events (
            param_set_id VARCHAR,
            mode VARCHAR,
            data_source VARCHAR,
            kalshi_env VARCHAR,
            ts_utc VARCHAR,
            event_type VARCHAR,
            pair_id VARCHAR,
            reason VARCHAR,
            details_json VARCHAR
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS paper_exposure_timeseries (
            param_set_id VARCHAR,
            mode VARCHAR,
            data_source VARCHAR,
            kalshi_env VARCHAR,
            ts_utc VARCHAR,
            kalshi_cash_usd DOUBLE,
            polymarket_cash_usd DOUBLE,
            kalshi_locked_usd DOUBLE,
            polymarket_locked_usd DOUBLE,
            total_locked_usd DOUBLE,
            unhedged_exposure_usd DOUBLE,
            realized_pnl_usd DOUBLE,
            kill_switch_active BOOLEAN
        )
        """
    )


def write_paper_trading_results(
    conn: duckdb.DuckDBPyConnection,
    engine: PaperTradingEngine,
) -> dict[str, int]:
    """Idempotently persist all paper-trading rows for ``engine.param_set_id``."""
    ensure_paper_trading_schema(conn)
    pid = engine.param_set_id

    conn.execute("BEGIN")
    try:
        for tbl in (
            "paper_orders",
            "paper_fills",
            "paper_positions",
            "paper_events",
            "paper_exposure_timeseries",
        ):
            conn.execute(f"DELETE FROM {tbl} WHERE param_set_id = ?", [pid])

        if engine.orders:
            conn.executemany(
                """
                INSERT INTO paper_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        o["order_id"], o["param_set_id"], o["mode"], o["data_source"], o["kalshi_env"],
                        o["decision_ts_utc"], o["pair_id"], o["direction"], o["leg_policy"], o["requested_qty"],
                        o["decision_raw_edge_cents"], o["decision_net_edge_vwap_cents"], o["decision_classification"],
                        o["risk_allowed"], o["risk_reason"], o["first_leg_platform"], o["second_leg_platform"],
                        o["status"],
                    )
                    for o in engine.orders
                ],
            )
        if engine.fills:
            conn.executemany(
                """
                INSERT INTO paper_fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        f["fill_id"], f["order_id"], f["param_set_id"], f["mode"], f["data_source"], f["kalshi_env"],
                        f["pair_id"], f["leg_num"], f["platform"], f["side"], f["exec_ts_utc"],
                        f["requested_qty"], f["filled_qty"], f["vwap_cents"], f["fee_cents"],
                        f["gas_cents"], f["cost_usd"], f["levels_consumed"],
                    )
                    for f in engine.fills
                ],
            )
        if engine.positions:
            conn.executemany(
                """
                INSERT INTO paper_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        p["order_id"], p["param_set_id"], p["mode"], p["data_source"], p["kalshi_env"],
                        p["entry_ts_utc"], p["settlement_utc"], p["pair_id"], p["direction"],
                        p["hedged_qty"], p["unhedged_qty"], p["unhedged_platform"], p["unhedged_side"],
                        p["unhedged_entry_vwap_cents"], p["unhedged_cost_usd"], p["kalshi_locked_usd"],
                        p["polymarket_locked_usd"], p["hedged_net_pnl_usd"], p["unwind_hold_expected_pnl_usd"],
                        p["unwind_hold_worst_case_pnl_usd"], p["unwind_exit_delay_pnl_usd"],
                        p["unwind_exit_vwap_cents"], p["unwind_exit_filled_qty"], p["lockup_days"],
                        p["nominal_return_pct"], p["annualized_return_pct"], p["excess_vs_treasury_pct"],
                        p["simulated"],
                    )
                    for p in engine.positions
                ],
            )
        if engine.risk_manager.state.events:
            conn.executemany(
                """
                INSERT INTO paper_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        pid, engine.config.mode, engine.config.data_source, engine.config.kalshi_env,
                        _to_aware_utc(ev.ts_utc).isoformat(), ev.event_type, ev.pair_id,
                        ev.reason, json.dumps(ev.details, default=str),
                    )
                    for ev in engine.risk_manager.state.events
                ],
            )
        if engine.exposure_timeseries:
            conn.executemany(
                """
                INSERT INTO paper_exposure_timeseries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        e["param_set_id"], e["mode"], e["data_source"], e["kalshi_env"], e["ts_utc"],
                        e["kalshi_cash_usd"], e["polymarket_cash_usd"], e["kalshi_locked_usd"],
                        e["polymarket_locked_usd"], e["total_locked_usd"], e["unhedged_exposure_usd"],
                        e["realized_pnl_usd"], e["kill_switch_active"],
                    )
                    for e in engine.exposure_timeseries
                ],
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return {
        "orders": len(engine.orders),
        "fills": len(engine.fills),
        "positions": len(engine.positions),
        "events": len(engine.risk_manager.state.events),
        "exposure_timeseries": len(engine.exposure_timeseries),
    }


def load_market_frames_from_duckdb(
    conn: duckdb.DuckDBPyConnection,
    settlement_map: Optional[dict[str, datetime]] = None,
    use_raw_table: bool = False,
) -> tuple[list[MarketFrame], str, str]:
    """Load chronologically ordered ``MarketFrame``s from DuckDB ``research_snapshots``."""
    table = "orderbook_snapshots" if use_raw_table else "research_snapshots"
    cur = conn.execute(f"SELECT * FROM {table} ORDER BY ts ASC, snapshot_id ASC")
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if not rows:
        return [], "unknown", "unknown"

    kalshi_envs = sorted({str(r["kalshi_env"]) for r in rows if r.get("kalshi_env")})
    data_sources = sorted({str(r["data_source"]) for r in rows if r.get("data_source")})
    kalshi_env = kalshi_envs[0] if len(kalshi_envs) == 1 else (",".join(kalshi_envs) if kalshi_envs else "unknown")
    data_source = data_sources[0] if len(data_sources) == 1 else (",".join(data_sources) if data_sources else "unknown")

    snap_ids = [r["snapshot_id"] for r in rows if r.get("snapshot_id") is not None]
    levels_by_snap: dict[int, dict[str, list[Level]]] = {}
    if snap_ids:
        lvl_rows = conn.execute(
            """
            SELECT snapshot_id, side, price, size
            FROM orderbook_levels
            WHERE snapshot_id IN (SELECT unnest(?))
            ORDER BY snapshot_id, side, level_idx ASC
            """,
            [snap_ids],
        ).fetchall()
        for sid, side, price, size in lvl_rows:
            levels_by_snap.setdefault(int(sid), {}).setdefault(str(side), []).append(
                (Decimal(str(price)), Decimal(str(size)))
            )

    by_ts: dict[datetime, dict[str, dict[str, Any]]] = {}
    default_settle = datetime(2028, 11, 7, 12, 0, tzinfo=timezone.utc)

    for r in rows:
        ts_val = r["ts"]
        if isinstance(ts_val, str):
            ts_val = datetime.fromisoformat(ts_val.replace("Z", "+00:00"))
        ts_utc = _to_aware_utc(ts_val)
        pair_id = str(r.get("pair_id") or r.get("ticker"))
        platform = str(r["platform"]).lower()
        sid = r.get("snapshot_id")
        lvls = levels_by_snap.get(int(sid), {}) if sid is not None else {}

        ay = Decimal(str(r["ask_yes"])) if r.get("ask_yes") is not None else (Decimal(str(r["yes_ask"])) if r.get("yes_ask") is not None else None)
        an = Decimal(str(r["ask_no"])) if r.get("ask_no") is not None else (Decimal(str(r["no_ask"])) if r.get("no_ask") is not None else None)
        by_p = Decimal(str(r["bid_yes"])) if r.get("bid_yes") is not None else (Decimal(str(r["yes_bid"])) if r.get("yes_bid") is not None else None)
        bn_p = Decimal(str(r["bid_no"])) if r.get("bid_no") is not None else (Decimal(str(r["no_bid"])) if r.get("no_bid") is not None else None)

        yes_ask_l = lvls.get("yes_ask") or ([(ay, Decimal(str(r.get("ask_yes_size") or 1)))] if ay is not None else [])
        no_ask_l = lvls.get("no_ask") or ([(an, Decimal(str(r.get("ask_no_size") or 1)))] if an is not None else [])
        yes_bid_l = lvls.get("yes_bid") or ([(by_p, Decimal(str(r.get("bid_yes_size") or 1)))] if by_p is not None else [])
        no_bid_l = lvls.get("no_bid") or ([(bn_p, Decimal(str(r.get("bid_no_size") or 1)))] if bn_p is not None else [])

        pair_slot = by_ts.setdefault(ts_utc, {}).setdefault(
            pair_id,
            {"settlement_utc": (settlement_map or {}).get(pair_id, default_settle)},
        )
        pair_slot[platform] = {
            "snapshot_id": sid,
            "ticker": r.get("ticker", ""),
            "ask_yes": ay,
            "ask_no": an,
            "yes_ask_ladder": yes_ask_l,
            "no_ask_ladder": no_ask_l,
            "yes_bid_ladder": yes_bid_l,
            "no_bid_ladder": no_bid_l,
            "observed_at_utc": r.get("observed_at_utc") or ts_utc,
            "exchange_updated_at_utc": r.get("exchange_updated_at_utc"),
            "tradable": bool(r.get("tradable", True)),
            "data_source": str(r.get("data_source", "live_api")),
            "depth_truncated": bool(r.get("depth_truncated", False)),
        }

    frames = [MarketFrame(ts_utc=ts, pairs=pairs_dict) for ts, pairs_dict in sorted(by_ts.items())]
    return frames, data_source, kalshi_env

