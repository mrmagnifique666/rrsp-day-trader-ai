from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from typing import Awaitable, Callable

log = logging.getLogger("rrsp_ai.scheduler")
ET = ZoneInfo("America/Toronto")
EXCHANGE_CALENDARS = {"NYSE":"NYSE", "NASDAQ":"NASDAQ", "TSX":"TSX"}
Job = Callable[[str], Awaitable[None]]


def market_closes(day: date) -> list[tuple[str, datetime]]:
    """Returns supported exchange closes; empty means calendar unavailable/closed."""
    try:
        import pandas_market_calendars as mcal
    except ImportError:
        return []
    closes: list[tuple[str, datetime]] = []
    for exch, calendar_name in EXCHANGE_CALENDARS.items():
        try:
            cal = mcal.get_calendar(calendar_name)
            schedule = cal.schedule(start_date=day.isoformat(), end_date=day.isoformat())
            if not schedule.empty:
                stamp = schedule.iloc[0]["market_close"].to_pydatetime()
                closes.append((exch, stamp.astimezone(ET)))
        except Exception:
            continue
    return closes


def next_session(after: date) -> date | None:
    day = after
    for _ in range(15):
        day += timedelta(days=1)
        if market_closes(day): return day
    return None


class DailyScheduler:
    def __init__(self, scan_job: Job, eod_job: Job, report_job: Job, monitor_job: Job | None = None):
        self.scan_job, self.eod_job, self.report_job, self.monitor_job = scan_job, eod_job, report_job, monitor_job
        self.task: asyncio.Task | None = None
        self._ran: set[str] = set()

    def start(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._loop(), name="rrsp-day-trader-scheduler")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            try: await self.task
            except asyncio.CancelledError: pass
            self.task = None

    async def _call_once(self, key: str, job: Job, label: str) -> None:
        if key in self._ran: return
        self._ran.add(key)
        try:
            await job(label)
        except Exception:
            log.exception("Scheduled job %s failed", label)

    async def _loop(self) -> None:
        while True:
            now = datetime.now(ET)
            closes = market_closes(now.date())
            if closes:
                open_soon = now.time() >= time(8, 40) and now.time() < time(9, 25)
                if open_soon:
                    await self._call_once(f"{now.date()}:preopen", self.scan_job, "pre_open")
                earliest_close = min(stamp for _, stamp in closes)
                latest_close = max(stamp for _, stamp in closes)
                if self.monitor_job and now.time()>=time(9,30) and now<earliest_close-timedelta(minutes=5) and now.minute%5==0:
                    await self._call_once(f"{now.date()}:monitor:{now.hour:02d}:{now.minute:02d}",self.monitor_job,"intraday_monitor")
                if now >= earliest_close - timedelta(minutes=5) and now <= latest_close + timedelta(minutes=3):
                    await self._call_once(f"{now.date()}:eod", self.eod_job, "end_of_day_liquidation")
                if now >= latest_close + timedelta(minutes=5) and now <= latest_close + timedelta(minutes=25):
                    await self._call_once(f"{now.date()}:report", self.report_job, "end_of_day_report")
                if now >= latest_close + timedelta(minutes=10) and now <= latest_close + timedelta(minutes=30):
                    await self._call_once(f"{now.date()}:afterhours", self.scan_job, "after_hours_next_session")
            await asyncio.sleep(15)
