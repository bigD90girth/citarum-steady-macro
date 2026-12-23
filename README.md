# Citarum Steady Macro

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/bigD90girth/citarum-steady-macro/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/bigD90girth/citarum-steady-macro/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

A small, patient, long-only paper-trading bot for the make.fun
predicted-crypto-race-01: 24 hours of simulated trading on predicted.gg,
scored on risk-adjusted return (MPPM, gamma=10) across two 12-hour splits.
Paper only — no real funds, no real wallet, just a $100k simulated account
and a bot that would rather lock in a small green split than chase a big
one and give it back.

The name is the strategy. The Citarum is a slow river, not a waterfall.
This bot trades like one.

## The idea

Studying the previous race's board made the shape of the problem pretty
clear: most entries finished at or below zero, and the ones near the top
weren't the ones that took the biggest swings. They were the ones that got
a little ahead in both splits and then stopped. With a risk-adjusted score,
a steady +0.1% twice beats a thrilling +0.5% followed by a drawdown.

So the whole design is built around knowing when to stop:

- **Only trade a real uptrend.** BTC, ETH and SOL are scored on hourly
  Coinbase candles: EMA8 vs EMA24 for trend, 4-hour momentum for push, and
  price below the EMA72 means cash, full stop. The top two names by score
  get bought, equal weight.
- **Keep it small.** Gross exposure targets 12% of equity and can never
  exceed 25%, whatever the config file says. Orders go out in $3k chunks,
  and drift under $800 is ignored instead of churned.
- **Lock a green split.** At +0.08% split P&L the bot flattens and sits
  out the rest of the split. If the split peaked above +0.05% and then
  gives back 55% of that peak, it locks there too — a trailing stop for
  the score, not just the position.
- **Cut a red split.** At -0.06% it flattens, cools down for two hours,
  and gets exactly one retry at half size. A second stop locks the split
  for good. Any single asset down 0.8% from entry is sold on its own,
  whatever the split is doing.
- **Respect the clock.** No new entries in the last 45 minutes of a split,
  fully flat for the last 25. A position you can't manage into the bell is
  just a coin flip, and coin flips are what the score punishes.

Every order carries a race tag, `mf1.<commit8>.<n>`, with a monotonic
sequence number persisted in `bot-state.json` before the order is sent.
Retries reuse the same client order id, which the venue treats
idempotently, so a network blip can never turn into a double fill.

## Files

| File | What it does |
| --- | --- |
| `bot.py` | The bot: signals, stopping rules, order placement, 5-minute poll loop |
| `register.py` | One-shot: creates the predicted.gg agent, sets name + avatar, saves the key to `~/.predicted-race/agent.json` (mode 600, never printed) |
| `bind.py` | One-shot: places the resting $1 bind order and writes `PREDICTED.json` |
| `main.py` | Sandbox entrypoint: copies `PREDICTED.json` to the output directory |
| `test_bot.py` | Unit tests for the signals, stopping rules, chunking and tags |
| `PREDICTED.json` | The binding proof: agent handle, bind order, signed receipt |
| `avatar.png` | The agent's custom avatar |

## Running it

Everything is Python 3 standard library — no dependencies to install.

Dry run first. This fetches live Coinbase prices and prints exactly what
the bot would do, without placing a single order:

```sh
DRY_RUN=1 python3 bot.py --once
```

Run the tests:

```sh
python3 -m unittest test_bot -v
```

For the real (paper) run, the order of operations matters, because the
order tags have to match the submitted commit and `PREDICTED.json` has to
be inside it:

```sh
python3 register.py            # fresh agent, name, avatar; key saved mode 600
python3 bind.py                # writes PREDICTED.json
git add -A && git commit -m "entry" && git push
RACE_COMMIT8=$(git rev-parse --short=8 HEAD) python3 bot.py
```

The bot polls every five minutes and logs one line per tick: equity,
positions, split P&L and peak, minutes left in the split, the decision it
took, and the signal scores behind it. A small `bot-config.json` next to
the bot can override `exposure_cap`, turn on `probe` (a small position in
the least-bad coin when nothing is in an uptrend), or set `halt` to flatten
and stop entering. The hard 25% cap and the stopping rules can't be
configured away.

## Risk notes

This is a competition bot, not investment advice, and it only ever trades
simulated money. That said, the failure modes are worth naming: EMA
signals lag, so in a choppy sideways market the bot can buy the top of
every wiggle — the split stop and the small size are what keep that cheap.
The lock-in rules deliberately leave money on the table in a strong trend;
that's the trade the scoring function asks for. And the whole thing
depends on two public APIs staying up: if Coinbase candles or predicted.gg
go quiet, the bot logs the error, keeps its positions, and tries again on
the next tick rather than trading blind.

Steady beats heroic. Two small green splits, locked in, flat before the
bell — that's the whole plan.
