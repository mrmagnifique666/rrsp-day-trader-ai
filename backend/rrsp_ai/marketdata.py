from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol
from zoneinfo import ZoneInfo

import requests

from .models import Bar, Instrument

class MarketDataError(RuntimeError):
    pass

class MarketDataProvider(Protocol):
    name: str
    def daily_bars(self, instrument: Instrument, outputsize: int = 30) -> list[Bar]: ...
    def hourly_bars(self, instrument: Instrument, outputsize: int = 100) -> list[Bar]: ...
    def minute_bars(self, instrument: Instrument, outputsize: int = 500) -> list[Bar]: ...
    def latest_quote(self, instrument: Instrument) -> dict: ...

class TwelveDataProvider:
    """Server-side REST adapter. Contract/licence and consolidation are external setup obligations."""
    name = "Twelve Data"
    BASE = "https://api.twelvedata.com"
    EXCHANGE_NAMES = {"TSX": "TSX", "TSXV": "TSX Venture Exchange", "NYSE": "NYSE", "NASDAQ": "NASDAQ"}
    EXCHANGE_MICS = {"TSX": "XTSE", "TSXV": "XTSX", "NYSE": "XNYS", "NASDAQ": "XNGS"}

    def __init__(self, api_key: str, timeout: float = 12.0):
        if not api_key:
            raise MarketDataError("TWELVE_DATA_API_KEY is not configured")
        self.api_key = api_key
        self.timeout = timeout

    def _get(self, endpoint: str, params: dict) -> dict:
        p = dict(params)
        try:
            response = requests.get(f"{self.BASE}/{endpoint}", params=p, headers={"Authorization": f"apikey {self.api_key}"}, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise MarketDataError(f"Twelve Data request failed: {type(exc).__name__}: {exc}") from exc
        if payload.get("status") == "error" or "code" in payload and "message" in payload:
            raise MarketDataError(f"Twelve Data rejected request ({payload.get('code')}): {payload.get('message')}")
        return payload

    def _base_params(self, instrument: Instrument) -> dict:
        exchange = self.EXCHANGE_NAMES.get(instrument.exchange.upper())
        if not exchange:
            raise MarketDataError(f"Unsupported exchange: {instrument.exchange}")
        return {"symbol": instrument.symbol, "exchange": instrument.exchange, "mic_code": self.EXCHANGE_MICS[instrument.exchange.upper()], "currency": instrument.currency}

    def _bars(self, instrument: Instrument, interval: str, outputsize: int) -> list[Bar]:
        payload = self._get("time_series", {**self._base_params(instrument), "interval": interval, "outputsize": outputsize, "order": "ASC", "timezone": "Exchange", "prepost": "true" if interval == "1min" else "false"})
        meta = payload.get("meta") or {}
        tzname = meta.get("exchange_timezone") or "America/New_York"
        try:
            zone = ZoneInfo(tzname)
        except Exception:
            zone = timezone.utc
        bars: list[Bar] = []
        for row in payload.get("values") or []:
            try:
                stamp = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone)
                bar = Bar(
                    symbol=instrument.symbol, exchange=instrument.exchange, interval=interval,
                    timestamp=stamp.astimezone(timezone.utc), open=float(row["open"]), high=float(row["high"]),
                    low=float(row["low"]), close=float(row["close"]), volume=int(float(row.get("volume") or 0)),
                    currency=meta.get("currency") or instrument.currency, source=self.name,
                )
                if bar.close > 0 and bar.high >= max(bar.open, bar.close) and bar.low <= min(bar.open, bar.close):
                    bars.append(bar)
            except (KeyError, TypeError, ValueError):
                continue
        if not bars:
            raise MarketDataError(f"No valid {interval} bars returned for {instrument.symbol} ({instrument.exchange})")
        return bars

    def daily_bars(self, instrument: Instrument, outputsize: int = 30) -> list[Bar]:
        return self._bars(instrument, "1day", outputsize)

    def hourly_bars(self, instrument: Instrument, outputsize: int = 100) -> list[Bar]:
        return self._bars(instrument, "1h", outputsize)

    def minute_bars(self, instrument: Instrument, outputsize: int = 500) -> list[Bar]:
        return self._bars(instrument, "1min", outputsize)

    def latest_quote(self, instrument: Instrument) -> dict:
        payload = self._get("quote", {**self._base_params(instrument), "interval": "1min", "timezone": "Exchange", "prepost": "true"})
        quote_ts = payload.get("last_quote_at") or payload.get("timestamp")
        stamp = datetime.fromtimestamp(int(quote_ts), tz=timezone.utc) if quote_ts else None
        return {"symbol": instrument.symbol, "name": payload.get("name", instrument.name), "exchange": payload.get("exchange"), "mic_code": payload.get("mic_code"), "price": float(payload.get("close") or 0), "timestamp": stamp, "source": self.name, "currency": payload.get("currency") or instrument.currency, "volume": int(float(payload.get("volume") or 0)), "average_volume": int(float(payload.get("average_volume") or 0)), "bid": float(payload["bid"]) if payload.get("bid") else None, "ask": float(payload["ask"]) if payload.get("ask") else None, "is_market_open": bool(payload.get("is_market_open")), "security_type": payload.get("type") or payload.get("instrument_type")}

    def usd_cad_quote(self) -> dict:
        payload = self._get("quote", {"symbol": "USD/CAD", "interval": "1min", "timezone": "UTC"})
        quote_ts = payload.get("last_quote_at") or payload.get("timestamp")
        stamp = datetime.fromtimestamp(int(quote_ts), tz=timezone.utc) if quote_ts else None
        return {"rate": float(payload.get("close") or 0), "timestamp": stamp, "source": self.name}


def quote_age_seconds(timestamp: datetime | None, now: datetime | None = None) -> float | None:
    if timestamp is None:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age = (current.astimezone(timezone.utc) - timestamp.astimezone(timezone.utc)).total_seconds()
    if age < -5:
        return None
    return max(0.0, age)
