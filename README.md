# makefun-predicted-perps-week

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/aehyok/makefun-predicted-perps-week/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/aehyok/makefun-predicted-perps-week/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

## Candle Guard v2: paper crypto perpetuals

Competition entry for `predicted-perps-week-01`. The live implementation is
`python/main.py`: Python 3.13, standard library only, on Linux/POSIX. It trades
predicted.gg **paper** crypto perpetuals, not a funded exchange account.
The unchanged Node starter is not this strategy; do not run both bots.

### Strategy

- Fetch up to 200 **closed 15-minute Hyperliquid candles** per symbol, with at
  least 97 contiguous bars. Enter only when 64-bar (16h) momentum z exceeds
  1.25, 32-bar (8h) confirmation z exceeds 0.50, EMA24/EMA96 (6h/24h) spread
  exceeds 0.30%, and the 64-bar Kaufman Efficiency Ratio is at least 0.20.
  Shorts use symmetric negative momentum/spread thresholds. Hold a direction
  while signed main z exceeds 0.25 and the spread still agrees.
- New altcoin entries must agree with BTC's EMA spread when a BTC signal is
  available; a zero BTC spread also blocks them. Existing holds and exits are
  unaffected. This gate also applies to new participation sleeves.
- Size inversely to 96-bar realized daily volatility, targeting 0.28% of equity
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
- Persist observed position entry and best mids. Stop out at a loss of 1.10x
  daily volatility and block new entries in that symbol for two hours. After a
  favorable excursion of 1.20x daily volatility, close on a pullback of 0.55x
  daily volatility from the best mid. Stops/trails bypass the ordinary size
  band and wait, but still obey execution safeguards and order caps.
- At 2.5% drawdown from the persisted equity peak, halve risk budgets. At 5%,
  latch a zero-exposure target; qualifying risk reductions bypass the normal
  cooldown. A
  liquidation detected in the ledger also latches the halt. These are risk
  controls, not guaranteed loss limits: execution, price gaps and outages matter.
- After two hours, if the configured window has fewer than 12 actual fills,
  allow at most one extra 1%-of-equity participation adjustment every two hours.
  Prefer reducing existing exposure. Otherwise open a tiny sleeve which the
  normal neutral target can close after the holding interval. Stop additional
  participation at 12 fills or 24 participation attempts; BTC alignment and
  stop cooldowns also apply to new sleeves, and risk controls win.

See `STRATEGY.md` for formulas and execution safeguards. Fees, spreads and
funding can outweigh the signal. No claim of positive MPPM, profitability or a
guaranteed qualification is made; the owner must monitor the official window.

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
holding starts tracking on the first v2 observation. An exclusive lock prevents
two processes sharing the same path.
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
python3 -m unittest discover -s python -p 'test_*.py' -v
python3 -P -s python/offline_check.py
```

Unit tests use explicitly mocked ledgers and synthetic fixtures; all networking
is blocked in those tests. They cover buffered cap trims, entry confirmation and
chop filtering, BTC alignment, persisted stops/trails and cooldowns, plus a
simulated neutral seven-day schedule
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
