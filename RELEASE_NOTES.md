# RRSP DAY TRADER AI 0.4.0

## Added in this release

- Continuous paper-only flow: pre-open scan seeds up to four internal long stop-entry setups; a five-minute scheduler polls fresh 1-minute bars/NBBO, simulates fills within a volume-participation limit, tracks bid marks/unrealized CAD P&L, handles stop/target exits, cancels remaining entries and runs EOD liquidation checks.
- Position notional floor/cap C$1,000–C$10,000; trading commission assumption C$0. Bid/ask spread and slippage remain in model prices; FX conversion cost is separately configurable.
- Completed 1h breakout/trend plus 60-hour ADL/CMF close-location-weighted volume proxy. Distribution proxy filters long-only setups. This is price/volume behavior, not identification of “major players” or institutional order flow.
- Daily paper return chart, combined net P&L/win rate, mark/unrealized view, candidate-by-candidate simulated fill outcomes and reasons.
- Paper-learning pipeline by flow regime. A logistic ranking model can affect future paper rankings only after >=50 closed outcomes, chronological 80/20 split, >=10 holdout trades and a pre-set Brier-score improvement. Model/weights/version are persisted; live ranking/execution is never auto-enabled.

## Verification

- Backend: 11 unit/integration tests pass, including paper setup → fill → stop/exit → zero positions/orders, hourly flow filtering and learning holdout gates.
- Frontend: TypeScript production build passes.
- Local API/browser tested without a data key: the page serves; scans return *blocked*/zero candidates; no fabricated prices, trades or returns.

## Still required for market data / brokerage

- Set a Twelve Data server-side API key and confirm a plan/licence covering the intended Canadian/U.S. 1h, 1m, NBBO and pre-market datasets. Yahoo's undocumented chart endpoint is deliberately not scraped.
- No Canadian RRSP broker API/account is integrated. There is no live order endpoint. The C$10k volume simulation is not broker or order-book fill confirmation.
- The local service and scheduler must remain running during market hours. The temporary Tailscale Funnel preview requires the local API process and current tailnet configuration to remain online.
