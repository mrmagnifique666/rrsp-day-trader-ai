# RRSP DAY TRADER AI 0.3.0

## Added

- Continuous paper-only flow: a pre-open scan can seed up to four internal long stop-entry setups; a five-minute scheduler polls fresh 1-minute bars/NBBO, fills only within a volume participation limit, tracks current marks, evaluates stops/targets and cancels unfilled entries before close.
- EOD cancel/close checks; a stale quote or insufficient exit volume remains an explicit open-position exception, never a false cash-flat claim.
- Position notional min/max C$1,000–C$10,000; trading commission assumption defaults to zero as requested. Spread/slippage and optional FX conversion cost remain separate.
- Completed 1h breakout/trend and 60h ADL/CMF accumulation/distribution proxy. Distribution proxy blocks long setups. These OHLCV signals do not identify “major players” or institutional order flow.
- Daily return chart, candidate outcomes, current bid mark/unrealized CAD P&L, combined paper results and outcome reasons.
- Learning pipeline evaluates closed monitored paper trades by feature/flow regime. A logistic ranking model can affect paper ranking only after 50 outcomes, a chronological 80/20 split, 10+ holdout trades and a preset Brier-score improvement. Model versions persist; no live strategy/orders are enabled.

## Verification

- Backend: 11 unit/integration tests pass, including the pre-open paper setup → simulated fill → stop/exit → zero open inventory loop and the training holdout gate.
- Frontend: TypeScript production build passes.
- Local API/browser: fail-closed state tested without a market-data key; no fabricated candidates.

## Dependencies not configured

- The documented Twelve Data API key and a plan/licence with sufficient Canadian/U.S. intraday and pre-market coverage are not configured. Yahoo's undocumented chart endpoint is deliberately not scraped.
- No Canadian RRSP brokerage integration exists; no live orders can be sent. The C$10k fill test is a minute-volume model estimate, not broker or order-book fill confirmation.
- This release is a local runnable app, not a cloud-hosted always-on service. Keep the API process running for scheduled scans/monitoring.
