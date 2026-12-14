from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import settings
from .continuous import enqueue_paper_setups, finalize_continuous_session, monitor_paper_session
from .database import analysis_for_session, connect, dashboard_summary, history, init_db, latest_analysis, list_reports, open_orders, active_positions, outcomes_for_run, save_analysis
from .execution import cancel_open_orders, simulate_intraday_trade
from .learning import evaluate_learning, load_active_model, refresh_learning
from .marketdata import MarketDataError, TwelveDataProvider, quote_age_seconds
from .reporting import build_daily_report, persist_daily_report
from .risk import daily_loss_halt
from .scheduler import DailyScheduler, market_closes, next_session
from .screening import screen_market
from .universe import load_universe

log = logging.getLogger("rrsp_ai")
ET = ZoneInfo("America/Toronto")
app = FastAPI(title="RRSP DAY TRADER AI", version="0.4.0", description="Local paper-trading research platform; no live order routes.")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


def provider_or_none():
    if settings.market_data_provider != "twelvedata" or not settings.market_data_api_key:
        return None
    try: return TwelveDataProvider(settings.market_data_api_key)
    except Exception: return None


def local_session_date(after_hours: bool = False) -> date:
    now=datetime.now(ET)
    today=now.date()
    sessions=market_closes(today)
    close=max((stamp for _,stamp in sessions),default=None)
    if after_hours or not sessions or (close and now>=close):
        return next_session(today) or today
    return today


def scan_and_store(label: str = "manual") -> dict[str, Any]:
    provider = provider_or_none()
    instruments = load_universe()
    learned_model=load_active_model()
    result = screen_market(provider, instruments, settings, learned_model=learned_model)
    session_date = local_session_date(after_hours=label == "after_hours_next_session")
    run_id = str(uuid.uuid4())
    run = {"id":run_id,"session_date":session_date.isoformat(),"created_at":datetime.now(timezone.utc).isoformat(),"status":result["status"],"source":provider.name if provider else "unconfigured","strategy_version":result.get("assumptions",{}).get("strategy_version","1.1.0"),"assumptions":result.get("assumptions",{}),"quality":result.get("quality",{}) | {"block_reason":result.get("block_reason"),"scheduler_label":label}}
    save_analysis(run, result.get("candidates", []))
    paper_setups={"queued":0,"status":"no_verified_candidates"}
    now_et=datetime.now(ET)
    if result.get("candidates") and session_date==now_et.date() and now_et.time()<datetime.strptime("15:30","%H:%M").time() and label!="after_hours_next_session":
        paper_setups=enqueue_paper_setups(run_id,session_date.isoformat(),result["candidates"],provider,settings)
    return {**run, **result, "paper_setups":paper_setups}


def create_report(label: str = "manual", session_date: str | None = None, replay_data: dict[str,Any] | None = None) -> dict[str, Any]:
    current_date = session_date or datetime.now(ET).date().isoformat()
    run = analysis_for_session(current_date)
    trades = [t for t in history(1000) if t.get("session_date") == current_date]
    positions = active_positions()
    orders = open_orders()
    data_quality = (run or {}).get("quality", {})
    assumptions = (run or {}).get("assumptions", {})
    outcomes = outcomes_for_run(run["id"]) if run else []
    ten_k_tested = sum(bool(x.get("fill_test")) for x in outcomes)
    ten_k_passes = sum(bool(x.get("fill_test",{}).get("passed")) for x in outcomes)
    candidate_count = len((run or {}).get("opportunities", []))
    replay_summary={k:replay_data.get(k) for k in ("status","portfolio_slots_used","portfolio_slot_limit","capital_allocation_assumption")} if replay_data else {}
    learning_summary=evaluate_learning(history(5000))
    report = build_daily_report(current_date, settings.starting_capital_cad, trades, len(positions), len(orders), data_quality, assumptions | {"report_trigger":label,"candidate_outcomes":outcomes,"replay_summary":replay_summary,"learning_summary":learning_summary}, candidate_count, ten_k_tested, ten_k_passes)
    with connect() as db:
        payload = persist_daily_report(report, (run or {}).get("id"), db)
    return payload


def eod_liquidate() -> dict[str, Any]:
    provider = provider_or_none()
    closed: list[str] = []
    exceptions: list[dict[str, str]] = []
    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        cancelled = cancel_open_orders(db)
        rows = db.execute("SELECT * FROM trades WHERE status='open'").fetchall()
        for row in rows:
            trade = dict(row)
            try:
                if provider is None or not settings.market_data_license_confirmed:
                    raise MarketDataError("No confirmed market-data feed for EOD liquidation")
                instrument = next((i for i in load_universe() if i.symbol == trade["symbol"] and i.exchange == trade["exchange"]), None)
                if instrument is None: raise MarketDataError("Instrument missing from verified universe")
                quote = provider.latest_quote(instrument)
                age = quote_age_seconds(quote.get("timestamp"))
                if age is None or age > settings.max_quote_age_seconds: raise MarketDataError(f"EOD quote stale/missing ({age})")
                bid = quote.get("bid")
                if not bid or bid <= 0: raise MarketDataError("Executable bid unavailable")
                bars=provider.minute_bars(instrument,120)
                session_day=datetime.now(ET).date()
                close_bars=[b for b in bars if b.timestamp.astimezone(ET).date()==session_day and b.timestamp.astimezone(ET).time()>=datetime.strptime("15:45","%H:%M").time() and b.volume>0]
                if not close_bars: raise MarketDataError("No closing-session minute bar for executable volume verification")
                last_bar=max(close_bars,key=lambda b:b.timestamp)
                bar_age=quote_age_seconds(last_bar.timestamp)
                if bar_age is None or bar_age>settings.max_quote_age_seconds: raise MarketDataError(f"Closing-session volume bar stale/missing ({bar_age})")
                max_exit_shares=int(last_bar.volume*settings.max_participation_pct)
                if max_exit_shares<int(trade["qty"]): raise MarketDataError(f"Closing bar supports {max_exit_shares}/{trade['qty']} shares at participation limit")
                assumptions = json.loads(trade.get("assumptions_json") or "{}")
                fx = float(assumptions.get("fx_to_cad", 1.0)) if trade["currency"] == "USD" else 1.0
                qty = int(trade["qty"])
                exit_price = float(bid)
                gross_local = (exit_price - float(trade["entry_price"])) * qty
                gross_cad = gross_local * fx
                fee_cad = exit_price * qty * settings.commission_bps_per_side / 10000 * fx
                if trade["currency"] == "USD": fee_cad += exit_price * qty * fx * settings.fx_conversion_bps_per_side / 10000
                total_fees = float(trade["fees"] or 0) + fee_cad
                net = gross_cad - total_fees
                db.execute("UPDATE trades SET exit_price=?,exit_time=?,exit_reason='forced_eod_liquidation',gross_pnl=?,fees=?,net_pnl=?,return_pct=?,status='closed' WHERE id=?",(exit_price,now,gross_cad,total_fees,net,net/(float(trade['entry_price'])*qty*fx)*100 if qty else 0,trade["id"]))
                closed.append(trade["id"])
            except Exception as exc:
                exceptions.append({"trade_id":trade["id"],"symbol":trade["symbol"],"reason":str(exc)})
        remaining_positions = int(db.execute("SELECT count(*) FROM trades WHERE status='open'").fetchone()[0])
        remaining_orders = int(db.execute("SELECT count(*) FROM orders WHERE status IN ('open','partial')").fetchone()[0])
    return {"cancelled_orders":cancelled,"closed_trade_ids":closed,"exceptions":exceptions,"open_positions":remaining_positions,"open_orders":remaining_orders,"zero_inventory":remaining_positions == 0 and remaining_orders == 0 and not exceptions}


async def scheduled_scan(label: str) -> None:
    result=await asyncio.to_thread(scan_and_store,label)
    log.info("Scheduled scan %s: %s candidates=%s block=%s paper_orders=%s",label,result["status"],len(result["candidates"]),result.get("block_reason"),result.get("paper_setups",{}).get("queued",0))

async def scheduled_eod(label: str) -> None:
    result=await asyncio.to_thread(eod_liquidate)
    log.info("Scheduled EOD %s: %s",label,result)

async def scheduled_report(label: str) -> None:
    session_date=datetime.now(ET).date().isoformat()
    replay=await asyncio.to_thread(finalize_continuous_session,provider_or_none(),session_date,settings)
    learned=await asyncio.to_thread(refresh_learning)
    replay["learning_update"]=learned
    report=await asyncio.to_thread(create_report,label,session_date,replay)
    log.info("Scheduled report %s: paper=%s fills=%s/%s closed=%s learn=%s status=%s",label,replay.get("status"),replay.get("ten_k_fill_passes"),replay.get("ten_k_fill_tested"),replay.get("paper_trades_closed"),learned.get("model_status"),report.get("status"))

async def scheduled_monitor(label: str) -> None:
    result=await asyncio.to_thread(monitor_paper_session,provider_or_none(),settings)
    if result.get("fills") or result.get("exits") or result.get("warnings"):
        log.info("Paper monitor %s: fills=%s exits=%s warnings=%s",label,len(result.get("fills",[])),len(result.get("exits",[])),len(result.get("warnings",[])))

scheduler = DailyScheduler(scheduled_scan, scheduled_eod, scheduled_report, scheduled_monitor)

@app.on_event("startup")
async def startup():
    init_db()
    if settings.scheduler_enabled:
        scheduler.start()

@app.on_event("shutdown")
async def shutdown():
    await scheduler.stop()

@app.get("/api/health")
def health():
    cal = market_closes(datetime.now(ET).date())
    return {"ok":True,"app":"RRSP DAY TRADER AI","version":"0.4.0","mode":"paper_only","live_orders_enabled":False,"database":"sqlite","calendar_available":bool(cal) or datetime.now(ET).weekday() >= 5}

@app.get("/api/status")
def status():
    provider = provider_or_none()
    now = datetime.now(ET)
    return {"mode":"PAPER SIMULATION","live_trading":False,"live_orders_enabled":False,"provider":provider.name if provider else "Not configured","api_key_configured":bool(settings.market_data_api_key),"license_confirmed":settings.market_data_license_confirmed,"data_state":"READY FOR API TESTS" if provider and settings.market_data_license_confirmed else "BLOCKED — feed/key/licence not confirmed","quote_max_age_seconds":settings.max_quote_age_seconds,"starting_capital_cad":settings.starting_capital_cad,"risk_per_trade_pct":settings.risk_per_trade_pct,"max_daily_loss_pct":settings.max_daily_loss_pct,"max_positions":settings.max_positions,"min_position_cad":settings.min_position_cad,"max_position_cad":settings.max_position_cad,"commission_bps_per_side":settings.commission_bps_per_side,"fx_conversion_bps_per_side":settings.fx_conversion_bps_per_side,"max_participation_pct":settings.max_participation_pct,"scheduler_enabled":settings.scheduler_enabled,"calendar_available":bool(market_closes(now.date())),"local_time":now.isoformat(),"next_session":(next_session(now.date()) or now.date()).isoformat()}

@app.get("/api/dashboard")
def dashboard():
    positions=active_positions();provider=provider_or_none()
    for position in positions:
        position["mark_price"]=None;position["unrealized_pnl_cad"]=None;position["mark_quality"]="unavailable"
        if provider is None or not settings.market_data_license_confirmed:continue
        instrument=next((i for i in load_universe() if i.symbol==position["symbol"] and i.exchange==position["exchange"]),None)
        if not instrument:continue
        try:
            quote=provider.latest_quote(instrument);age=quote_age_seconds(quote.get("timestamp"))
            if age is None or age>settings.max_quote_age_seconds or not quote.get("bid"):continue
            ctx=json.loads(position.get("assumptions_json") or "{}")
            fx=float(ctx.get("fx_to_cad",1.0)) if position["currency"]=="USD" else 1.0
            position["mark_price"]=float(quote["bid"])
            position["unrealized_pnl_cad"]=round((float(quote["bid"])-float(position["entry_price"]))*int(position["qty"])*fx,2)
            position["mark_age_seconds"]=age;position["mark_quality"]="fresh bid; not a confirmed exit"
        except Exception as exc:position["mark_quality"]=f"unavailable: {exc}"
    return {"account":dashboard_summary(),"analysis":latest_analysis(),"reports":list_reports(10),"positions":positions,"orders":open_orders()}

@app.get("/api/universe")
def universe():
    return [{"symbol":i.symbol,"name":i.name,"exchange":i.exchange,"currency":i.currency,"security_type":i.security_type,"rrsp_general_rule_status":"listed-common-share rule; check instrument-specific exceptions","broker_status":"unverified" if i.broker_approved is None else "approved" if i.broker_approved else "not approved"} for i in load_universe()]

@app.get("/api/analysis/latest")
def analysis_latest():
    return latest_analysis() or {"status":"not_run","opportunities":[],"quality":{"coverage":"unverified"},"block_reason":"Run the pre-market scan; market-data credentials are not configured by default."}

@app.post("/api/analysis/run")
def run_analysis():
    return scan_and_store("manual")

@app.get("/api/opportunities")
def opportunities():
    run = latest_analysis()
    return {"run_id":run["id"] if run else None,"session_date":run["session_date"] if run else None,"items":run.get("opportunities",[]) if run else [],"status":run.get("status","not_run") if run else "not_run","quality":run.get("quality",{}) if run else {}}

@app.get("/api/market/overview")
def market_overview():
    now = datetime.now(ET)
    sessions = market_closes(now.date())
    return {"as_of":now.isoformat(),"timezone":"America/Toronto","markets":[{"exchange":x,"state":"OPEN" if any(name==x and now<close for name,close in sessions) and now.time()>=__import__('datetime').time(9,30) else "CLOSED / PRE-MARKET","close":close.isoformat()} for x,close in sessions],"global_indices":"Unavailable until a licensed quote feed is configured","fx":"Fresh USD/CAD quote required for U.S. candidate sizing"}

@app.get("/api/instrument/{symbol}")
def instrument_detail(symbol: str):
    key=symbol.upper()
    run=latest_analysis()
    candidate=next((x for x in (run or {}).get("opportunities",[]) if x["symbol"].upper()==key),None)
    trades=[x for x in history(1000) if x["symbol"].upper()==key]
    if candidate is None and not trades: raise HTTPException(404,"No saved analysis or trades for this symbol")
    return {"candidate":candidate,"trades":trades,"analysis_id":(run or {}).get("id")}

@app.get("/api/history")
def history_api(limit: int = 250):
    return {"items":history(max(1,min(1000,limit)))}

@app.get("/api/reports")
def reports_api(limit: int = 90):
    return {"items":list_reports(max(1,min(365,limit)))}

@app.post("/api/eod/liquidate")
def eod_api():
    liquidation=eod_liquidate()
    session_date=datetime.now(ET).date().isoformat()
    outcomes=finalize_continuous_session(provider_or_none(),session_date,settings)
    learned=refresh_learning();outcomes["learning_update"]=learned
    report=create_report("manual_eod",session_date,outcomes)
    return {"liquidation":liquidation,"outcomes":outcomes,"report":report}

@app.post("/api/session/finalize")
def session_finalize_api():
    if not settings.paper_mode: raise HTTPException(403,"Paper mode is required")
    session_date=datetime.now(ET).date().isoformat()
    outcomes=finalize_continuous_session(provider_or_none(),session_date,settings)
    learned=refresh_learning();outcomes["learning_update"]=learned
    report=create_report("manual_session_finalize",session_date,outcomes)
    return {"outcomes":outcomes,"report":report}

@app.post("/api/paper/replay/{symbol}")
def paper_replay(symbol: str):
    if not settings.paper_mode: raise HTTPException(403,"Paper mode is required; live orders are not implemented")
    provider=provider_or_none()
    if provider is None or not settings.market_data_license_confirmed: raise HTTPException(503,"Replay requires a configured, licensed market data source")
    run=latest_analysis()
    candidate=next((x for x in (run or {}).get("opportunities",[]) if x["symbol"].upper()==symbol.upper()),None)
    if candidate is None: raise HTTPException(404,"Symbol is not in the latest fully screened candidate list")
    session_date=datetime.now(ET).date().isoformat()
    day_trades=[t for t in history(1000) if t.get("session_date")==session_date and t.get("status")=="closed"]
    day_pnl=sum(float(t.get("net_pnl") or 0) for t in day_trades)
    if daily_loss_halt(day_pnl,settings.starting_capital_cad,settings): raise HTTPException(409,"Daily loss stop reached; no further entries")
    if any(t.get("session_date")==session_date and t.get("symbol")==candidate["symbol"] and t.get("status")=="closed" for t in history(1000)): raise HTTPException(409,"This symbol already has a paper replay for today's session")
    instrument=next((x for x in load_universe() if x.symbol==candidate["symbol"] and x.exchange==candidate["exchange"]),None)
    if not instrument: raise HTTPException(409,"Instrument missing from the verified universe")
    bars=provider.minute_bars(instrument,500)
    fx=1.0
    if instrument.currency=="USD":
        fx_data=provider.usd_cad_quote()
        age=quote_age_seconds(fx_data.get("timestamp"))
        if age is None or age>settings.max_quote_age_seconds: raise HTTPException(409,"USD/CAD quote is stale")
        fx=float(fx_data["rate"])
    trade=simulate_intraday_trade(candidate,bars,dashboard_summary()["cash_cad"],fx,settings,len(active_positions()))
    return {"mode":"isolated_paper_backtest","account_updated":False,"live_order_sent":False,"trade":trade,"note":"This counterfactual replay is not mixed into continuous paper account P&L."}

@app.get("/api/strategy/evaluation")
def strategy_evaluation():
    learning=evaluate_learning(history(5000))
    closed=[t for t in history(5000) if t.get("status")=="closed"]
    wins=[float(t.get("net_pnl") or 0) for t in closed if float(t.get("net_pnl") or 0)>0]
    losses=[float(t.get("net_pnl") or 0) for t in closed if float(t.get("net_pnl") or 0)<=0]
    return {**learning,"closed_trades":len(closed),"win_rate_pct":round(len(wins)/len(closed)*100,2) if closed else None,"net_pnl_cad":round(sum(float(t.get("net_pnl") or 0) for t in closed),2),"average_win_cad":round(sum(wins)/len(wins),2) if wins else None,"average_loss_cad":round(sum(losses)/len(losses),2) if losses else None,"evaluation":learning.get("model_status"),"auto_strategy_changes":False,"active_model":bool(load_active_model()),"disclaimer":"Paper-only statistical learning. At least 50 closed trades plus a chronological holdout improvement are required before learned weights affect future paper rankings."}

# Serve the production-built React app from the same local origin when available.
frontend_dist=Path(__file__).resolve().parents[2]/"frontend"/"dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=frontend_dist,html=True), name="frontend")
