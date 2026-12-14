# RRSP DAY TRADER AI

Paper-only local intraday platform for a Canadian self-directed RRSP. Version `0.3.0` adds continuous paper setup monitoring, C$1,000–C$10,000 position limits, zero assumed commissions, and a paper-only learning loop; the 1h breakout/ADL/CMF proxy ranks long-only setups while 1m bars monitor execution. React/TypeScript dashboard, FastAPI API and SQLite history; no live brokerage route.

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

- The scheduler runs a pre-open scan, queues up to four paper-only stop entries, monitors them every five minutes against fresh 1m OHLCV/NBBO, cancels unfilled entries before close and liquidates paper positions. It only runs while the local API process is running; manual EOD controls remain available.
- Ranking combines the 1h breakout/trend with 60-hour ADL/CMF close-location-weighted volume proxies, prior-session liquidity/relative volume and fresh quote/spread gates. It uses completed bars only; the 1h proxy does **not** identify institutions, major players, or true buyer/seller identities.
- Position sizing is cash-only, risk-limited, and constrained to C$1,000–C$10,000 per paper position. Trading commission defaults to C$0 as requested; spread and slippage remain modeled, and any FX conversion cost is configurable separately.
- Paper fills use completed 1-minute bars and a participation cap; breakout context, stops and targets derive from completed 1-hour bars/ATR. OHLCV volume is not order-book queue or broker execution proof; fills remain model estimates.
- A missing/stale quote, absent bid/ask, insufficient hour/minute history, incomplete fill, or unverified RRSP/security status prevents an entry or creates a liquidation exception—not a claimed success.
- Daily report includes actual simulated amount deployed, gross/net CAD P&L, recorded costs, return on deployed capital and starting equity, wins/losses/unfilled, the C$10k fill test per candidate, assumptions, reasons and the EOD inventory invariant.
- Learning evaluates closed monitored paper trades by flow regime and keeps a paper logistic ranking model only after at least 50 outcomes, a chronological 80/20 split, at least 10 holdout trades and a pre-set Brier-score improvement. The learned version is persisted and affects paper ranking only; a failed/under-sampled model leaves the baseline untouched.

## Data and RRSP requirements

The included documented public-API adapter uses Twelve Data, server-side only. An API key is required; a public API does not mean the feed is automatically licensed or complete. Its free/basic and international coverage is not assumed to provide consolidated, current, display/execution-quality TSX/TSXV and U.S. data. Verify plan, venue coverage, completed 1h bars, 1m execution bars, bid/ask freshness, pre/post-market coverage and data-use rights before enabling the licence flag. Yahoo’s unauthenticated chart endpoint is deliberately **not** scraped: Yahoo does not document a public financial API and its terms restrict automated collection. The exchange/security allowlist is in `backend/rrsp_ai/eligibility.py`; the starter watchlist is `backend/data/universe.csv`; refresh and verify it against official sources. Broker-specific RRSP acceptance remains unverified.

- Finance Canada designated exchanges: https://www.canada.ca/en/department-finance/services/designated-stock-exchanges.html
- CRA Income Tax Folio S3-F10-C1 (qualified investments): https://www.canada.ca/en/revenue-agency/services/tax/technical-information/income-tax/income-tax-folios-index/series-3-property-investments-savings-plans/series-3-property-investments-savings-plan-folio-10-registered-plans-individuals/income-tax-folio-s3-f10-c1-qualified-investments-rrsps-resps-rrifs-rdsps-tfsas.html
- Twelve Data docs: https://twelvedata.com/docs/llms-full.txt
- Accumulation/Distribution Line formula and limitations: https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/accumulation-distribution-line
- Yahoo Terms (automated access restrictions): https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html
- IBKR API reference for a future adapter: https://www.interactivebrokers.com/campus/ibkr-api-page/ibkr-api-home/

CRA Folio 1.16–1.21 says most securities fully listed on designated exchanges are qualified, subject to conditions/exceptions; listing alone is not a broker/account confirmation. Paragraph 1.89 discusses RRSP/RRIF business income in the context of trading qualified investments. This is a software control summary, not a tax opinion. **Trading and paper results do not guarantee profit.**

## Run tests

```bash
cd backend
python -m unittest discover -s tests -v
cd ../frontend
npm run build
```

Last verified source release: 11 backend tests pass; the frontend production build passes.

## Implementation status

- `completed` — local dashboard/API, Twelve Data adapter, exchange-calendar scheduler, pre-open paper setup queue, 5-minute intraday monitor, hourly ADL/CMF, C$1k–C$10k position limits, zero assumed commission, SQLite history, EOD checks, daily chart/report and a paper-learning loop gated by minimum sample and holdout validation.
- `blocked` — real market scans and results until an API key/data licence and provider coverage are confirmed.
- `not_started` — Canadian RRSP broker paper integration; no brokerage account/API or live authorization is configured.

Run in paper mode only. Do not treat default watchlist membership as individualized investment/tax advice or broker eligibility.
