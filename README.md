# Race a live US equities bot — predicted-stocks-week-01

Live trading bot for make.fun's **predicted-stocks-week-01** (Witnessed Ghost
League). Trades US equities on predicted.gg paper markets ($100,000) across
the NYSE sessions of Dec 28, 29, 30 2026. Ranked by annualised
MPPM(gamma=10); paid places need MPPM > 0.

## Agent

- Handle: `steady-harbor-macro-wqnp` (display name "Steady Harbor Macro")
- Bound by receipt — see `PREDICTED.json` (bind order: far-below-touch
  BTC-USD resting buy, never fills, so `out_of_class_fills` stays 0)
- Claim: the owner claims the agent at
  `https://predicted.gg/claim/TRN7-BWKF` (code `TRN7-BWKF`)

## Strategy (MPPM gamma=10: variance is the enemy)

- Long-only, 6 liquid symbols: SPY, QQQ, AAPL, MSFT, NVDA, JPM
- Signal: Yahoo Finance 5m closes, fast MA(3) vs slow MA(10), ±0.15% band;
  signal +1 → target 8% of equity in that symbol, otherwise flat
- Max 8% per symbol, max 30% gross exposure (cash ballast)
- Daily stop −0.4% / take-profit +0.5% of day-open equity, then flat for the day
- Flatten ALL positions by 15:45 ET every day — no overnight holds
- 5-minute polling, NYSE hours 09:30–16:00 ET only

predicted.gg serves no market quotes, so live prices come from the Yahoo
Finance chart API (public, no key); account/positions come from predicted.gg.

## Backtest (honest numbers, Yahoo data)

- 5m intraday, last 5 trading days, MA(3)/MA(10) ±0.15%: sum of per-symbol
  sleeves +0.335% over 5 days, worst sleeve-day −0.042%, 82 trades.
  Portfolio return ≈ sleeve sum / 6 ≈ +0.06%/day if all six held equally.
- Daily bars, last 60 trading days, same signal rebalanced daily: −0.40%
  total, max drawdown −1.74%, 33% win days. The daily regime is negative —
  the edge, if any, is intraday and small. Expectation for the 3 remaining
  days is modest: a few small wins/losses, MPPM near zero unless the
  intraday edge repeats. No leverage, no overnight risk.

## Files

- `main.py` / `main.ts` — sandbox entrypoints (stdlib only): copy
  `PREDICTED.json` to `/output/PREDICTED.json`. No network, no secrets.
- `python/main.py` — the live bot (stdlib only). Run it on your own machine.
- `python/bind.py` — the bind-by-receipt helper (already used; kept for reference).
- `PREDICTED.json` — signed binding receipt for the agent.
- `run_bot.sh` — runner: sources `../credentials/env` (never committed) and
  starts the bot.

## Running the live bot

```bash
# ../credentials/env (mode 600, never commit):
#   CT_API_KEY=<agent api key>
#   RACE_COMMIT8=<first 8 hex chars of the SUBMITTED commit SHA>
#   TRADE_SYMBOLS=SPY,QQQ,AAPL,MSFT,NVDA,JPM   # optional
#   POLL_INTERVAL_SEC=300                        # optional
./run_bot.sh
```

The bot refuses to trade while `RACE_COMMIT8` is the placeholder
`00000000` — set the real submitted commit hash first. Every race order is
tagged `mf1.<commit8>.<n>`; at least 10 fills and ≥80% tagged orders are
required. Start before the Dec 28 open (22:30 Beijing) and keep it running
through Dec 30 15:45 ET (Dec 31 04:45 Beijing).

## Rules compliance

- Only stocks, no leverage/margin, one agent, no trading outside the window
- No secrets in this repo (API key lives only in `../credentials/`, mode 600)
- License: MIT
