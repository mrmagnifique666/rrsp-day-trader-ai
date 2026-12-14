from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .models import DailyReport


def build_daily_report(session_date: str, capital_start: float, trades: list[dict[str, Any]],
                       open_positions_eod: int, open_orders_eod: int,
                       data_quality: dict[str, Any], assumptions: dict[str, Any],
                       top_candidates_count: int, ten_k_fill_tested: int = 0,
                       ten_k_fill_passes: int = 0, required_candidates: int = 10) -> DailyReport:
    closed = [t for t in trades if t.get("status") == "closed"]
    unfilled = [t for t in trades if t.get("status") in {"unfilled", "rejected"}]
    candidate_outcomes=assumptions.get("candidate_outcomes",[]) if isinstance(assumptions,dict) else []
    missed_candidates=sum(1 for o in candidate_outcomes if o.get("status") in {"no_paper_fill","not_selected","data_unavailable","unfilled","rejected"})
    unfilled_total=len(unfilled)+missed_candidates
    exceptions = [t for t in trades if t.get("status") == "liquidation_exception"]
    deployed = sum(float(t.get("capital_deployed_cad", 0)) for t in closed)
    gross = sum(float(t.get("gross_pnl_cad", 0)) for t in closed)
    fees = sum(float(t.get("fees_cad", 0)) for t in closed)
    net = sum(float(t.get("net_pnl_cad", 0)) for t in closed)
    wins = sum(float(t.get("net_pnl_cad", 0)) > 0 for t in closed)
    losses = sum(float(t.get("net_pnl_cad", 0)) <= 0 for t in closed)
    cash_eod = capital_start + net
    no_overnight = open_positions_eod == 0 and open_orders_eod == 0 and not exceptions
    feed_good = data_quality.get("coverage") in {"licensed/confirmed by configuration", "fixture_test_only"}
    ten_candidates = top_candidates_count >= required_candidates
    fill_test_passed = ten_k_fill_passes >= 1
    status = "complete" if no_overnight and feed_good and ten_candidates and fill_test_passed and bool(closed) else "incomplete"
    notes = []
    if not feed_good: notes.append("Market-data licence/coverage is not confirmed; figures are not actionable.")
    if not ten_candidates: notes.append(f"Only {top_candidates_count}/{required_candidates} tradeable candidates passed all gates.")
    if ten_k_fill_passes < 1: notes.append("No C$10,000 notional volume-based simulation passed; session is not counted as complete.")
    elif ten_k_fill_passes < ten_k_fill_tested: notes.append(f"C$10,000 volume-based simulation: {ten_k_fill_passes}/{ten_k_fill_tested} candidates passed; this is not a broker-confirmed fill.")
    if open_orders_eod: notes.append(f"EOD invariant failed: {open_orders_eod} open orders remain.")
    if open_positions_eod or exceptions: notes.append(f"EOD liquidation exception: {open_positions_eod} positions remain open or could not be verified closed.")
    if not closed: notes.append("No simulated trade closed; return is not evidence of profitability.")
    summaries = [{k:t.get(k) for k in ("symbol","exchange","currency","qty","entry_price","exit_price","exit_reason","capital_deployed_cad","gross_pnl_cad","fees_cad","net_pnl_cad","return_on_deployed_pct","status","reason","fill_test")} for t in trades]
    return DailyReport(session_date, status, round(capital_start,2), round(deployed,2), round(gross,2), round(fees,2), round(net,2), round(net/deployed*100,4) if deployed else 0.0, round(net/capital_start*100,4) if capital_start else 0.0, wins, losses, unfilled_total, ten_k_fill_tested, ten_k_fill_passes, open_positions_eod, open_orders_eod, round(cash_eod,2), "verified" if feed_good else "unverified", assumptions, summaries, notes)


def persist_daily_report(report: DailyReport, run_id: str | None, db) -> dict[str, Any]:
    payload = report.__dict__
    db.execute("INSERT OR REPLACE INTO daily_reports(session_date,run_id,created_at,status,report_json) VALUES(?,?,?,?,?)", (
        report.session_date, run_id, datetime.now(timezone.utc).isoformat(), report.status, json.dumps(payload, sort_keys=True)))
    return payload
