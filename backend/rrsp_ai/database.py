from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import settings

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS analysis_runs (
 id TEXT PRIMARY KEY, session_date TEXT NOT NULL, created_at TEXT NOT NULL,
 status TEXT NOT NULL, source TEXT NOT NULL, strategy_version TEXT NOT NULL,
 assumptions_json TEXT NOT NULL, quality_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS opportunities (
 id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES analysis_runs(id),
 rank INTEGER NOT NULL, symbol TEXT NOT NULL, exchange TEXT NOT NULL, score REAL NOT NULL,
 eligible INTEGER NOT NULL, fillable_10k INTEGER NOT NULL, data_quality TEXT NOT NULL,
 payload_json TEXT NOT NULL, UNIQUE(run_id, symbol, exchange)
);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT NOT NULL, exchange TEXT NOT NULL DEFAULT '', currency TEXT NOT NULL DEFAULT '', side TEXT NOT NULL,
 requested_shares INTEGER NOT NULL, filled_shares INTEGER NOT NULL DEFAULT 0,
 limit_price REAL, fill_price REAL, status TEXT NOT NULL, reason TEXT NOT NULL, order_context_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trades (
 id TEXT PRIMARY KEY, run_id TEXT, session_date TEXT NOT NULL, symbol TEXT NOT NULL,
 exchange TEXT NOT NULL, currency TEXT NOT NULL, side TEXT NOT NULL,
 qty INTEGER NOT NULL, entry_price REAL NOT NULL, exit_price REAL,
 fees REAL NOT NULL DEFAULT 0, slippage REAL NOT NULL DEFAULT 0,
 gross_pnl REAL, net_pnl REAL, return_pct REAL, entry_time TEXT NOT NULL,
 exit_time TEXT, exit_reason TEXT, status TEXT NOT NULL, assumptions_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_reports (
 session_date TEXT PRIMARY KEY, run_id TEXT, created_at TEXT NOT NULL,
 status TEXT NOT NULL, report_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS market_snapshots (
 id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, exchange TEXT NOT NULL,
 captured_at TEXT NOT NULL, source TEXT NOT NULL, interval TEXT NOT NULL,
 payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_outcomes (
 run_id TEXT NOT NULL REFERENCES analysis_runs(id), symbol TEXT NOT NULL, exchange TEXT NOT NULL,
 session_date TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
 fill_test_json TEXT NOT NULL, trade_id TEXT, PRIMARY KEY(run_id,symbol,exchange)
);
CREATE TABLE IF NOT EXISTS strategy_versions (
 version TEXT PRIMARY KEY, created_at TEXT NOT NULL, config_json TEXT NOT NULL,
 evaluation_json TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_opportunities_run_rank ON opportunities(run_id, rank);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(session_date);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
"""


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    db_path = path or settings.database_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Path | None = None) -> None:
    with connect(path) as db:
        db.executescript(SCHEMA)
        order_columns={row[1] for row in db.execute("PRAGMA table_info(orders)").fetchall()}
        if "order_context_json" not in order_columns:
            db.execute("ALTER TABLE orders ADD COLUMN order_context_json TEXT NOT NULL DEFAULT '{}'")
        if "exchange" not in order_columns:
            db.execute("ALTER TABLE orders ADD COLUMN exchange TEXT NOT NULL DEFAULT ''")
        if "currency" not in order_columns:
            db.execute("ALTER TABLE orders ADD COLUMN currency TEXT NOT NULL DEFAULT ''")
        db.execute("INSERT OR IGNORE INTO strategy_versions(version,created_at,config_json,evaluation_json,active) VALUES(?,?,?,?,1)",
                   ("1.1.0", datetime.now(timezone.utc).isoformat(), json.dumps({"signal_timeframe":"completed 1h bars","flow_proxy":"ADL/CMF","entry":"5-hour breakout/pre-market price","stop":"1.2x 14-hour ATR","target":"2R","max_participation_pct":settings.max_participation_pct,"risk_per_trade_pct":settings.risk_per_trade_pct}), json.dumps({"status":"not_evaluated"})))


def save_analysis(run: dict[str, Any], candidates: list[dict[str, Any]], path: Path | None = None) -> None:
    with connect(path) as db:
        db.execute("INSERT INTO analysis_runs VALUES(?,?,?,?,?,?,?,?)", (
            run["id"], run["session_date"], run["created_at"], run["status"], run["source"],
            run["strategy_version"], json.dumps(run["assumptions"], sort_keys=True), json.dumps(run["quality"], sort_keys=True)))
        for rank, candidate in enumerate(candidates, 1):
            db.execute("INSERT INTO opportunities(run_id,rank,symbol,exchange,score,eligible,fillable_10k,data_quality,payload_json) VALUES(?,?,?,?,?,?,?,?,?)", (
                run["id"], rank, candidate["symbol"], candidate["exchange"], candidate["score"], int(candidate["eligible"]), int(candidate["fillable_10k"]), candidate["data_quality"], json.dumps(candidate, sort_keys=True)))


def save_candidate_outcome(run_id: str, session_date: str, outcome: dict[str, Any], path: Path | None = None) -> None:
    with connect(path) as db:
        db.execute("INSERT OR REPLACE INTO candidate_outcomes(run_id,symbol,exchange,session_date,status,reason,fill_test_json,trade_id) VALUES(?,?,?,?,?,?,?,?)", (
            run_id, outcome["symbol"], outcome["exchange"], session_date, outcome["status"], outcome.get("reason", ""), json.dumps(outcome.get("fill_test") or {}, sort_keys=True), outcome.get("trade_id")))


def outcomes_for_run(run_id: str, path: Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as db:
        rows=db.execute("SELECT * FROM candidate_outcomes WHERE run_id=? ORDER BY symbol,exchange", (run_id,)).fetchall()
        items=[]
        for row in rows:
            item=dict(row);item["fill_test"]=json.loads(item.pop("fill_test_json"));items.append(item)
        return items


def latest_analysis(path: Path | None = None) -> dict[str, Any] | None:
    with connect(path) as db:
        row = db.execute("SELECT * FROM analysis_runs ORDER BY created_at DESC LIMIT 1").fetchone()
        if row is None: return None
        run = dict(row)
        run["assumptions"] = json.loads(run.pop("assumptions_json"))
        run["quality"] = json.loads(run.pop("quality_json"))
        run["opportunities"] = [json.loads(r[0]) for r in db.execute("SELECT payload_json FROM opportunities WHERE run_id=? ORDER BY rank", (run["id"],))]
        return run


def analysis_for_session(session_date: str, path: Path | None = None) -> dict[str, Any] | None:
    with connect(path) as db:
        row = db.execute("SELECT * FROM analysis_runs WHERE session_date=? ORDER BY created_at DESC LIMIT 1", (session_date,)).fetchone()
        if row is None: return None
        run = dict(row)
        run["assumptions"] = json.loads(run.pop("assumptions_json"))
        run["quality"] = json.loads(run.pop("quality_json"))
        run["opportunities"] = [json.loads(r[0]) for r in db.execute("SELECT payload_json FROM opportunities WHERE run_id=? ORDER BY rank", (run["id"],))]
        return run


def list_reports(limit: int = 90, path: Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as db:
        rows = db.execute("SELECT report_json FROM daily_reports ORDER BY session_date DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(row[0]) for row in rows]


def active_positions(path: Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as db:
        rows = db.execute("SELECT * FROM trades WHERE status='open' ORDER BY entry_time").fetchall()
        return [dict(r) for r in rows]


def open_orders(path: Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as db:
        rows = db.execute("SELECT * FROM orders WHERE status IN ('open','partial') ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]


def history(limit: int = 250, path: Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as db:
        rows = db.execute("SELECT * FROM trades ORDER BY entry_time DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def dashboard_summary(path: Path | None = None) -> dict[str, Any]:
    with connect(path) as db:
        open_pos = int(db.execute("SELECT count(*) FROM trades WHERE status='open'").fetchone()[0])
        open_ord = int(db.execute("SELECT count(*) FROM orders WHERE status IN ('open','partial')").fetchone()[0])
        row = db.execute("SELECT coalesce(sum(net_pnl),0) AS pnl, count(*) AS n, sum(CASE WHEN net_pnl>0 THEN 1 ELSE 0 END) AS wins FROM trades WHERE status='closed'").fetchone()
        positions = db.execute("SELECT qty,entry_price,currency,assumptions_json FROM trades WHERE status='open'").fetchall()
        reserved = 0.0
        for pos in positions:
            assumptions = json.loads(pos["assumptions_json"] or "{}")
            fx = float(assumptions.get("fx_to_cad", 1.0)) if pos["currency"] == "USD" else 1.0
            reserved += int(pos["qty"]) * float(pos["entry_price"]) * fx
        reserved += float(db.execute("SELECT coalesce(sum(requested_shares*coalesce(limit_price,0)),0) FROM orders WHERE status IN ('open','partial')").fetchone()[0])
        last = db.execute("SELECT status,session_date,created_at FROM daily_reports ORDER BY session_date DESC LIMIT 1").fetchone()
        cash = settings.starting_capital_cad + float(row["pnl"] or 0) - reserved
        return {"open_positions":open_pos,"open_orders":open_ord,"cash_cad":round(cash,2),"reserved_cad":round(reserved,2),"realized_net_pnl":float(row["pnl"] or 0),"closed_trades":int(row["n"] or 0),"wins":int(row["wins"] or 0),"last_report":dict(last) if last else None}
