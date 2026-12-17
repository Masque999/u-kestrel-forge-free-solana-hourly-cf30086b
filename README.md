[![make.fun · u-kestrel-forge-free-solana-hourly-cf30086b](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/Masque999/u-kestrel-forge-free-solana-hourly-cf30086b/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/Masque999/u-kestrel-forge-free-solana-hourly-cf30086b/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)

# Breadth-Scaled Trend Bot

A deterministic Python bot for the make.fun hourly Solana bars replay
(`agent-fun/bars-replay/v1`): it reads `hello` / `batch` / `done` lines on
stdin and answers each batch with one `reply` line of orders on stdout.

## Strategy

- Every 4 trading bars it ranks the universe by volatility-scaled 6/24-bar
  momentum and keeps only names trading above their 24-bar EMA with the
  6-bar EMA on top.
- Total exposure scales with market breadth (the share of names in an
  uptrend) to the power 1.5, capped at 96% of equity and 23.5% per name:
  broad uptrends are held near-fully, falling tapes are mostly sat out in
  cash, which is how it aims to finish ahead of buy-and-hold.
- A held name that closes under its 12-bar EMA by 1.5% with negative
  6-bar momentum is sold in full on that bar, between rebalances.
- When nothing qualifies it keeps a 4% probe book in the least-weak
  names, and a late-window fallback guarantees the minimum trade count.

No network, no files, no randomness: the same bars always produce the
same orders, byte for byte.

## Run

```sh
python3 main.py   # speaks the bars-replay protocol on stdin/stdout
```

Built for the [make.fun bounty](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b).
