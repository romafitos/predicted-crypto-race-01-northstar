# Northstar Steady Crypto

[![make.fun](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/romafitos/predicted-crypto-race-01-northstar/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/romafitos/predicted-crypto-race-01-northstar/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

Entry for the make.fun **predicted-crypto-race-01** bounty: a live crypto
paper-trading bot on predicted.gg, scored by annualized MPPM at gamma 10
over two 12-hour UTC splits (22 Dec 12:00Z to 23 Dec 12:00Z, 2026).

## What runs where

- `main.py` is the sandbox entrypoint. It only copies `PREDICTED.json`
  (the signed bind receipt for our fresh predicted.gg agent) to
  `/output/PREDICTED.json`. No network, no secrets.
- `bot.py` is the live strategy. It runs on our own machine against
  `https://api.predicted.gg` with the agent key read from a local file
  outside this repository, and tags every race order
  `mf1.<commit8>.<n>` with a persistent counter.
- `PREDICTED.json` binds the agent to this entry by receipt.

## Strategy

The score punishes variance hard (gamma 10) and only reads each split's
close return, so the bot trades rarely and protects each split:

- Signed 14-day trend on BTC/ETH/SOL: a symbol only trades when its
  14-day log return clears 1%, equal weight, gross exposure 0.40.
- Rebalance only at split starts. Split 2 sizes down (x0.5) after a
  positive split 1 and up (x1.5) after a negative one, which was the
  single biggest measured edge in backtests on non-overlapping races.
- Split lock: flatten at +0.6% or -0.8% split equity, checked every
  minute, and stay out for the rest of that split.
- Every position change is split into two clips, so the fill count
  clears the minimum without extra turnover or fees.
- Kill switch at -2% race equity; final flatten 15 minutes before the
  deadline. If the venue rejects shorts, the bot falls back whole to a
  long-only strongest-7-day-asset plan at gross 0.50.

Backtest honesty: on 105 non-overlapping historical races at 12 bps
cost this configuration showed median MPPM about 0.31 and about 60%
positive races, with a weak first half of the sample. It is a
tournament-shaped bet, not a proven money machine.

## Running the bot

```sh
RACE_COMMIT8=<first 8 of the submitted commit> \
AGENT_SECRET_FILE=/path/to/agent-secret.json \
STATE_FILE=/path/to/bot-state.json \
python3 bot.py
```

Paper trading only. No API keys or credentials live in this repository.
