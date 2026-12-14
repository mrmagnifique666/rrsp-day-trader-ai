from __future__ import annotations

from datetime import datetime, timezone, time as dt_time
from math import floor
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings, settings
from .models import Bar
from .risk import size_cash_long

ET = ZoneInfo("America/Toronto")
FEE_BPS_PER_SIDE = settings.commission_bps_per_side
SLIPPAGE_BPS_PER_SIDE = 5.0
FX_BPS_PER_SIDE = settings.fx_conversion_bps_per_side


def _regular_bars_for_latest_session(bars: list[Bar]) -> list[Bar]:
    if not bars: return []
    session = max(b.timestamp.astimezone(ET).date() for b in bars)
    return [b for b in bars if b.timestamp.astimezone(ET).date()==session and b.volume>0 and dt_time(9,30)<=b.timestamp.astimezone(ET).time()<=dt_time(16,0)]


def simulate_10k_fill_test(candidate: dict[str, Any], bars: list[Bar], fx_to_cad: float = 1.0,
                           cfg: Settings = settings, fill_window_minutes: int = 5) -> dict[str, Any]:
    """Replay a C$10,000 cash order across up to five one-minute bars after trigger."""
    regular=_regular_bars_for_latest_session(bars)
    fx=fx_to_cad if candidate.get("currency")=="USD" else 1.0
    entry=float(candidate["entry_trigger"])
    budget=10000.0
    slip=SLIPPAGE_BPS_PER_SIDE/10000+float(candidate.get("spread_bps",0))/20000
    fx_cost_rate=FX_BPS_PER_SIDE/10000 if candidate.get("currency")=="USD" else 0.0
    entry_cost_per_share=entry*fx*(1+slip+FEE_BPS_PER_SIDE/10000+fx_cost_rate)
    requested=floor(budget/entry_cost_per_share) if entry_cost_per_share>0 else 0
    trigger_ix=next((i for i,b in enumerate(regular) if b.high>=entry),None)
    if trigger_ix is None:
        return {"passed":False,"reason":"Entry trigger never reached","requested_shares":requested,"filled_shares":0,"invested_cad":0.0,"fill_bars":0}
    slip=SLIPPAGE_BPS_PER_SIDE/10000+float(candidate.get("spread_bps",0))/20000
    filled=0; notional_local=0.0; used=0
    for b in regular[trigger_ix:trigger_ix+fill_window_minutes]:
        if b.timestamp.astimezone(ET).time()>dt_time(15,30): break
        capacity=floor(b.volume*cfg.max_participation_pct)
        qty=min(max(0,capacity),requested-filled)
        if qty<=0: continue
        price=max(entry,b.open)*(1+slip)
        notional_local+=qty*price
        filled+=qty;used+=1
        if filled>=requested: break
    invested_cad=notional_local*fx
    passed=requested>0 and filled==requested and invested_cad>=budget*0.90 and invested_cad<=budget*1.001
    if filled<requested: reason=f"Partial/zero fill: {filled}/{requested} shares within {fill_window_minutes} minutes at {cfg.max_participation_pct:.1%} participation"
    elif invested_cad<budget*.90: reason=f"Whole-share size uses only C${invested_cad:,.0f} of C$10,000"
    elif invested_cad>budget*1.001: reason="Cash cap exceeded after price/slippage"
    else: reason="C$10,000 cash order filled within participation and cost limits"
    return {"passed":passed,"reason":reason,"requested_shares":requested,"filled_shares":filled,"invested_cad":round(invested_cad,2),"fill_bars":used,"fill_window_minutes":fill_window_minutes,"participation_pct":cfg.max_participation_pct,"fx_to_cad":fx}


def simulate_intraday_trade(candidate: dict[str, Any], bars: list[Bar], cash_cad: float,
                            fx_to_cad: float = 1.0, cfg: Settings = settings,
                            open_positions: int = 0) -> dict[str, Any]:
    """Conservative bar replay. This simulates cash-only paper execution, never a live order."""
    regular=_regular_bars_for_latest_session(bars)
    if len(regular)<60:
        return {"status":"rejected","reason":"Insufficient regular-session minute bars","symbol":candidate["symbol"]}
    entry_trigger=float(candidate["entry_trigger"]); stop=float(candidate["stop_loss"]); target=float(candidate["take_profit"])
    fx=fx_to_cad if candidate.get("currency")=="USD" else 1.0
    entry_ix=next((i for i,b in enumerate(regular) if b.high>=entry_trigger),None)
    if entry_ix is None:
        return {"status":"unfilled","reason":"Entry trigger was never reached","symbol":candidate["symbol"],"requested_shares":int(candidate.get("shares_for_10k",0)),"filled_shares":0,"fill_test":simulate_10k_fill_test(candidate,bars,fx_to_cad,cfg)}
    slip=SLIPPAGE_BPS_PER_SIDE/10000+float(candidate.get("spread_bps",0))/20000
    entry_window=[]
    for b in regular[entry_ix:entry_ix+5]:
        if b.timestamp.astimezone(ET).time()>dt_time(15,30): break
        entry_window.append(b)
    max_entry_shares=sum(floor(b.volume*cfg.max_participation_pct) for b in entry_window)
    risk=size_cash_long(entry_trigger,stop,cash_cad,fx,cfg.starting_capital_cad,open_positions,cfg,max_entry_shares)
    if not risk.allowed:
        return {"status":"rejected","reason":risk.reason,"symbol":candidate["symbol"],"requested_shares":0,"filled_shares":0}
    requested=min(risk.shares,int(candidate.get("shares_for_10k",risk.shares)))
    fill_shares=0; fill_notional=0.0; entry_time=None; used=0
    for b in entry_window:
        cap=floor(b.volume*cfg.max_participation_pct)
        qty=min(max(0,cap),requested-fill_shares)
        if qty<=0: continue
        fill_price=max(entry_trigger,b.open)*(1+slip)
        cash_cost_rate=FEE_BPS_PER_SIDE/10000+(FX_BPS_PER_SIDE/10000 if candidate.get("currency")=="USD" else 0.0)
        if (fill_notional+qty*fill_price)*fx*(1+cash_cost_rate)>cash_cad:
            qty=min(qty,floor(max(0,cash_cad/(fx*(1+cash_cost_rate))-fill_notional)/fill_price))
        if qty<=0: continue
        if entry_time is None: entry_time=b.timestamp
        fill_notional+=qty*fill_price;fill_shares+=qty;used+=1
        if fill_shares>=requested: break
    if fill_shares<1:
        return {"status":"unfilled","reason":"No shares filled within the 5-minute participation window","symbol":candidate["symbol"],"requested_shares":requested,"filled_shares":0}
    shares=fill_shares;entry_price=fill_notional/fill_shares
    remaining=[b for b in regular if b.timestamp>entry_time]
    exit_price=None;exit_time=None;exit_reason=None;ambiguity=None
    for b in remaining:
        hit_stop=b.low<=stop;hit_target=b.high>=target
        if not hit_stop and not hit_target: continue
        if floor(b.volume*cfg.max_participation_pct)<shares:
            continue
        if hit_stop:
            exit_price=min(stop,b.open)*(1-slip);exit_reason="stop_loss_ambiguous_bar_stop_first" if hit_target else "stop_loss"
            if hit_target: ambiguity="Stop and target both touched in one minute; stop assumed first."
        else:
            exit_price=max(target,b.open)*(1-SLIPPAGE_BPS_PER_SIDE/10000);exit_reason="take_profit"
        exit_time=b.timestamp;break
    if exit_price is None:
        eod_bars=[b for b in regular if dt_time(15,55)<=b.timestamp.astimezone(ET).time()<=dt_time(16,0)]
        if not eod_bars:
            return {"status":"liquidation_exception","reason":"No verified 15:55–16:00 bars; position cannot be marked closed","symbol":candidate["symbol"],"requested_shares":requested,"filled_shares":shares,"entry_price":entry_price,"entry_time":entry_time.isoformat(),"open_shares":shares,"fill_test":simulate_10k_fill_test(candidate,bars,fx_to_cad,cfg)}
        capacity=sum(floor(b.volume*cfg.max_participation_pct) for b in eod_bars)
        if capacity<shares:
            return {"status":"liquidation_exception","reason":f"EOD participation supports {capacity}/{shares} shares; remainder remains open","symbol":candidate["symbol"],"requested_shares":requested,"filled_shares":shares,"entry_price":entry_price,"entry_time":entry_time.isoformat(),"open_shares":shares-capacity,"fill_test":simulate_10k_fill_test(candidate,bars,fx_to_cad,cfg)}
        # Conservative close at the volume-weighted final-session bar close minus spread/slippage.
        qty_left=shares; value=0.0
        for b in eod_bars:
            q=min(qty_left,floor(b.volume*cfg.max_participation_pct))
            if q<=0: continue
            value+=q*b.close;qty_left-=q
            if qty_left==0: exit_time=b.timestamp;break
        exit_price=(value/shares)*(1-slip);exit_reason="forced_eod_liquidation"
    fees_local=(entry_price*shares+exit_price*shares)*FEE_BPS_PER_SIDE/10000
    fx_cost=(entry_price*shares+exit_price*shares)*fx*FX_BPS_PER_SIDE/10000 if candidate.get("currency")=="USD" else 0.0
    gross=(exit_price-entry_price)*shares*fx;fees=fees_local*fx+fx_cost;net=gross-fees;invested=entry_price*shares*fx
    fill_test=simulate_10k_fill_test(candidate,bars,fx_to_cad,cfg)
    return {"status":"closed","symbol":candidate["symbol"],"exchange":candidate["exchange"],"currency":candidate["currency"],"side":"long","qty":shares,"requested_shares":requested,"filled_shares":shares,"unfilled_shares":max(0,requested-shares),"entry_price":round(entry_price,6),"exit_price":round(exit_price,6),"entry_time":entry_time.isoformat(),"exit_time":exit_time.isoformat(),"exit_reason":exit_reason,"gross_pnl_cad":round(gross,2),"fees_cad":round(fees,2),"net_pnl_cad":round(net,2),"return_on_deployed_pct":round(net/invested*100,4) if invested else 0.0,"capital_deployed_cad":round(invested,2),"risk_budget_cad":round(risk.max_loss_cad,2),"fx_to_cad":fx,"slippage_bps_per_side":SLIPPAGE_BPS_PER_SIDE,"fee_bps_per_side":FEE_BPS_PER_SIDE,"fx_bps_per_side":FX_BPS_PER_SIDE,"max_participation_pct":cfg.max_participation_pct,"open_shares_eod":0,"ambiguity_note":ambiguity,"entry_fill_bars":used,"fill_test":fill_test}


def cancel_open_orders(db, reason: str = "end_of_day_cancel") -> int:
    now = datetime.now(timezone.utc).isoformat()
    cursor = db.execute("UPDATE orders SET status='cancelled',reason=?,updated_at=? WHERE status IN ('open','partial')", (reason, now))
    return cursor.rowcount


def evaluate_exit_bar(position: dict[str, Any], bar: Bar, spread_bps: float = 0) -> tuple[float | None, str | None, str | None]:
    stop=float(position["stop_loss"]);target=float(position["take_profit"]);slip=SLIPPAGE_BPS_PER_SIDE/10000+spread_bps/20000
    hit_stop,hit_target=bar.low<=stop,bar.high>=target
    if hit_stop:return min(stop,bar.open)*(1-slip),"stop_loss_ambiguous_bar_stop_first" if hit_target else "stop_loss","Both stop and target touched; conservative stop-first assumption." if hit_target else None
    if hit_target:return max(target,bar.open)*(1-SLIPPAGE_BPS_PER_SIDE/10000),"take_profit",None
    return None,None,None
