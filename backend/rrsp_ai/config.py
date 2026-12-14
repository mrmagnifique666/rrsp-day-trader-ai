from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("RRSP_AI_DATA_DIR", ROOT / "data")).resolve()
DB_PATH = Path(os.getenv("RRSP_AI_DB", DATA_DIR / "rrsp_day_trader.sqlite3")).resolve()

@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv("RRSP_AI_ENV", "development")
    market_data_provider: str = os.getenv("RRSP_AI_MARKET_DATA_PROVIDER", "twelvedata")
    market_data_api_key: str = os.getenv("TWELVE_DATA_API_KEY", "")
    market_data_license_confirmed: bool = os.getenv("MARKET_DATA_LICENSE_CONFIRMED", "false").lower() == "true"
    broker_api_enabled: bool = os.getenv("BROKER_API_ENABLED", "false").lower() == "true"
    paper_mode: bool = os.getenv("PAPER_MODE", "true").lower() == "true"
    starting_capital_cad: float = float(os.getenv("PAPER_CAPITAL_CAD", "10000"))
    risk_per_trade_pct: float = float(os.getenv("RISK_PER_TRADE_PCT", "0.005"))
    max_daily_loss_pct: float = float(os.getenv("MAX_DAILY_LOSS_PCT", "0.02"))
    max_positions: int = int(os.getenv("MAX_POSITIONS", "4"))
    min_position_cad: float = float(os.getenv("MIN_POSITION_CAD", "1000"))
    max_position_cad: float = float(os.getenv("MAX_POSITION_CAD", "10000"))
    commission_bps_per_side: float = float(os.getenv("COMMISSION_BPS_PER_SIDE", "0"))
    fx_conversion_bps_per_side: float = float(os.getenv("FX_CONVERSION_BPS_PER_SIDE", "0"))
    max_participation_pct: float = float(os.getenv("MAX_BAR_PARTICIPATION_PCT", "0.01"))
    min_avg_dollar_volume: float = float(os.getenv("MIN_AVG_DOLLAR_VOLUME", "20000000"))
    max_quote_age_seconds: int = int(os.getenv("MAX_QUOTE_AGE_SECONDS", "90"))
    scheduler_enabled: bool = os.getenv("SCHEDULER_ENABLED", "true").lower() == "true"
    database_path: Path = DB_PATH

settings = Settings()
