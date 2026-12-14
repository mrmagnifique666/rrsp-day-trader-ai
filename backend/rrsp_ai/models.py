from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    exchange: str
    currency: str
    security_type: str = "Common Stock"
    broker_approved: bool | None = None
    is_leveraged: bool = False
    is_otc: bool = False
    listing_tier: int | None = None
    full_listing: bool = True
    qualified_verified: bool = False

@dataclass(frozen=True)
class Bar:
    symbol: str
    exchange: str
    interval: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    currency: str = "USD"
    source: str = "unknown"

    @property
    def dollar_volume(self) -> float:
        return self.close * self.volume

@dataclass
class Candidate:
    symbol: str
    name: str
    exchange: str
    currency: str
    score: float
    spread_bps: float
    last_price: float
    entry_trigger: float
    stop_loss: float
    take_profit: float
    expected_risk_per_share: float
    avg_dollar_volume: float
    relative_volume: float
    accumulation_score: float
    flow_label: str
    cmf_60h: float
    adl_slope_pct: float
    hourly_atr: float
    gap_pct: float
    shares_for_10k: int
    fillable_10k: bool
    eligible: bool
    eligibility_evidence: str
    data_quality: str
    reasons: list[str] = field(default_factory=list)
    rejection_reasons: list[str] = field(default_factory=list)
    strategy_version: str = "1.1.0"
    learned_probability: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

@dataclass
class Fill:
    symbol: str
    side: str
    requested_shares: int
    filled_shares: int
    price: float | None
    fees: float
    slippage: float
    status: str
    reason: str

@dataclass
class DailyReport:
    session_date: str
    status: str
    capital_start: float
    capital_deployed: float
    pnl_gross: float
    fees: float
    pnl_net: float
    return_on_deployed_pct: float
    return_on_starting_capital_pct: float
    win_count: int
    loss_count: int
    unfilled_count: int
    ten_k_fill_tested: int
    ten_k_fill_passes: int
    open_positions_eod: int
    open_orders_eod: int
    cash_eod: float
    data_quality_summary: str
    assumptions: dict[str, Any]
    trade_summaries: list[dict[str, Any]]
    notes: list[str] = field(default_factory=list)
