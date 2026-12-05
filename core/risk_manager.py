"""Explicit pre-trade Risk Manager and kill-switch for simulated paper trading.

Every simulated trade must pass through ``RiskManager.check_order(...)``, which
always returns an explicit ``(allowed: bool, reason: str, details: dict)`` tuple.
No order is ever silently allowed or silently dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional


@dataclass(frozen=True)
class RiskLimits:
    """Hard pre-trade risk limits enforced on every simulated arbitrage trade."""

    max_unhedged_exposure_usd: Decimal = Decimal("50.00")
    max_position_per_pair: int = 100
    max_total_exposure_usd: Decimal = Decimal("1000.00")
    max_per_leg_timing_skew_s: Decimal = Decimal("5.0")
    daily_loss_limit_usd: Decimal = Decimal("100.00")
    kill_switch_consecutive_failures: int = 3


@dataclass(frozen=True)
class RiskOrderRequest:
    """Pre-trade risk evaluation payload for a candidate two-leg bundle."""

    pair_id: str
    direction: str
    size_q: int
    kalshi_cost_usd: Decimal
    polymarket_cost_usd: Decimal
    quote_skew_s: Optional[Decimal]
    timestamp_utc: datetime
    projected_unhedged_usd: Decimal = Decimal("0.00")

    @property
    def total_cost_usd(self) -> Decimal:
        return self.kalshi_cost_usd + self.polymarket_cost_usd


@dataclass
class RiskEvent:
    """Auditable risk event (gate rejection, kill-switch trigger/reset, limit breach)."""

    ts_utc: datetime
    event_type: str
    pair_id: Optional[str]
    reason: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class RiskState:
    """Mutable portfolio risk and capital accounting state."""

    kalshi_cash_usd: Decimal
    polymarket_cash_usd: Decimal
    kalshi_locked_usd: Decimal = Decimal("0.00")
    polymarket_locked_usd: Decimal = Decimal("0.00")
    position_by_pair: dict[str, int] = field(default_factory=dict)
    total_exposure_usd: Decimal = Decimal("0.00")
    unhedged_exposure_usd: Decimal = Decimal("0.00")
    realized_pnl_today_usd: Decimal = Decimal("0.00")
    consecutive_leg_failures: int = 0
    kill_switch_active: bool = False
    kill_switch_reason: Optional[str] = None
    gate_reject_counts: dict[str, int] = field(default_factory=dict)
    events: list[RiskEvent] = field(default_factory=list)


class RiskManager:
    """Stateful pre-trade risk gate and circuit-breaker for paper trading."""

    def __init__(
        self,
        limits: Optional[RiskLimits] = None,
        kalshi_starting_cash_usd: Decimal = Decimal("500.00"),
        polymarket_starting_cash_usd: Decimal = Decimal("500.00"),
    ) -> None:
        self.limits = limits or RiskLimits()
        self.kalshi_starting_cash_usd = Decimal(str(kalshi_starting_cash_usd))
        self.polymarket_starting_cash_usd = Decimal(str(polymarket_starting_cash_usd))
        self.state = RiskState(
            kalshi_cash_usd=self.kalshi_starting_cash_usd,
            polymarket_cash_usd=self.polymarket_starting_cash_usd,
        )

    def _reject(
        self,
        reason: str,
        req: RiskOrderRequest,
        details: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any]]:
        self.state.gate_reject_counts[reason] = self.state.gate_reject_counts.get(reason, 0) + 1
        self.state.events.append(
            RiskEvent(
                ts_utc=req.timestamp_utc,
                event_type="RISK_GATE_REJECT",
                pair_id=req.pair_id,
                reason=reason,
                details=details,
            )
        )
        return False, reason, details

    def check_order(self, req: RiskOrderRequest) -> tuple[bool, str, dict[str, Any]]:
        """Evaluate all risk rules explicitly; returns ``(allowed, reason, details)``."""
        if req.size_q <= 0:
            return self._reject("INVALID_ORDER_SIZE", req, {"size_q": req.size_q})

        # 1. Kill switch
        if self.state.kill_switch_active:
            return self._reject(
                "KILL_SWITCH_ACTIVE",
                req,
                {
                    "consecutive_leg_failures": self.state.consecutive_leg_failures,
                    "kill_switch_reason": self.state.kill_switch_reason,
                },
            )

        # 2. Daily loss limit
        if self.state.realized_pnl_today_usd <= -self.limits.daily_loss_limit_usd:
            return self._reject(
                "DAILY_LOSS_LIMIT_EXCEEDED",
                req,
                {
                    "realized_pnl_today_usd": float(self.state.realized_pnl_today_usd),
                    "daily_loss_limit_usd": float(self.limits.daily_loss_limit_usd),
                },
            )

        # 3. Per-platform capital constraints
        if req.kalshi_cost_usd > self.state.kalshi_cash_usd:
            return self._reject(
                "INSUFFICIENT_KALSHI_CASH",
                req,
                {
                    "required_usd": float(req.kalshi_cost_usd),
                    "available_usd": float(self.state.kalshi_cash_usd),
                },
            )

        if req.polymarket_cost_usd > self.state.polymarket_cash_usd:
            return self._reject(
                "INSUFFICIENT_POLYMARKET_CASH",
                req,
                {
                    "required_usd": float(req.polymarket_cost_usd),
                    "available_usd": float(self.state.polymarket_cash_usd),
                },
            )

        # 4. Per-leg timing skew limit
        if req.quote_skew_s is not None and req.quote_skew_s > self.limits.max_per_leg_timing_skew_s:
            return self._reject(
                "MAX_PER_LEG_TIMING_SKEW_EXCEEDED",
                req,
                {
                    "quote_skew_s": float(req.quote_skew_s),
                    "max_skew_s": float(self.limits.max_per_leg_timing_skew_s),
                },
            )

        # 5. Unhedged exposure limit
        projected_unhedged = self.state.unhedged_exposure_usd + req.projected_unhedged_usd
        if projected_unhedged > self.limits.max_unhedged_exposure_usd:
            return self._reject(
                "MAX_UNHEDGED_EXPOSURE_EXCEEDED",
                req,
                {
                    "current_unhedged_usd": float(self.state.unhedged_exposure_usd),
                    "projected_unhedged_usd": float(projected_unhedged),
                    "limit_usd": float(self.limits.max_unhedged_exposure_usd),
                },
            )

        # 6. Max position per pair
        current_pair_pos = self.state.position_by_pair.get(req.pair_id, 0)
        if current_pair_pos + req.size_q > self.limits.max_position_per_pair:
            return self._reject(
                "MAX_POSITION_PER_PAIR_EXCEEDED",
                req,
                {
                    "pair_id": req.pair_id,
                    "current_position": current_pair_pos,
                    "requested_size": req.size_q,
                    "limit": self.limits.max_position_per_pair,
                },
            )

        # 7. Max total exposure
        projected_total = self.state.total_exposure_usd + req.total_cost_usd
        if projected_total > self.limits.max_total_exposure_usd:
            return self._reject(
                "MAX_TOTAL_EXPOSURE_EXCEEDED",
                req,
                {
                    "current_total_exposure_usd": float(self.state.total_exposure_usd),
                    "projected_total_exposure_usd": float(projected_total),
                    "limit_usd": float(self.limits.max_total_exposure_usd),
                },
            )

        return True, "ALLOWED", {
            "kalshi_cash_after_usd": float(self.state.kalshi_cash_usd - req.kalshi_cost_usd),
            "polymarket_cash_after_usd": float(self.state.polymarket_cash_usd - req.polymarket_cost_usd),
            "projected_pair_position": current_pair_pos + req.size_q,
            "projected_total_exposure_usd": float(projected_total),
        }

    def reserve_capital(
        self,
        pair_id: str,
        filled_contracts: int,
        kalshi_spent_usd: Decimal,
        polymarket_spent_usd: Decimal,
        unhedged_notional_usd: Decimal = Decimal("0.00"),
    ) -> None:
        """Reserve cash and update exposure counters after fills occur."""
        self.state.kalshi_cash_usd -= kalshi_spent_usd
        self.state.polymarket_cash_usd -= polymarket_spent_usd
        self.state.kalshi_locked_usd += kalshi_spent_usd
        self.state.polymarket_locked_usd += polymarket_spent_usd
        self.state.total_exposure_usd += kalshi_spent_usd + polymarket_spent_usd
        self.state.unhedged_exposure_usd += unhedged_notional_usd
        if filled_contracts > 0:
            self.state.position_by_pair[pair_id] = self.state.position_by_pair.get(pair_id, 0) + filled_contracts

    def release_unhedged_exposure(
        self,
        platform: str,
        entry_cost_usd: Decimal,
        exit_proceeds_usd: Decimal,
        realized_pnl_usd: Decimal,
    ) -> None:
        """Update cash and unhedged exposure after an unwind exit."""
        self.state.unhedged_exposure_usd = max(Decimal("0.00"), self.state.unhedged_exposure_usd - entry_cost_usd)
        self.state.total_exposure_usd = max(Decimal("0.00"), self.state.total_exposure_usd - entry_cost_usd)
        if platform.lower() == "kalshi":
            self.state.kalshi_locked_usd = max(Decimal("0.00"), self.state.kalshi_locked_usd - entry_cost_usd)
            self.state.kalshi_cash_usd += exit_proceeds_usd
        else:
            self.state.polymarket_locked_usd = max(Decimal("0.00"), self.state.polymarket_locked_usd - entry_cost_usd)
            self.state.polymarket_cash_usd += exit_proceeds_usd
        self.state.realized_pnl_today_usd += realized_pnl_usd

    def record_leg_outcome(
        self,
        success: bool,
        pair_id: str,
        ts_utc: datetime,
        detail: str = "",
    ) -> bool:
        """Record leg execution success/failure; returns True if kill switch tripped."""
        if success:
            self.state.consecutive_leg_failures = 0
            return False

        self.state.consecutive_leg_failures += 1
        self.state.events.append(
            RiskEvent(
                ts_utc=ts_utc,
                event_type="LEG_FAILURE",
                pair_id=pair_id,
                reason="LEG_EXECUTION_FAILURE",
                details={
                    "consecutive_leg_failures": self.state.consecutive_leg_failures,
                    "threshold": self.limits.kill_switch_consecutive_failures,
                    "detail": detail,
                },
            )
        )
        if (
            not self.state.kill_switch_active
            and self.state.consecutive_leg_failures >= self.limits.kill_switch_consecutive_failures
        ):
            self.state.kill_switch_active = True
            self.state.kill_switch_reason = (
                f"Triggered after {self.state.consecutive_leg_failures} consecutive leg failures"
            )
            self.state.events.append(
                RiskEvent(
                    ts_utc=ts_utc,
                    event_type="KILL_SWITCH_TRIGGERED",
                    pair_id=pair_id,
                    reason="CONSECUTIVE_LEG_FAILURES",
                    details={
                        "consecutive_leg_failures": self.state.consecutive_leg_failures,
                        "detail": detail,
                    },
                )
            )
            return True
        return False

    def reset_kill_switch(self, operator: str, reason: str, ts_utc: datetime) -> None:
        """Explicitly reset the kill switch with full audit logging."""
        self.state.kill_switch_active = False
        self.state.kill_switch_reason = None
        self.state.consecutive_leg_failures = 0
        self.state.events.append(
            RiskEvent(
                ts_utc=ts_utc,
                event_type="KILL_SWITCH_RESET",
                pair_id=None,
                reason=reason,
                details={"operator": operator},
            )
        )

    def snapshot_status(self) -> dict[str, Any]:
        """Return JSON-serializable summary of current risk and capital state."""
        total_start = self.kalshi_starting_cash_usd + self.polymarket_starting_cash_usd
        total_locked = self.state.kalshi_locked_usd + self.state.polymarket_locked_usd
        return {
            "kalshi_cash_usd": float(self.state.kalshi_cash_usd),
            "polymarket_cash_usd": float(self.state.polymarket_cash_usd),
            "kalshi_locked_usd": float(self.state.kalshi_locked_usd),
            "polymarket_locked_usd": float(self.state.polymarket_locked_usd),
            "total_locked_usd": float(total_locked),
            "capital_utilization_pct": round(float(total_locked / total_start * 100), 2) if total_start > 0 else 0.0,
            "total_exposure_usd": float(self.state.total_exposure_usd),
            "unhedged_exposure_usd": float(self.state.unhedged_exposure_usd),
            "realized_pnl_today_usd": float(self.state.realized_pnl_today_usd),
            "consecutive_leg_failures": self.state.consecutive_leg_failures,
            "kill_switch_active": self.state.kill_switch_active,
            "kill_switch_reason": self.state.kill_switch_reason,
            "position_by_pair": dict(self.state.position_by_pair),
            "gate_reject_counts": dict(self.state.gate_reject_counts),
        }

