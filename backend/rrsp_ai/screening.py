from __future__ import annotations

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo
from statistics import mean
from typing import Any

from .config import Settings, settings
from .eligibility import check_rrsp_eligibility
from .marketdata import MarketDataError, MarketDataProvider, quote_age_seconds
from .models import Candidate, Instrument

TZ_ET = ZoneInfo("America/Toronto")
MIC = {"TSX":"XTSE", "TSXV":"XTSX", "NYSE":"XNYS", "NASDAQ":"XNGS"}


def _regular_session_bars(bars, date_local):
    keep = []
    for b in bars:
        local = b.timestamp.astimezone(TZ_ET)
        if local.date() == date_local and time(9, 30) <= local.time() <= time(16, 0) and b.volume > 0:
            keep.append(b)
    return keep


def _atr(daily) -> float:
    changes = []
    for i in range(1, len(daily)):
        b, prev = daily[i], daily[i - 1]
        changes.append(max(b.high - b.low, abs(b.high - prev.close), abs(b.low - prev.close)))
    return mean(changes[-14:]) if changes else 0.0


def screen_market(provider: MarketDataProvider | None, instruments: list[Instrument], cfg: Settings = settings,
                  now: datetime | None = None, top_n: int = 10) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None: current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    if provider is None:
        return {"status":"blocked", "block_reason":"Market-data API key is not configured", "candidates":[], "rejected":[], "quality":{"provider":"unavailable","coverage":"unverified","fresh_quote_count":0}}
    if not cfg.market_data_license_confirmed:
        return {"status":"blocked", "block_reason":"Market-data coverage/licence has not been confirmed for this use", "candidates":[], "rejected":[], "quality":{"provider":provider.name,"coverage":"unverified","fresh_quote_count":0}}

    fx_rate = 1.0
    fx_age = None
    if any(i.currency == "USD" for i in instruments):
        try:
            fx = provider.usd_cad_quote()
            fx_age = quote_age_seconds(fx.get("timestamp"), current)
            if not fx.get("rate") or fx_age is None or fx_age > cfg.max_quote_age_seconds:
                raise MarketDataError("USD/CAD quote is missing or stale")
            fx_rate = float(fx["rate"])
        except Exception as exc:
            return {"status":"blocked", "block_reason":f"Fresh USD/CAD quote unavailable: {exc}", "candidates":[], "rejected":[], "quality":{"provider":provider.name,"coverage":"partial","fresh_quote_count":0,"fx_age_seconds":fx_age}}

    accepted: list[Candidate] = []
    rejected: list[dict[str, Any]] = []
    fresh_count = 0
    for instrument in instruments:
        eligibility = check_rrsp_eligibility(instrument)
        reasons: list[str] = []
        if not eligibility.eligible:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":eligibility.reason,"gate":"eligibility"})
            continue
        try:
            daily = provider.daily_bars(instrument, 30)
            minutes = provider.minute_bars(instrument, 500)
            quote = provider.latest_quote(instrument)
        except Exception as exc:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":str(exc),"gate":"data"})
            continue
        age = quote_age_seconds(quote.get("timestamp"), current)
        if age is None or age > cfg.max_quote_age_seconds:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"Quote stale/missing ({age if age is not None else 'unknown'}s)","gate":"freshness"})
            continue
        fresh_count += 1
        expected_mic = MIC.get(instrument.exchange)
        actual_mic = str(quote.get("mic_code") or "").upper()
        if expected_mic and actual_mic != expected_mic:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"Listing MIC mismatch: expected {expected_mic}, received {actual_mic or 'missing'}","gate":"listing"})
            continue
        reported_type = str(quote.get("security_type") or "").upper()
        if reported_type and reported_type not in {"COMMON STOCK", "COMMON SHARE", "ETF"}:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"Provider instrument type is {reported_type}; only common stock/unlevered ETF allowed","gate":"instrument_type"})
            continue
        if not quote.get("bid") or not quote.get("ask") or quote["ask"] < quote["bid"]:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":"Executable bid/ask spread unavailable","gate":"spread"})
            continue
        price = float(quote.get("price") or 0)
        if price <= 5 or len(daily) < 21 or not minutes:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":"Price/history/minute-bar minimum not met","gate":"history"})
            continue
        spread_pct = (float(quote["ask"]) - float(quote["bid"])) / price * 100
        if spread_pct > 0.20:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"Spread {spread_pct:.3f}% exceeds 0.20% gate","gate":"spread"})
            continue
        prev = daily[-1]
        avg_dollar_vol = mean(b.close * b.volume for b in daily[-21:-1])
        if avg_dollar_vol < cfg.min_avg_dollar_volume:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"20-session average dollar volume ${avg_dollar_vol:,.0f} below ${cfg.min_avg_dollar_volume:,.0f}","gate":"liquidity"})
            continue
        atr = _atr(daily)
        atr_pct = atr / price * 100 if price else 0
        if not 0.4 <= atr_pct <= 8:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"ATR {atr_pct:.2f}% outside 0.4–8.0% band","gate":"volatility"})
            continue
        prev_close = prev.close
        gap_pct = (price / prev_close - 1) * 100 if prev_close else 0
        avg_volume = mean(b.volume for b in daily[-21:-1])
        relative_volume = prev.volume / avg_volume if avg_volume else 0
        session_date = prev.timestamp.astimezone(TZ_ET).date()
        regular_minutes = _regular_session_bars(minutes, session_date)
        if len(regular_minutes) < 60:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"Only {len(regular_minutes)} verified regular-session minute bars","gate":"intraday_history"})
            continue
        avg_minute_dollar_vol = mean(b.close * b.volume for b in regular_minutes[-60:])
        entry = max(prev.high * 1.001, price * 1.001)
        stop_distance = max(1.2 * atr, entry * 0.005)
        stop = entry - stop_distance
        target = entry + 2 * stop_distance
        local_notional = 10000 / (fx_rate if instrument.currency == "USD" else 1)
        shares = int(local_notional / entry)
        max_bar_fill_value = avg_minute_dollar_vol * cfg.max_participation_pct
        fillable = shares > 0 and max_bar_fill_value >= shares * entry
        if not fillable:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"$10,000 CAD not fillable at {cfg.max_participation_pct:.1%} 1-minute participation (capacity ${max_bar_fill_value * (fx_rate if instrument.currency == 'USD' else 1):,.0f})","gate":"fillability"})
            continue
        trend5 = (daily[-1].close / daily[-6].close - 1) if daily[-6].close else 0
        gap_score = max(0.0, min(1.0, gap_pct / 4.0))
        trend_score = max(0.0, min(1.0, (trend5 * 100 + 1.0) / 6.0))
        volume_score = max(0.0, min(1.0, (relative_volume - 0.8) / 2.2))
        liquidity_score = max(0.0, min(1.0, avg_dollar_vol / (cfg.min_avg_dollar_volume * 10)))
        score = round(100 * (0.30 * gap_score + 0.30 * trend_score + 0.25 * volume_score + 0.15 * liquidity_score), 2)
        reasons.extend([f"Fresh quote age {age:.0f}s; spread {spread_pct:.3f}%", f"Prior session relative volume {relative_volume:.2f}x", f"20-session average dollar volume ${avg_dollar_vol:,.0f}", f"$10,000 CAD paper order passes 1m participation cap"])
        accepted.append(Candidate(instrument.symbol, instrument.name, instrument.exchange, instrument.currency, score, round(spread_pct * 100, 2), price, round(entry,4), round(stop,4), round(target,4), round(stop_distance,4), round(avg_dollar_vol,0), round(relative_volume,2), round(gap_pct,2), shares, True, True, eligibility.evidence_url, "fresh_quote+NBBO+1m", reasons, [], "1.0.0"))

    accepted.sort(key=lambda c: c.score, reverse=True)
    status = "ready" if len(accepted) >= top_n else "partial" if accepted else "blocked"
    reason = "" if accepted else "No instruments passed all eligibility, quote freshness, spread, liquidity and $10,000 fillability gates"
    return {"status":status,"block_reason":reason,"candidates":[c.to_dict() for c in accepted[:top_n]],"rejected":rejected,"quality":{"provider":provider.name,"coverage":"licensed/confirmed by configuration","fresh_quote_count":fresh_count,"eligible_candidates":len(accepted),"required_candidates":top_n,"usd_cad":fx_rate,"fx_age_seconds":fx_age,"max_quote_age_seconds":cfg.max_quote_age_seconds},"assumptions":{"strategy_version":"1.0.0","entry":"max(prior-session high + 0.1%, fresh premarket price + 0.1%)","stop":"1.2 x 14-session ATR, minimum 0.5%","target":"2R","max_1m_participation_pct":cfg.max_participation_pct,"paper_capital_cad":cfg.starting_capital_cad}}
