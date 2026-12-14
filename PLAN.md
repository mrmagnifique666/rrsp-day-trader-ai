# RRSP DAY TRADER AI — Architecture & Delivery Plan

Status: `in_progress`

## Product boundary

A local-first, paper-only research and simulation system. It never submits brokerage orders. Real-money execution is out of scope until a Canadian RRSP brokerage API is verified and the user explicitly authorizes a separately reviewed integration. No profit is guaranteed. “Top 10” means ranked research candidates, not guaranteed trades; fewer than 10 may be emitted when data or risk checks fail.

## Architecture

- **UI:** React + TypeScript + Vite; market overview, pre-market candidates, per-symbol rationale, paper positions/orders, EOD control, historical reports, strategy/data-health panels.
- **API:** Python 3.11+ / FastAPI; Pydantic request/response schemas. Modules separated into market data, universe/eligibility, screening/ranking, risk, paper execution, reporting, scheduler.
- **Storage:** SQLite via Python stdlib `sqlite3` for portable single-user operation. Versioned schema and append-only analysis/decision/trade/report records. PostgreSQL is a later deployment option.
- **Jobs:** `America/Toronto` schedule: pre-open scan/refresh, session monitoring, and pre-close cancel/liquidate/report. Exchange calendar and provider freshness checks gate actions.
- **Market data:** provider adapter contract. Twelve Data adapter uses a server-side API key from environment; CSV/historical fixture adapter exists only for tests. No browser API keys. Feed timestamps, interval, exchange, response quality and plan caveats are persisted. Missing/stale/incomplete inputs fail closed.
- **Broker:** internal cash-only fill simulator now. Future IBKR adapter is isolated and remains disabled; an IBKR paper session is not a substitute for confirming that a particular RRSP account/security/order is accepted.

## Core modules

`backend/rrsp_ai/` — `config`, `database`, `marketdata`, `eligibility`, `screening`, `technical`, `learning`, `risk`, `execution`, `continuous`, `backtest`, `scheduler`, `reporting`, `api`.

## Eligibility & risk controls

- Only common shares with verified symbol/exchange identity and a current Finance Canada designated-exchange reference may pass the initial RRSP screen. TSX and TSX Venture (Tiers 1/2), NYSE and Nasdaq are candidate exchange mappings; security qualification can have exceptions, so exchange listing alone is not treated as sufficient legal or broker confirmation.
- OTC is excluded. Broker-specific RRSP approval remains `unverified` until a real broker/account integration can confirm it.
- Long-only, unlevered, no derivatives, no margin, no borrow, cash-limited. Price/liquidity, spread, timestamp and impact tests are hard gates.
- Paper capital defaults to CAD $10,000; paper position notional is bounded to C$1,000–C$10,000; commission defaults to zero by user assumption. Spread/slippage remain and FX conversion cost is separately configurable. USD trades require a fresh CAD FX assumption. Position sizing uses a risk budget and max participation; no order is assumed filled merely because a bar touched its price.
- EOD routine cancels open orders first, then closes paper positions only against a fresh executable quote/bar. A missing quote creates an explicit liquidation exception/alert; the app never falsely reports 100% cash.

## Strategy & evaluation

Pre-open ranking uses completed 1-hour candles for breakout/trend plus 60-hour ADL/CMF close-location-weighted volume proxies, alongside daily history, fresh pre-market quote, spread and 1-minute fillability gates. Stops use 14-hour ATR; targets are 2R. The 60h proxy cannot prove “major-player” accumulation, identify institutions, or establish aggressor-side flow. The API seeds paper stop-entry orders pre-open, monitors them every five minutes against 1m bars/quotes, applies cash/risk/volume limits, and cancels/closes at EOD. A chronological logistic paper model is trained only with >=50 closed outcomes and activates only if its holdout Brier score beats baseline; it never self-enables live execution.

Each daily record preserves forecast, source/time, candidate rank/reasons, assumptions, fillability checks, paper orders/fills, fees/slippage, exits, realized P&L, deployed capital/return, rejected/skipped ideas and reasons, EOD cash/position/order invariant, and strategy version. Validated learning may update the paper ranking model only; it is versioned and cannot enable live execution.

## Data requirements / known setup dependency

- API key and provider plan that contractually covers consolidated U.S. + Canadian intraday and pre-market data for the intended display/use; a generic/demo/delayed feed is not executable-quality.
- Current designated-exchange/reference universe; exact symbol/MIC, instrument type, full/unconditional listing status, currency, and broker RRSP eligibility evidence.
- Timestamped completed 1-hour OHLCV for breakout/ADL/CMF features, 1-minute OHLCV and bid/ask for paper execution checks, daily history, pre/post-market session coverage, halts/actions, and a market calendar. FX for USD-listed names.
- A supported brokerage/account and explicit API documentation are required before even brokerage paper-trade integration; no brokerage credentials are assumed or stored.

## Delivery phases

1. Working local paper MVP: schema, provider adapter, universe/eligibility gates, screener, fill/risk engine, scheduler, daily report, React dashboard.
2. Exercise deterministic fixture scenarios and HTTP routes; verify stale-data rejection, $10,000 fillability, fees/slippage, and EOD cancel/close/zero-inventory invariants.
3. Configure live feeds and broker-specific eligibility only when credentials/licensing/user authorization are supplied; never substitute fixture or delayed data for live decisions.

## Authoritative references

- CRA Income Tax Folio S3-F10-C1 (notably 1.16–1.21, 1.89): https://www.canada.ca/en/revenue-agency/services/tax/technical-information/income-tax/income-tax-folios-index/series-3-property-investments-savings-plans/series-3-property-investments-savings-plan-folio-10-registered-plans-individuals/income-tax-folio-s3-f10-c1-qualified-investments-rrsps-resps-rrifs-rdsps-tfsas.html
- Finance Canada designated stock exchange list: https://www.canada.ca/en/department-finance/services/designated-stock-exchanges.html
- Twelve Data API docs and plan/coverage notes: https://twelvedata.com/docs/llms-full.txt and https://twelvedata.com/pricing
- IBKR API docs (future adapter reference): https://www.interactivebrokers.com/campus/ibkr-api-page/ibkr-api-home/
