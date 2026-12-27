# Candle Guard

Paper crypto perpetuals only. The design prioritizes small, controlled exposure
for the gamma-10 MPPM objective, not maximum raw returns. Returns are unproven.

## Signal

Use the last 200 completed 15-minute Hyperliquid bars (minimum 97). Reject gaps,
invalid values, wrong coin/interval and stale history; discard the forming bar.
Let sigma be the sample standard deviation of the last 96 log returns, and
z = log(close / close_32_bars_ago) / (sigma * sqrt(32)).

Enter long for z > 0.75 and EMA16/EMA64 - 1 > 0.0005. Enter short for the
symmetric negative thresholds. A held direction persists only while its signed
z > 0.20 and the EMA spread still agrees. Otherwise target flat. Near-zero
volatility or insufficient history does not produce an entry signal.

## Sizing and risk

Daily volatility estimate = sigma * sqrt(96). Before portfolio scaling,
signed target = direction * equity * min(0.12, 0.0025 / max(daily_vol, 0.005)).
Scale targets proportionally if their gross exceeds 30% of equity. Halve both
sleeve and gross budgets at 3% peak drawdown; persistently halt at 6% or a
ledger-reported liquidation, targeting zero until operator review. Size using
fresh mids, not old candle closes. Falling equity is checked every cycle.

A normal rebalance needs a 1.5%-of-equity deviation and a 30-minute symbol
cooldown. Full neutral exits bypass the size band; risk reductions bypass both
band and cooldown. Order notional estimates are capped at 12% of equity.
Reductions are prioritized; reversal closes first and opens only from a later
ledger snapshot. Fresh additions must fit both current gross and symbol room.
These are target/poll-time limits: slippage and price movement can overshoot.

An instrument must explicitly be crypto/perp with multiplier one, permitted
symbol syntax and venue quantity constraints. Spot symbols are never sent.
The API's OrderRequest does not permit an `instrument_type` field; the bot
checks instrument metadata instead. Shorts additionally require `shortable`.
Missing candles use mids only to value/trim existing positions; a >3% mid/bar
price gap disables entries too. Unvalued holdings block orders; unmarked
account equity blocks additions. No escalation to recover losses.

## Participation floor

Count deduplicated actual fills from paginated GET /v1/fills in the configured
race timestamps, not accepted-order responses. Aim for 12 versus the required
10. After two hours, and only with full risk budget and valid market data,
allow a 1%-of-equity adjustment no more than once per two hours, at most 24
participation submissions total. Prefer reducing a holding; otherwise use a
small sleeve. Do not submit adjustments below 0.5% of equity or venue minima.
The ordinary target can later unwind a neutral participation sleeve after the
cooldown. At 12 fills no extra participation is initiated. A final neutral
unwind is still allowed. Normal trend orders are not subject to this budget.

The participation routine is bounded, not a guarantee: outages, rejections,
venue minima, near-zero volatility, late startup or a risk halt can leave the
floor unmet. It deliberately does not override safety to chase qualification.

## Execution and uptime

Every placement, including participation and risk exits, uses
`mf1.<RACE_COMMIT8>.<n>`. A local exclusive lock and an atomic, fsynced journal
outside the repo reserve a monotonically increasing n before sending. Keep
that journal across all restarts; never run another strategy on the account.
Only one journaled order can be unresolved. After a timeout, look up its client
ID and replay only the identical body/key within 120 seconds and inside the
race window, without a hard halt. Old unknown outcomes pause for review.
Wait for terminal statuses, including cancelled partial fills, then recompute
from actual positions next cycle. A known open journaled remainder older than
five minutes (or under a hard halt) gets a cancel request, followed by terminal
read-back. Revalidate the crypto/perpetual symbol and tag on persisted retries,
not just new orders. The bind
order and other processes' orders are never cancelled.

The normal cycle catches errors and logs UTC JSON without response bodies or
secrets. Terminal refusals are not counted as fills and still consume the
participation attempt/cooldown budget. Transient failures cannot trigger an
unattributed retry under a fresh ID. A fill-history outage blocks additions and
participation, but does not block otherwise-safe equity-driven risk reductions.
There are no new placements outside the
configured window; there is no automatic deadline liquidation/flatten.

The root Python and TypeScript sandbox entrypoints only copy PREDICTED.json.
No authenticated trading, funded execution or profitability backtest is part
of the build's validation.
