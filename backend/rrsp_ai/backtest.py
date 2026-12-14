from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .config import settings
from .database import analysis_for_session, connect, outcomes_for_run, save_candidate_outcome
from .execution import simulate_10k_fill_test, simulate_intraday_trade
from .marketdata import quote_age_seconds
from .risk import daily_loss_halt
from .universe import load_universe

ET=ZoneInfo("America/Toronto")

def _insert_attempt(db, run_id: str, session_date: str, candidate: dict[str,Any], outcome: dict[str,Any], trade_id: str) -> None:
    now=datetime.now(timezone.utc).isoformat()
    status=outcome.get("status","rejected")
    db_status="open" if status=="liquidation_exception" else status
    fill_test=outcome.get("fill_test",{})
    qty=int(outcome.get("qty",outcome.get("filled_shares",0)) or 0)
    entry=float(outcome.get("entry_price",0) or 0)
    exit_price=float(outcome.get("exit_price",0) or 0) if outcome.get("exit_price") is not None else None
    entry_time=outcome.get("entry_time") or now
    exit_time=outcome.get("exit_time")
    assumptions={"candidate":candidate,"candidate_score":candidate.get("score"),"entry_trigger":candidate.get("entry_trigger"),"stop_loss":candidate.get("stop_loss"),"take_profit":candidate.get("take_profit"),"fx_to_cad":outcome.get("fx_to_cad",1.0),"reason":outcome.get("reason"),"fill_test":fill_test,"replay":outcome,"strategy_version":candidate.get("strategy_version","1.1.0")}
    db.execute("INSERT INTO trades(id,run_id,session_date,symbol,exchange,currency,side,qty,entry_price,exit_price,fees,slippage,gross_pnl,net_pnl,return_pct,entry_time,exit_time,exit_reason,status,assumptions_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(
        trade_id,run_id,session_date,candidate["symbol"],candidate["exchange"],candidate["currency"],"long",qty,entry,exit_price,float(outcome.get("fees_cad",0) or 0),float(outcome.get("slippage_bps_per_side",0) or 0),float(outcome.get("gross_pnl_cad",0) or 0),float(outcome.get("net_pnl_cad",0) or 0),float(outcome.get("return_on_deployed_pct",0) or 0),entry_time,exit_time,outcome.get("exit_reason"),db_status,json.dumps(assumptions,sort_keys=True)))
    side_status="filled" if qty>0 else "cancelled"
    db.execute("INSERT INTO orders(id,run_id,symbol,side,requested_shares,filled_shares,limit_price,fill_price,status,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(
        str(uuid.uuid4()),run_id,candidate["symbol"],"BUY",int(outcome.get("requested_shares",fill_test.get("requested_shares",0)) or 0),qty,candidate.get("entry_trigger"),entry or None,side_status,outcome.get("reason") or fill_test.get("reason") or status,now,now))
    if status=="closed":
        db.execute("INSERT INTO orders(id,run_id,symbol,side,requested_shares,filled_shares,limit_price,fill_price,status,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(
            str(uuid.uuid4()),run_id,candidate["symbol"],"SELL",qty,qty,candidate.get("take_profit"),exit_price,"filled",outcome.get("exit_reason") or "simulated exit",exit_time or now,exit_time or now))


def replay_session(provider, session_date: str | None = None) -> dict[str,Any]:
    date_key=session_date or datetime.now(ET).date().isoformat()
    run=analysis_for_session(date_key)
    if not run:
        return {"status":"blocked","session_date":date_key,"reason":"No saved pre-market analysis for this session","outcomes":[],"ten_k_fill_tested":0,"ten_k_fill_passes":0}
    existing=outcomes_for_run(run["id"])
    if existing and len(existing)>=len(run.get("opportunities",[])):
        return {"status":"already_replayed","session_date":date_key,"run_id":run["id"],"outcomes":existing,"ten_k_fill_tested":len(existing),"ten_k_fill_passes":sum(1 for x in existing if x["fill_test"].get("passed"))}
    candidates=run.get("opportunities",[])
    if provider is None or run.get("quality",{}).get("coverage")!="licensed/confirmed by configuration":
        return {"status":"blocked","session_date":date_key,"run_id":run["id"],"reason":"Replay requires the same configured licensed market-data source used for scanning","outcomes":[],"ten_k_fill_tested":0,"ten_k_fill_passes":0}
    instruments=load_universe(); by_symbol={(i.symbol,i.exchange):i for i in instruments}
    cash=settings.starting_capital_cad
    max_slots=settings.max_positions
    slot_cash=settings.starting_capital_cad/max_slots if max_slots else settings.starting_capital_cad
    slots_used=0
    outcomes=[];passes=0;tested=0
    for candidate in candidates[:10]:
        instrument=by_symbol.get((candidate["symbol"],candidate["exchange"]))
        if not instrument:
            outcome={"symbol":candidate["symbol"],"exchange":candidate["exchange"],"status":"rejected","reason":"Missing from eligible universe","fill_test":{}}
        else:
            try:
                bars=provider.minute_bars(instrument,500)
                fx=1.0
                if instrument.currency=="USD":
                    fxq=provider.usd_cad_quote();age=quote_age_seconds(fxq.get("timestamp"))
                    if age is None or age>settings.max_quote_age_seconds: raise RuntimeError("USD/CAD quote stale at replay time")
                    fx=float(fxq["rate"])
                fill=simulate_10k_fill_test(candidate,bars,fx,settings)
                tested+=1
                if fill.get("passed"): passes+=1
                if not fill.get("passed"):
                    outcome={"symbol":candidate["symbol"],"exchange":candidate["exchange"],"status":"unfilled","reason":fill.get("reason","C$10,000 order did not fill"),"fill_test":fill,"filled_shares":fill.get("filled_shares",0),"requested_shares":fill.get("requested_shares",0)}
                elif daily_loss_halt(cash-settings.starting_capital_cad,settings.starting_capital_cad,settings):
                    outcome={"symbol":candidate["symbol"],"exchange":candidate["exchange"],"status":"rejected","reason":"Daily loss stop reached; no further entries","fill_test":fill}
                elif slots_used>=max_slots:
                    outcome={"symbol":candidate["symbol"],"exchange":candidate["exchange"],"status":"not_selected","reason":f"Portfolio cap: {max_slots} risk-sized paper slots; candidate kept in ranked research list","fill_test":fill}
                else:
                    trade=simulate_intraday_trade(candidate,bars,min(cash,slot_cash),fx,settings,0)
                    trade["fill_test"]=fill
                    trade.setdefault("reason",trade.get("exit_reason"))
                    if trade.get("status") in {"closed","liquidation_exception"}:
                        slots_used+=1
                    if trade.get("status")=="closed":
                        cash+=float(trade.get("net_pnl_cad",0))
                    outcome=trade
            except Exception as exc:
                outcome={"symbol":candidate["symbol"],"exchange":candidate["exchange"],"status":"rejected","reason":f"Replay data/quality error: {exc}","fill_test":{}}
        outcome.setdefault("symbol",candidate["symbol"]);outcome.setdefault("exchange",candidate["exchange"])
        outcome["trade_id"]=str(uuid.uuid4())
        with connect() as db:
            _insert_attempt(db,run["id"],date_key,candidate,outcome,outcome["trade_id"])
        save_candidate_outcome(run["id"],date_key,outcome)
        outcomes.append(outcome)
    return {"status":"complete" if outcomes else "blocked","session_date":date_key,"run_id":run["id"],"outcomes":outcomes,"ten_k_fill_tested":tested,"ten_k_fill_passes":passes,"portfolio_slots_used":slots_used,"portfolio_slot_limit":max_slots,"cash_after_simulation_cad":round(cash,2),"capital_allocation_assumption":f"At most {max_slots} simultaneous paper sleeves, each capped at C${slot_cash:,.2f}; actual overlap is not inferred from separate replay bars."}
