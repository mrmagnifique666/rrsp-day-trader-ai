from __future__ import annotations

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo
from statistics import mean
from typing import Any

from .config import Settings, settings
from .eligibility import check_rrsp_eligibility
from .marketdata import MarketDataError, MarketDataProvider, quote_age_seconds
from .models import Candidate, Instrument
from .technical import accumulation_distribution
from .learning import predict_probability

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
                  now: datetime | None = None, top_n: int = 10, learned_model: dict[str,Any] | None = None) -> dict[str, Any]:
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
    hourly_bar_count=0
    for instrument in instruments:
        eligibility = check_rrsp_eligibility(instrument)
        reasons: list[str] = []
        if not eligibility.eligible:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":eligibility.reason,"gate":"eligibility"})
            continue
        try:
            daily = provider.daily_bars(instrument, 30)
            hourly = provider.hourly_bars(instrument, 100)
            minutes = provider.minute_bars(instrument, 500)
            quote = provider.latest_quote(instrument)
            hourly_bar_count+=len(hourly)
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
        if price <= 5 or len(daily) < 21 or len(hourly) < 60 or not minutes:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":"Price/daily/hourly/minute-bar minimum not met","gate":"history"})
            continue
        flow=accumulation_distribution(hourly,window=60,trend_lookback=10)
        if not flow.get("available"):
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":flow.get("reason","Insufficient hourly accumulation/distribution history"),"gate":"hourly_flow"})
            continue
        if flow.get("flow_label")=="distribution_proxy":
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"Hourly distribution proxy (CMF {flow['cmf']:.3f}; ADL slope {flow['adl_slope_pct']:.2f}%) conflicts with long-only entry","gate":"hourly_flow"})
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
        avg_minute_dollar_vol=mean(b.close*b.volume for b in regular_minutes[-60:])
        hourly_atr=_atr(hourly)
        if hourly_atr<=0:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":"Hourly ATR unavailable","gate":"hourly_risk"})
            continue
        recent_hourly_high=max(b.high for b in hourly[-5:])
        entry=max(recent_hourly_high*1.001,price*1.001)
        stop_distance=max(1.2*hourly_atr,entry*0.005)
        stop=entry-stop_distance
        target=entry+2*stop_distance
        local_notional=10000/(fx_rate if instrument.currency=="USD" else 1)
        shares=int(local_notional/entry)
        max_bar_fill_value=avg_minute_dollar_vol*cfg.max_participation_pct
        fillable=shares>0 and max_bar_fill_value>=shares*entry
        if not fillable:
            rejected.append({"symbol":instrument.symbol,"exchange":instrument.exchange,"reason":f"C$10,000 modeled order below {cfg.max_participation_pct:.1%} 1-minute volume capacity (C${max_bar_fill_value*(fx_rate if instrument.currency=='USD' else 1):,.0f})","gate":"fillability"})
            continue
        trend5=(hourly[-1].close/hourly[-6].close-1) if hourly[-6].close else 0
        gap_score=max(0.0,min(1.0,gap_pct/4.0))
        trend_score=max(0.0,min(1.0,(trend5*100+1.0)/6.0))
        volume_score=max(0.0,min(1.0,(relative_volume-0.8)/2.2))
        liquidity_score=max(0.0,min(1.0,avg_dollar_vol/(cfg.min_avg_dollar_volume*10)))
        flow_score=float(flow["accumulation_score"])/100
        factor_score=round(100*(0.20*gap_score+0.20*trend_score+0.15*volume_score+0.10*liquidity_score+0.35*flow_score),2)
        learned_probability=None;strategy_version="1.1.0"
        feature_row={"symbol":instrument.symbol,"last_price":price,"score":factor_score,"gap_pct":gap_pct,"relative_volume":relative_volume,"accumulation_score":flow["accumulation_score"],"flow_label":flow["flow_label"],"cmf_60h":flow["cmf"],"adl_slope_pct":flow["adl_slope_pct"],"spread_bps":spread_pct*100,"hourly_atr":hourly_atr}
        if learned_model:
            learned_probability=predict_probability(feature_row,learned_model)
            score=round(0.75*factor_score+0.25*learned_probability*100,2)
            strategy_version=str(learned_model["version"])
            reasons.append(f"Validated paper-learning model blend: {learned_probability:.1%} estimated win-rate association; chronological holdout passed")
        else:
            score=factor_score
        reasons.extend([f"Fresh quote age {age:.0f}s; spread {spread_pct:.3f}%",f"5-hour price trend {trend5*100:+.2f}%",f"Hourly accumulation/distribution proxy (60h): {flow['flow_label']} (CMF {flow['cmf']:.3f}, ADL slope {flow['adl_slope_pct']:+.2f}%)",f"Prior session relative volume {relative_volume:.2f}x",f"20-session average dollar volume ${avg_dollar_vol:,.0f}","C$10,000 minute-volume model passed; not a broker-confirmed fill"])
        accepted.append(Candidate(instrument.symbol,instrument.name,instrument.exchange,instrument.currency,score,round(spread_pct*100,2),price,round(entry,4),round(stop,4),round(target,4),round(stop_distance,4),round(avg_dollar_vol,0),round(relative_volume,2),float(flow["accumulation_score"]),str(flow["flow_label"]),float(flow["cmf"]),float(flow["adl_slope_pct"]),round(hourly_atr,4),round(gap_pct,2),shares,True,True,eligibility.evidence_url,"fresh_quote+NBBO+1h+1m",reasons,[],strategy_version,learned_probability))

    accepted.sort(key=lambda c: c.score, reverse=True)
    status = "ready" if len(accepted) >= top_n else "partial" if accepted else "blocked"
    reason = "" if accepted else "No instruments passed all eligibility, quote freshness, spread, liquidity and $10,000 fillability gates"
    return {"status":status,"block_reason":reason,"candidates":[c.to_dict() for c in accepted[:top_n]],"rejected":rejected,"quality":{"provider":provider.name,"coverage":"licensed/confirmed by configuration","fresh_quote_count":fresh_count,"hourly_bar_count":hourly_bar_count,"eligible_candidates":len(accepted),"required_candidates":top_n,"usd_cad":fx_rate,"fx_age_seconds":fx_age,"max_quote_age_seconds":cfg.max_quote_age_seconds},"assumptions":{"strategy_version":learned_model["version"] if learned_model else "1.1.0","learning_model_active":bool(learned_model),"learning_validation":learned_model.get("evaluation") if learned_model else None,"signal_timeframe":"completed 1-hour OHLCV bars","flow_proxy":"60-hour Chaikin ADL/CMF; not institution identification","entry":"recent 5-hour breakout or fresh premarket price + 0.1%","stop":"1.2 x 14-hour ATR, minimum 0.5%","target":"2R","execution_timeframe":"1-minute bars, max participation cap","max_1m_participation_pct":cfg.max_participation_pct,"paper_capital_cad":cfg.starting_capital_cad}}
