# makefun-predicted-perps-week

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/aehyok/makefun-predicted-perps-week/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/aehyok/makefun-predicted-perps-week/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

## Candle Guard v3.1: paper crypto perpetuals

Competition entry for `predicted-perps-week-01`. The live implementation is
`python/main.py`: Python 3.13, standard library only, on Linux/POSIX. It trades
predicted.gg **paper** crypto perpetuals, not a funded exchange account.
The unchanged Node starter is not this strategy; do not run both bots.

### Strategy

- Fetch up to 400 **closed 1-hour Hyperliquid candles** per symbol, with at
  least 289 contiguous bars. Validate hourly alignment, exact bar end, coin and
  interval; reject invalid, gapped or stale history and discard forming bars.
  Trade the EMA96/EMA288 (4-day / 12-day) trend: enter long above a 1.00%
  (100-bps) spread and short below -1.00%. Inside the entry band, hold only
  while the signed spread remains above zero (0-bps hysteresis exit).
  The 96h/48h momentum z-scores and 96h Efficiency Ratio are observability
  fields, not entry gates; near-zero volatility produces a neutral signal.
- Each asset follows its own trend independently: no BTC-alt entry gate,
  including for new participation sleeves. Stop/trailing cooldowns still apply.
- Size inversely to realized daily volatility from the last 72 hourly log
  returns (sample standard deviation times sqrt(24)), targeting 0.28% of equity
  in daily standalone sleeve volatility before caps. Target notional is at most
  **12% of equity per symbol and 28% gross**, without requesting leverage.
  Quantities use fresh public mids and instrument-specific increments.
- Ignore ordinary target changes below 3% of equity; wait at least 90 minutes
  between ordinary symbol orders. Full exits bypass the size band, and
  non-full-close orders below 0.5% of equity are skipped, including after
  quantity rounding. Cap trims bypass the
  band and wait only above 13.5% symbol exposure or 29.5% gross exposure;
  reduced-risk trims also bypass them when the delta is at least 0.5% of equity.
  Close before reversing direction. Each order remains capped at 12% of equity.
- Persist observed position entry and best mids. Stop out at a loss of 2.50x
  daily volatility and block new entries in that symbol for two hours. After a
  favorable excursion of 2.50x daily volatility, close on a pullback of 1.00x
  daily volatility from the best mid. **v3.1 adds a six-hour re-entry cooldown
  after a trailing profit exit** (`TRAIL_COOLDOWN_SECONDS = 21600`), without
  shortening an existing later deadline. Hard stops retain their two-hour
  cooldown (`STOP_COOLDOWN_SECONDS = 7200`). Both use the existing persisted
  `stop_cooldown` map and block new trend entries and participation sleeves,
  not reductions. The deadline starts at the triggering observation; another
  trailing trigger can extend it. Stops/trails bypass the ordinary size band
  and wait, but still obey execution safeguards and order caps.
- At 2.5% drawdown from the persisted equity peak, halve risk budgets. At 5%,
  latch a zero-exposure target; qualifying risk reductions bypass the normal
  cooldown. A
  liquidation detected in the ledger also latches the halt. These are risk
  controls, not guaranteed loss limits: execution, price gaps and outages matter.
- After two hours, if the configured window has fewer than 12 actual fills,
  allow at most one extra 1%-of-equity participation adjustment every two hours.
  Prefer reducing existing exposure. Otherwise open a tiny sleeve which the
  normal neutral target can close after the holding interval. Stop additional
  participation at 12 fills or 24 participation attempts; stop/trailing cooldowns also
  apply to new sleeves, and risk controls win.

### v3.1 out-of-sample evidence

The supplied evaluation uses a strict chronological Train split
**2026-06-21..2026-10-26** (18 weekly windows), followed by an untouched
Holdout **2026-10-26..2026-12-26** (8 weekly windows). Only the six-hour
post-trailing-exit cooldown changes from v3. Reported v3 -> v3.1 results:

| Evaluation | v3 | v3.1 |
| --- | ---: | ---: |
| Train weekly MPPM, 1x fees | -0.0134 | -0.0069 |
| Train weekly MPPM, 2x fees | -0.0256 | -0.0191 |
| Holdout weekly MPPM, 1x fees | +0.6726 | +0.6992 |
| Holdout weekly MPPM, 2x fees | +0.6580 | +0.6850 |
| Holdout weekly MPPM, 3x fees | +0.6436 | +0.6707 |
| Holdout continuous MPPM, 1x fees | +0.4529 | +0.5749 |
| Holdout worst weekly drawdown | 2.85% | 2.65% |
| Holdout worst weekly PnL | -$132.45 | -$19.33 |
| Holdout continuous orders, 1x fees | 132 | 95 |
| Holdout weekly MPPM, 3-day window offset | +0.5489 | +0.5644 |
| Holdout weekly MPPM, 1h signal delay | +0.6479 | +0.6726 |
| Holdout weekly MPPM, HYPE/AVAX/LINK | +0.0798 | +0.0862 |

The supplied results improve aggregate MPPM in every listed Train, Holdout
and stress suite; this does not mean every individual week improves. Train
remains negative, and its worst weekly drawdown is unchanged at 2.42%.
See `STRATEGY.md` for the full continuous/fold results, reported W/L counts,
formulas and execution safeguards.

These are user-supplied research results, not independently reproduced by
this build and not live execution evidence or a promise of profitability or
qualification. Unit tests and the public-candle check do not validate returns.
Fees, spreads and funding can outweigh the signal. The owner must monitor the
official window.

### Running the live paper bot

Use the already-bound paper agent. Do not re-register or re-bind it. Supply
`CT_API_KEY` through the process environment using your secret manager or a
secure interactive shell; never put its value in source, logs, commands saved
in shell history, or a committed file. The bot does not load `.env` files.

Environment configuration:

| Variable | Meaning / default |
| --- | --- |
| `CT_API_KEY` | Required; paper agent key, read only from the environment. |
| `RACE_COMMIT8` | Required; exactly eight hex characters of the submitted commit. Every placement is tagged `mf1.<commit8>.<n>`. |
| `TRADE_SYMBOLS` | `BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID`; only validated unit-multiplier crypto perpetuals are accepted. |
| `POLL_INTERVAL_SEC` | `60`, minimum `10`. |
| `PREDICTED_API_URL` / `CT_API_URL` | API base; first variable takes precedence, default `https://api.predicted.gg`. HTTPS only; use only a trusted paper API. |
| `BOT_STATE_PATH` | `~/.local/state/makefun-perps/bot.json`; must be outside the repository on persistent local storage. Use a separate path per agent, not per restart. |
| `RACE_START_UTC` / `RACE_END_UTC` | ISO-8601 timestamps with timezone offsets. Set these to the official competition window before first run. If omitted, persist first startup through seven days later; that convenience default is not an assertion about the official dates. |
| `ONCE` | `1` executes one live strategy cycle. **Not a dry run: it can place a paper order.** |

After setting the required variables and actual race timestamps:

```sh
python3 -u python/main.py
```

Run this under your own process supervisor for the week. No supervisor or live
bot was started by this build. Startup configuration errors return nonzero;
per-cycle HTTP, JSON and other ordinary exceptions produce a UTC JSON log line
and the next cycle retries. Logs never include HTTP response bodies or keys.

Keep the state file across restarts and machine reboots. It contains no key:
only an account identifier, race window, peak, counters, cooldowns, position
entry/best-mid metadata and pending order payload. Position entry is the first
observed mid for that direction, not a reconstructed fill price; a pre-existing
holding without metadata starts tracking on first observation. Existing v2/v3
metadata and cooldowns carry forward unchanged. An exclusive lock prevents two
processes sharing the same path.
The order counter is fsynced before transmission and monotonically increases
even if the clock rolls backward. Do not delete or move the journal to reset
a counter, fill budget or drawdown halt; keep one bot instance per agent.

The bot looks up journaled orders by client ID, waits through partial fills,
and reconciles terminal results before reading fresh positions next cycle.
An uncertain request can be replayed with the identical idempotency key/body
for up to 120 seconds, only inside the race window and outside a hard halt.
An older unknown outcome pauses placements for operator reconciliation rather
than guessing. Known nonterminal journaled orders older than five minutes (or
under a hard halt) get a cancellation request; the bot waits for a terminal
read-back, not just the cancel response. Other open perpetual orders block new
placements. The
pre-existing spot bind order is never submitted, changed or cancelled by this
strategy. Do not trade the account with another process.

Missing candles fall back to mids **for valuation and capped reductions only**,
not synthetic momentum bars. A mid more than 3% away from the last closed bar
also disables fresh entries. If a held symbol cannot be valued, the cycle
places nothing. Unknown/out-of-class holdings or fills stop that cycle for
operator review. Unmarked (`at_cost`) account equity blocks additions. A fill
history outage also blocks additions and participation, but still allows
equity-driven risk reductions. Position stops/trails need a valid daily
volatility signal; missing history does not invent one. Stops are polled local
targets, not resting exchange orders or guaranteed execution prices. Outside
the configured window, there are no new placements; pending orders can still
be inspected or cancelled. Positions are not automatically flattened at the
deadline, so plan and monitor the official window yourself.

### Safe checks (no predicted.gg key needed)

```sh
python3 -m py_compile python/main.py main.py
python3 -m unittest python/test_main.py -v
python3 python/offline_check.py
```

Unit tests use explicitly mocked ledgers and synthetic fixtures; all networking
is blocked in those tests. They cover hourly candle validation, 96/288 EMA
entries and zero-bps hysteresis, 72h volatility scaling, independent altcoin
entries, buffered cap trims, persisted 2.5x stops / 2.5x-1.0x trailing locks
and two-hour stop / six-hour trailing cooldowns, restart persistence, blocked
long/short trend and participation re-entry until expiry, journal recovery
and drawdown controls, plus a simulated neutral
seven-day schedule
which checks the participation budget, tags and exposure. `offline_check.py`
uses only public Hyperliquid candles and hypothetical $10,000 sizing inputs;
it prints actual latest-bar signals and checks historical-prefix exposure
caps. It is not a returns backtest and does not call any predicted.gg endpoint.
Authenticated order execution remains untested in this build by design.

### Offline sandbox entrypoint

Root `main.py` is the sole sandbox entrypoint. It only copies the existing
`PREDICTED.json` byte for byte from `$MAKEFUN_BOT_DIR` (default `/bot`) to
`$MAKEFUN_OUTPUT_DIR/PREDICTED.json` (default `/output/PREDICTED.json`). It
creates the output directory if necessary, requires no keys, makes no network
requests and does not import the live strategy. Never alter the bound receipt.

Python copy verification:

```sh
mkdir -p /tmp/perps-bot /tmp/perps-out
cp PREDICTED.json /tmp/perps-bot/
MAKEFUN_BOT_DIR=/tmp/perps-bot MAKEFUN_OUTPUT_DIR=/tmp/perps-out python3 -P -s main.py
cmp PREDICTED.json /tmp/perps-out/PREDICTED.json && echo COPY_OK
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=aehyok&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
