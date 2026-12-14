from __future__ import annotations
from dataclasses import dataclass
from math import floor
from .config import Settings, settings

@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    shares: int
    notional_cad: float
    max_loss_cad: float
    reason: str


def size_cash_long(entry: float, stop: float, cash_cad: float, fx_to_cad: float,
                   daily_start_cad: float, open_positions: int, cfg: Settings = settings,
                   max_participation_shares: int | None = None) -> RiskDecision:
    if not cfg.paper_mode:
        return RiskDecision(False, 0, 0, 0, "Paper mode is disabled; this app has no live order path")
    if open_positions >= cfg.max_positions:
        return RiskDecision(False, 0, 0, 0, f"Maximum {cfg.max_positions} concurrent positions reached")
    if entry <= 0 or stop <= 0 or stop >= entry or fx_to_cad <= 0:
        return RiskDecision(False, 0, 0, 0, "Invalid entry/stop/FX values")
    risk_budget = daily_start_cad * cfg.risk_per_trade_pct
    risk_per_share_cad = (entry - stop) * fx_to_cad
    risk_shares = floor(risk_budget / risk_per_share_cad)
    cash_shares = floor(cash_cad / (entry * fx_to_cad))
    position_cap_shares = floor(cfg.max_position_cad / (entry * fx_to_cad))
    shares = min(risk_shares, cash_shares, position_cap_shares)
    if max_participation_shares is not None:
        shares = min(shares, max_participation_shares)
    if shares < 1:
        return RiskDecision(False, 0, 0, 0, "Position size rounds to zero after cash, risk, position and liquidity limits")
    notional = shares * entry * fx_to_cad
    if notional < cfg.min_position_cad:
        return RiskDecision(False, 0, round(notional,2), round(shares*risk_per_share_cad,2), f"Risk-based position C${notional:,.0f} is below C${cfg.min_position_cad:,.0f} minimum")
    max_loss = shares * risk_per_share_cad
    return RiskDecision(True, shares, round(notional, 2), round(max_loss, 2), "Cash/risk/position/participation caps passed")


def daily_loss_halt(realized_and_unrealized_pnl_cad: float, starting_capital_cad: float, cfg: Settings = settings) -> bool:
    if starting_capital_cad <= 0: return True
    return realized_and_unrealized_pnl_cad <= -(starting_capital_cad * cfg.max_daily_loss_pct)
