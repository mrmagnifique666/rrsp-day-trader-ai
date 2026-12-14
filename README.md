# RRSP DAY TRADER AI

Paper-only intraday research platform for a Canadian self-directed RRSP. Version `0.1.0` is a local, runnable MVP: React/TypeScript dashboard, FastAPI API, SQLite history, exchange calendar, screener, risk controls, conservative minute-bar replay and EOD liquidation monitor. There is **no live brokerage order route**.

## Run locally

Requirements: Python 3.11+, Node.js 20+, market-data account/key for real scans. On Windows, run `scripts/setup-local.bat`, review `.env`, then `scripts/start-local.bat`.

1. Install dependencies:

```bash
cd frontend
npm ci
npm run build
cd ../backend
python -m pip install -r requirements.txt
```

2. Copy `.env.example` to the project root as `.env`. Leave the data key empty until a licensed provider plan is available. Set `MARKET_DATA_LICENSE_CONFIRMED=true` only after confirming the exact contract/use rights and all needed Canadian/U.S. exchange coverage. Never place a key in frontend files or commit `.env`.

3. Start the local API (from `backend/`):

```bash
python -m uvicorn rrsp_ai.main:app --env-file ../.env --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. The API serves the production-built React app from `frontend/dist`; `/docs` has the local API reference. For frontend development use a second shell: `cd frontend && npm run dev` (Vite proxies `/api` to port 8000).

Without an API key and confirmed licence, the app opens but the scanner intentionally returns *BLOCKED* and no candidate is called tradeable. It does not fall back to delayed or fabricated data. Local database: `data/rrsp_day_trader.sqlite3` (ignored by Git).

## Daily workflow

- Exchange-calendar scheduler runs a pre-open scan at 08:40–09:25 ET, EOD cancel/liquidation check five minutes before the earliest supported close, then a full-session replay/report after close. The after-hours scan prepares the next session. Manual controls are also available in the UI.
- Session replay evaluates the previously stored pre-open ranking against current-session minute bars, including a separate C$10,000 notional volume-based fill simulation across up to five one-minute bars, fees, slippage and FX assumptions. OHLCV volume is not order-book queue or broker execution proof; the result is a model estimate only. The paper portfolio uses up to four equal risk-managed sleeves; the report labels this assumption because replayed symbols do not share tick-by-tick capital timing.
- A missing or stale quote, absent bid/ask, insufficient minute history, an incomplete fill, or unverified RRSP/security status is a rejection or liquidation exception—not a successful trade.
- Daily report includes actual simulated amount deployed, gross/net CAD P&L, recorded costs, return on deployed capital and starting equity, wins/losses/unfilled, the C$10k fill test per candidate, assumptions, reasons and the EOD inventory invariant.
- “Strategy learning” is stored historical evaluation and auditable suggestions only. Parameters do not self-change or self-deploy.

## Data and RRSP requirements

The included adapter uses Twelve Data, server-side only. Its demo key is familiarity-only; the free/basic and international coverage is not assumed to provide consolidated, current, display/execution-quality TSX/TSXV and U.S. data or the required licensing. Verify plan, venue coverage, pre/post-market coverage, minute bars, quote freshness and redistribution/display rights before enabling the licence flag. Current exchange/security mapping is in `backend/rrsp_ai/eligibility.py` and the starter watchlist is `backend/data/universe.csv`; review/refresh it against current official lists before relying on it. Broker-specific RRSP acceptance remains unverified.

- Finance Canada designated exchanges: https://www.canada.ca/en/department-finance/services/designated-stock-exchanges.html
- CRA Income Tax Folio S3-F10-C1 (qualified investments): https://www.canada.ca/en/revenue-agency/services/tax/technical-information/income-tax/income-tax-folios-index/series-3-property-investments-savings-plans/series-3-property-investments-savings-plan-folio-10-registered-plans-individuals/income-tax-folio-s3-f10-c1-qualified-investments-rrsps-resps-rrifs-rdsps-tfsas.html
- Twelve Data docs: https://twelvedata.com/docs/llms-full.txt
- IBKR API reference for a future adapter: https://www.interactivebrokers.com/campus/ibkr-api-page/ibkr-api-home/

CRA Folio 1.16–1.21 says most securities fully listed on designated exchanges are qualified, subject to conditions/exceptions; listing alone is not a broker/account confirmation. Paragraph 1.89 discusses RRSP/RRIF business income in the context of trading qualified investments. This is a software control summary, not a tax opinion. **Trading and paper results do not guarantee profit.**

## Run tests

```bash
cd backend
python -m unittest discover -s tests -v
cd ../frontend
npm run build
```

## Implementation status

- `completed` — local dashboard/API scaffold, market-data adapter boundary, calendar scheduler, SQLite history, eligibility/risk gates, fill/exit replay, C$10k test, EOD exception checks, daily report and strategy review view.
- `blocked` — real scans and report results until licensed data coverage/key and provider-specific quote support are confirmed.
- `not_started` — Canadian RRSP broker paper API/account integration; no brokerage credentials or explicit live authorization are present.

Run in paper mode only. Do not treat default watchlist membership as individualized investment/tax advice or broker eligibility.
