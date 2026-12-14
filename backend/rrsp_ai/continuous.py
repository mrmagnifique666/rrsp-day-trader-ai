from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone, time as dt_time
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings, settings
from .database import active_positions, connect, dashboard_summary, open_orders, history, analysis_for_session, save_candidate_outcome
from .execution import FEE_BPS_PER_SIDE, FX_BPS_PER_SIDE, SLIPPAGE_BPS_PER_SIDE, evaluate_exit_bar, simulate_10k_fill_test
from .marketdata import MarketDataError, quote_age_seconds
from .models import Instrument
from .risk import daily_loss_halt, size_cash_long
from .universe import load_universe

ET=ZoneInfo("America/Toronto")


def enqueue_paper_setups(run_id:str,session_date:str,candidates:list[dict[str,Any]],provider,cfg:Settings=settings,now:datetime|None=None)->dict[str,Any]:
    """Create internal stop-entry orders only; no broker/network order API is called."""
    current_utc=(now or datetime.now(ET)).astimezone(timezone.utc)
    if not cfg.paper_mode:return {"queued":0,"status":"blocked","reason":"Paper mode disabled"}
    if provider is None or not cfg.market_data_license_confirmed:return {"queued":0,"status":"blocked","reason":"Licensed market data is not confirmed"}
    instruments={(i.symbol,i.exchange):i for i in load_universe()}
    positions=active_positions();orders=open_orders();reserved=dashboard_summary().get("cash_cad",cfg.starting_capital_cad)
    overnight=[p for p in positions if p.get("session_date",session_date)<session_date]
    if overnight:return {"queued":0,"status":"halted_overnight_exposure","reason":"Prior-session paper position remains open; do not seed new setups until EOD cash-flat is restored","open_symbols":[p["symbol"] for p in overnight]}
    day_pnl=sum(float(t.get("net_pnl") or 0) for t in history(2000) if t.get("session_date")==session_date and t.get("status")=="closed")
    if daily_loss_halt(day_pnl,cfg.starting_capital_cad,cfg):return {"queued":0,"status":"daily_loss_halt","reason":"Daily loss limit reached; no new paper setup orders allowed"}
    occupied={x["symbol"] for x in positions+orders};slot_count=len(positions)+len(orders)
    fxq=None
    if any(c.get("currency")=="USD" for c in candidates):
        try:
            fxq=provider.usd_cad_quote();age=quote_age_seconds(fxq.get("timestamp"),current_utc)
            if age is None or age>cfg.max_quote_age_seconds:raise MarketDataError("USD/CAD quote stale")
        except Exception as exc:return {"queued":0,"status":"blocked","reason":f"Fresh FX unavailable: {exc}"}
    fx_rate=float(fxq["rate"]) if fxq else 1.0
    queued=[];rejected=[]
    for candidate in candidates:
        if slot_count>=cfg.max_positions:break
        if candidate.get("symbol") in occupied:continue
        if not candidate.get("eligible") or not candidate.get("fillable_10k"):
            rejected.append({"symbol":candidate.get("symbol"),"reason":"Eligibility/fillability gate failed"});continue
        instrument=instruments.get((candidate["symbol"],candidate["exchange"]))
        if not instrument:
            rejected.append({"symbol":candidate["symbol"],"reason":"Not in verified universe"});continue
        fx=fx_rate if instrument.currency=="USD" else 1.0
        entry=float(candidate["entry_trigger"]);stop=float(candidate["stop_loss"])
        sleeve_cash=min(reserved,cfg.max_position_cad)
        risk=size_cash_long(entry,stop,sleeve_cash,fx,cfg.starting_capital_cad,slot_count,cfg,int(candidate.get("shares_for_10k",0)))
        if not risk.allowed:
            rejected.append({"symbol":instrument.symbol,"reason":risk.reason});continue
        try:
            quote=provider.latest_quote(instrument);age=quote_age_seconds(quote.get("timestamp"),current_utc)
            if age is None or age>cfg.max_quote_age_seconds:raise MarketDataError(f"Quote stale ({age})")
            if not quote.get("bid") or not quote.get("ask") or quote["ask"]<quote["bid"]:raise MarketDataError("NBBO unavailable")
            spread=(float(quote["ask"])-float(quote["bid"]))/float(quote["price"])*100
            if spread>0.20:raise MarketDataError(f"Spread {spread:.3f}% exceeds cap")
        except Exception as exc:
            rejected.append({"symbol":instrument.symbol,"reason":str(exc)});continue
        order_id=str(uuid.uuid4());now=current_utc.isoformat()
        context={"run_id":run_id,"session_date":session_date,"candidate":candidate,"entry_trigger_local":entry,"stop_loss_local":stop,"take_profit_local":float(candidate["take_profit"]),"spread_bps":float(candidate.get("spread_bps",0)),"fx_to_cad":fx,"max_participation_pct":cfg.max_participation_pct,"commission_bps_per_side":cfg.commission_bps_per_side,"strategy_version":candidate.get("strategy_version","1.1.0"),"order_kind":"long_stop_entry_paper","flow_label":candidate.get("flow_label"),"accumulation_score":candidate.get("accumulation_score")}
        # Store the CAD-equivalent reserve in limit_price; context preserves local trigger.
        with connect() as db:
            db.execute("INSERT INTO orders(id,run_id,symbol,exchange,currency,side,requested_shares,filled_shares,limit_price,fill_price,status,reason,order_context_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(order_id,run_id,instrument.symbol,instrument.exchange,instrument.currency,"BUY_STOP_PAPER",risk.shares,0,entry*fx,None,"open","Paper setup; waiting for 1m breakout and volume confirmation",json.dumps(context,sort_keys=True),now,now))
        reserved=max(0.0,reserved-risk.notional_cad);slot_count+=1;occupied.add(instrument.symbol);queued.append({"order_id":order_id,"symbol":instrument.symbol,"shares":risk.shares,"risk_budget_cad":risk.max_loss_cad,"reserved_cad":risk.notional_cad})
    return {"status":"queued" if queued else "no_setups_queued","queued":len(queued),"orders":queued,"rejected":rejected,"paper_only":True,"live_order_sent":False}


def _close_trade(db,trade:dict[str,Any],price:float,stamp:datetime,reason:str,fx:float)->dict[str,Any]:
    qty=int(trade["qty"]);entry=float(trade["entry_price"]);gross_local=(price-entry)*qty;gross_cad=gross_local*fx
    commission=(entry*qty+price*qty)*FEE_BPS_PER_SIDE/10000*fx
    fxfee=(entry*qty+price*qty)*fx*FX_BPS_PER_SIDE/10000 if trade["currency"]=="USD" else 0.0
    total_fees=float(trade.get("fees") or 0)+commission+fxfee
    net=gross_cad-total_fees
    db.execute("UPDATE trades SET exit_price=?,exit_time=?,exit_reason=?,gross_pnl=?,fees=?,net_pnl=?,return_pct=?,status='closed' WHERE id=?",(price,stamp.isoformat(),reason,gross_cad,total_fees,net,net/(entry*qty*fx)*100 if qty else 0,trade["id"]))
    return {"trade_id":trade["id"],"symbol":trade["symbol"],"status":"closed","reason":reason,"net_pnl_cad":round(net,2)}


def monitor_paper_session(provider,cfg:Settings=settings,now:datetime|None=None)->dict[str,Any]:
    """Poll pending paper setups and open paper positions using current 1m OHLCV/NBBO."""
    now=(now or datetime.now(ET)).astimezone(ET)
    current_utc=now.astimezone(timezone.utc)
    if provider is None or not cfg.market_data_license_confirmed:return {"status":"blocked","reason":"No configured licensed market data","fills":[],"exits":[]}
    if now.weekday()>=5 or now.time()<dt_time(9,30) or now.time()>=dt_time(16,0):return {"status":"outside_regular_session","fills":[],"exits":[]}
    universe={(i.symbol,i.exchange):i for i in load_universe()};fills=[];exits=[];warnings=[]
    pending=open_orders();positions=active_positions()
    day_closed=[t for t in history(2000) if t.get("session_date")==now.date().isoformat() and t.get("status")=="closed"]
    day_pnl=sum(float(t.get("net_pnl") or 0) for t in day_closed)
    unrealized=0.0;unmarked=[]
    for position in positions:
        instrument=universe.get((position["symbol"],position["exchange"]))
        try:
            if not instrument:raise MarketDataError("Instrument missing for mark")
            quote=provider.latest_quote(instrument);age=quote_age_seconds(quote.get("timestamp"),current_utc)
            if age is None or age>cfg.max_quote_age_seconds or not quote.get("bid"):raise MarketDataError("Open-position mark stale/unavailable")
            context=json.loads(position.get("assumptions_json") or "{}")
            fx=float(context.get("fx_to_cad",1.0)) if position["currency"]=="USD" else 1.0
            unrealized+=(float(quote["bid"])-float(position["entry_price"]))*int(position["qty"])*fx
        except Exception as exc:unmarked.append({"symbol":position["symbol"],"reason":str(exc)})
    entry_halted=daily_loss_halt(day_pnl+unrealized,cfg.starting_capital_cad,cfg) or bool(unmarked)
    if entry_halted:
        with connect() as db:cancel_open_orders(db,"daily_loss_halt_or_unmarked_exposure")
        warnings.append({"reason":"Daily loss stop reached or an open position lacks a fresh mark; pending paper entries cancelled. Open positions continue to be monitored for exits.","unmarked":unmarked})
        pending=[]
    symbols={(o["symbol"],o.get("exchange","")) for o in pending}
    symbols|={(p["symbol"],p["exchange"]) for p in positions}
    cache={}
    for symbol,exchange in symbols:
        instrument=universe.get((symbol,exchange))
        if not instrument:
            warnings.append({"symbol":symbol,"reason":"Instrument absent from approved universe"});continue
        try:
            q=provider.latest_quote(instrument);age=quote_age_seconds(q.get("timestamp"),current_utc)
            if age is None or age>cfg.max_quote_age_seconds:raise MarketDataError(f"Quote stale ({age})")
            if not q.get("bid") or not q.get("ask") or q["ask"]<q["bid"]:raise MarketDataError("Executable bid/ask unavailable")
            if not q.get("is_market_open"):continue
            bars=provider.minute_bars(instrument,40)
            todays=[b for b in bars if b.timestamp.astimezone(ET).date()==now.date() and dt_time(9,30)<=b.timestamp.astimezone(ET).time()<dt_time(16,0) and b.volume>0]
            if not todays:raise MarketDataError("No current-session 1m volume bars")
            last=max(todays,key=lambda b:b.timestamp);bar_age=quote_age_seconds(last.timestamp,current_utc)
            if bar_age is None or bar_age>cfg.max_quote_age_seconds:raise MarketDataError(f"Latest minute bar stale ({bar_age})")
            cache[(symbol,exchange)]={"quote":q,"bars":sorted(todays,key=lambda b:b.timestamp),"last":last}
        except Exception as exc:
            warnings.append({"symbol":symbol,"reason":str(exc)});continue

    # Trigger paper entry orders; allow up to five consecutive bars to collect capped volume.
    for order in pending:
        order_key=(order["symbol"],order["exchange"])
        if order["side"]!="BUY_STOP_PAPER" or order_key not in cache:continue
        instrument=universe[order_key]
        ctx=json.loads(order.get("order_context_json") or "{}")
        bars=cache[order_key]["bars"]
        created=datetime.fromisoformat(order["created_at"])
        after=[b for b in bars if b.timestamp>=created]
        trigger=float(ctx["entry_trigger_local"])
        ix=next((i for i,b in enumerate(after) if b.high>=trigger),None)
        if ix is None:
            if now.time()>=dt_time(15,45):
                with connect() as db:db.execute("UPDATE orders SET status='cancelled',reason='Entry trigger not reached before EOD',updated_at=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),order["id"]))
            continue
        fillwindow=after[ix:ix+5]
        capacity=sum(math.floor(b.volume*cfg.max_participation_pct) for b in fillwindow)
        if capacity<int(order["requested_shares"]):
            if len(fillwindow)>=5 or now.time()>=dt_time(15,45):
                with connect() as db:db.execute("UPDATE orders SET status='cancelled',reason=?,updated_at=? WHERE id=?",(f"Insufficient 5-bar participation: capacity {capacity}, requested {order['requested_shares']}",datetime.now(timezone.utc).isoformat(),order["id"]))
            continue
        qty=int(order["requested_shares"]);remaining=qty;value=0.0;filled_time=None
        spread_bps=float(ctx.get("spread_bps",0));slip=SLIPPAGE_BPS_PER_SIDE/10000+spread_bps/20000
        for b in fillwindow:
            n=min(remaining,math.floor(b.volume*cfg.max_participation_pct))
            if n<=0:continue
            fillprice=max(trigger,b.open)*(1+slip);value+=n*fillprice;remaining-=n;filled_time=b.timestamp
            if remaining==0:break
        if remaining:continue
        entry=value/qty;fx=float(ctx.get("fx_to_cad",1));fees=entry*qty*cfg.commission_bps_per_side/10000*fx
        trade_id=str(uuid.uuid4());stamp=filled_time or cache[(order["symbol"],order["exchange"])]["last"].timestamp
        context={**ctx,"last_processed_bar":stamp.isoformat(),"entry_quote_timestamp":cache[(order["symbol"],order["exchange"])]["quote"]["timestamp"].isoformat(),"commission_bps_per_side":cfg.commission_bps_per_side,"slippage_bps_per_side":SLIPPAGE_BPS_PER_SIDE}
        with connect() as db:
            db.execute("UPDATE orders SET filled_shares=?,fill_price=?,status='filled',reason='Paper fill: 1m trigger + participation capacity passed',updated_at=? WHERE id=?",(qty,entry,datetime.now(timezone.utc).isoformat(),order["id"]))
            db.execute("INSERT INTO trades(id,run_id,session_date,symbol,exchange,currency,side,qty,entry_price,fees,slippage,entry_time,status,assumptions_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(trade_id,order["run_id"],ctx["session_date"],order["symbol"],exchange,instrument.currency,"long",qty,entry,fees,SLIPPAGE_BPS_PER_SIDE,stamp.isoformat(),"open",json.dumps(context,sort_keys=True)))
        fills.append({"symbol":order["symbol"],"shares":qty,"entry_price":round(entry,4),"entry_time":stamp.isoformat()})

    # Manage open paper positions from the newest unseen completed minute bars.
    for trade in active_positions():
        key=(trade["symbol"],trade["exchange"])
        if key not in cache:continue
        ctx=json.loads(trade.get("assumptions_json") or "{}")
        bars=cache[key]["bars"]
        entry_time=datetime.fromisoformat(trade["entry_time"])
        last_seen=datetime.fromisoformat(ctx["last_processed_bar"]) if ctx.get("last_processed_bar") else entry_time
        newbars=[b for b in bars if b.timestamp>last_seen and b.timestamp>entry_time]
        for b in newbars:
            exitprice,reason,ambiguity=evaluate_exit_bar({"stop_loss":ctx["stop_loss_local"],"take_profit":ctx["take_profit_local"]},b,float(ctx.get("spread_bps",0)))
            if exitprice is None:
                ctx["last_processed_bar"]=b.timestamp.isoformat()
                continue
            qty=int(trade["qty"]);capacity=math.floor(b.volume*cfg.max_participation_pct)
            if capacity<qty:
                warnings.append({"symbol":trade["symbol"],"reason":f"Exit trigger {reason} touched but 1m volume supports only {capacity}/{qty}; retained for next monitor/EOD check"})
                break
            with connect() as db:
                result=_close_trade(db,trade,exitprice,b.timestamp,reason,float(ctx.get("fx_to_cad",1)))
                db.execute("UPDATE trades SET assumptions_json=? WHERE id=?",(json.dumps({**ctx,"last_processed_bar":b.timestamp.isoformat(),"last_exit_ambiguity":ambiguity},sort_keys=True),trade["id"]))
            exits.append(result);break
        else:
            if newbars:
                ctx["last_processed_bar"]=newbars[-1].timestamp.isoformat()
                with connect() as db:db.execute("UPDATE trades SET assumptions_json=? WHERE id=?",(json.dumps(ctx,sort_keys=True),trade["id"]))
    return {"status":"monitored","timestamp":datetime.now(timezone.utc).isoformat(),"fills":fills,"exits":exits,"warnings":warnings,"open_positions":len(active_positions()),"open_orders":len(open_orders()),"live_orders_sent":False}


def finalize_continuous_session(provider,session_date:str|None=None,cfg:Settings=settings)->dict[str,Any]:
    """Score each setup's volume-based C$10k test against the session and attach its monitored paper outcome."""
    day=session_date or datetime.now(ET).date().isoformat()
    run=analysis_for_session(day)
    if not run:return {"status":"blocked","session_date":day,"reason":"No pre-open analysis was stored for this session","outcomes":[],"ten_k_fill_tested":0,"ten_k_fill_passes":0}
    if provider is None or run.get("quality",{}).get("coverage")!="licensed/confirmed by configuration":
        return {"status":"blocked","session_date":day,"run_id":run["id"],"reason":"Public-feed key/licence/coverage is not confirmed","outcomes":[],"ten_k_fill_tested":0,"ten_k_fill_passes":0}
    instruments={(i.symbol,i.exchange):i for i in load_universe()}
    saved=history(2000);orders=[]
    with connect() as db:orders=[dict(r) for r in db.execute("SELECT * FROM orders WHERE run_id=?",(run["id"],)).fetchall()]
    results=[];tested=0;passes=0
    for c in run.get("opportunities",[])[:10]:
        instrument=instruments.get((c["symbol"],c["exchange"]))
        if not instrument:
            outcome={"symbol":c["symbol"],"exchange":c["exchange"],"status":"data_unavailable","reason":"Instrument not in verified universe","fill_test":{}}
        else:
            try:
                bars=provider.minute_bars(instrument,500)
                fx=float(run.get("quality",{}).get("usd_cad",1.0)) if instrument.currency=="USD" else 1.0
                fill=simulate_10k_fill_test(c,bars,fx,cfg);tested+=1
                if fill.get("passed"):passes+=1
                trade=next((t for t in saved if t.get("run_id")==run["id"] and t.get("session_date")==day and t.get("symbol")==c["symbol"] and t.get("status") in {"closed","open"}),None)
                if trade:
                    outcome={"symbol":c["symbol"],"exchange":c["exchange"],"status":"paper_trade_closed" if trade["status"]=="closed" else "paper_trade_open","reason":trade.get("exit_reason") or "Paper position still requires verified EOD close","trade_id":trade["id"],"net_pnl_cad":trade.get("net_pnl"),"fill_test":fill}
                else:
                    order=next((o for o in orders if o["symbol"]==c["symbol"] and o.get("exchange")==c["exchange"]),None)
                    if order and order["status"]=="cancelled":reason=order.get("reason") or "Paper entry order did not fill before cancel"
                    elif not fill.get("passed"):reason=fill.get("reason","C$10k volume model failed")
                    else:reason="No monitored paper entry filled (setup was not triggered or selected)"
                    outcome={"symbol":c["symbol"],"exchange":c["exchange"],"status":"no_paper_fill" if order else "not_selected","reason":reason,"fill_test":fill}
            except Exception as exc:
                outcome={"symbol":c["symbol"],"exchange":c["exchange"],"status":"data_unavailable","reason":str(exc),"fill_test":{}}
        outcome.setdefault("symbol",c["symbol"]);outcome.setdefault("exchange",c["exchange"])
        save_candidate_outcome(run["id"],day,outcome)
        results.append(outcome)
    return {"status":"evaluated" if tested else "blocked","session_date":day,"run_id":run["id"],"outcomes":results,"ten_k_fill_tested":tested,"ten_k_fill_passes":passes,"paper_trades_closed":sum(x["status"]=="paper_trade_closed" for x in results),"paper_positions_open":len(active_positions()),"paper_orders_open":len(open_orders()),"live_orders_sent":False}
