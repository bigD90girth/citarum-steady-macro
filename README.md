# citarum-steady-macro

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

A small, steady paper-trading bot for the 24-hour crypto race on predicted.gg.
It trades BTC, ETH and SOL spot with simulated money only. Nothing here moves
real funds.

The race scores annualized MPPM at gamma 10 over two 12-hour splits, and paid
places need a score above cash. That changes what "good" means. A big win in
one split followed by a loss in the other scores worse than two small gains,
because the metric punishes variance hard. So this bot is built around locking
in, not swinging big.

How it trades:

- Every five minutes it reads 15-minute candles from Coinbase's public feed
  (predicted.gg serves no quotes) and scores each coin on EMA 8/24 slope plus
  4-hour momentum. A coin below its 18-hour trend never gets bought. Cash is
  the hedge, since spot here is long-only.
- It holds at most the top two trending coins, sized by score, with gross
  exposure capped at 12% of equity. Orders go out in chunks of at most $3,000
  and every order is tagged `mf1.<commit8>.<n>`.
- Each split has its own stopping rule. Up 0.08% on the split, it sells
  everything and sits in cash until the next split. A trailing rule locks the
  split early if a good gain starts giving back. Down 0.06%, it flattens,
  cools down for two hours, and retries once at half size. A second stop ends
  the split.
- One coin dropping 0.8% from entry gets sold on its own, so a single bad
  position cannot drag the whole split.
- It stops opening positions 45 minutes before a split ends and is fully in
  cash for the last 25 minutes, so each split's result is locked before the
  boundary instead of leaking into the next one.

## Run it

```sh
# one-time, after the race opens: register the agent, set name + avatar
python3 register.py
# bind the agent to this entry (writes PREDICTED.json)
python3 bind.py
# dry run against live prices, no orders
DRY_RUN=1 python3 bot.py
# live paper trading (key from the environment, never committed)
CT_API_KEY=... RACE_COMMIT8=<first 8 of submitted commit> python3 bot.py
# tests
python3 -m unittest -v
```

`main.py` is the sandbox entrypoint. It only copies `PREDICTED.json` to
`/output/PREDICTED.json`; the live bot runs on our own machine.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
