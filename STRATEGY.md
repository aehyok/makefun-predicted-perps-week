# Candle Guard v3

Paper crypto perpetuals only. The design prioritizes small, controlled exposure
for the gamma-10 MPPM objective, not maximum raw returns. Returns are unproven.

## Signal

Use the last 400 completed 1-hour Hyperliquid bars (minimum 289). Request
`candleSnapshot` with interval `1h`, startTime = now_ms - 402 * 3_600_000 and
endTime = now_ms. Discard forming bars; validate each closed bar's coin,
interval, hour-aligned start and end = start + 3_600_000 - 1. Sort and
deduplicate by start time, retaining the latest 400 closed bars. Require at
least 289 contiguous hourly bars with positive finite closes; reject history
whose latest bar's close boundary is more than one hour old.

Let sigma be the sample standard deviation of the last 72 hourly log returns:

- spread = EMA96 / EMA288 - 1: 4-day / 12-day EMA trend. Each EMA starts at the
  first retained close and updates with alpha = 2 / (span + 1).
- z_main = log(close / close_96_bars_ago) / (sigma * sqrt(96)): 4-day momentum.
- z_confirm = log(close / close_48_bars_ago) / (sigma * sqrt(48)): 2-day momentum.
- ER = abs(last - first) / sum(abs(successive changes)) over the last 97
  prices: Kaufman Efficiency Ratio for 96 bars; zero if path <= 1e-12.

Enter long for spread > 0.0100 (100 bps); enter short for spread < -0.0100.
Inside that entry band, retain the previous direction only while
previous * spread > 0.0 (0-bps hysteresis exit); otherwise target flat. Entry
thresholds are strict. A strong opposite trend signals a reversal, but execution
still closes before opening the opposite direction on a later cycle.
If sigma < 1e-8, return a neutral signal with zero daily volatility and z
fields, preserving spread and ER. Fewer than 289 prices returns no signal.
ER and both momentum z-scores are observability only, not entry/hold gates.
The Signal fields remain direction, momentum_z (z_main), daily_vol,
ema_spread, efficiency_ratio and confirm_z; the last two retain defaults for
backward compatibility with existing offline consumers.

Each asset follows its own independent 4-day / 12-day EMA trend. There is no
BTC-alt alignment gate on trend entries or participation sleeves. Persisted
stop cooldowns and all execution, exposure and drawdown controls still apply.

## Sizing and risk

Daily volatility estimate = sigma * sqrt(24), using the last 72 hourly returns.
Before portfolio scaling,
signed target = direction * equity * min(0.12, 0.0028 / max(daily_vol, 0.005)).
Scale targets proportionally if their gross exceeds 28% of equity. Halve both
sleeve and gross budgets at 2.5% peak drawdown; persistently halt at 5% or a
ledger-reported liquidation, targeting zero until operator review. Size using
fresh mids, not old candle closes. Falling equity is checked every cycle.

A normal rebalance needs a 3%-of-equity deviation and a 90-minute symbol
cooldown. Full neutral exits bypass the size band, but not the holding wait.
Non-full-close orders below 0.5% of equity are skipped, including participation
and trims, with the floor checked again after quantity rounding; exact full
closes may be smaller to avoid stranding dust.
For a reducing delta, risk_trim bypasses both band and cooldown only when:

- risk_scale < 1 and abs(delta) >= 0.005 * equity; or
- current gross > (0.28 + 0.015) * equity; or
- current symbol notional > (0.12 + 0.015) * equity.

The 1.5-percentage-point trim buffer prevents small mark-to-market drift above
a cap from generating micro-sells. Targets still obey the original caps, and
new exposure has no buffer. Order notional estimates are capped at 12% of equity.
Reductions are prioritized; reversal closes first and opens only from a later
ledger snapshot. Fresh additions must fit both current gross and symbol room.
These are target/poll-time limits: slippage and price movement can overshoot.

### Position stops and trailing lock

Persist pos_meta[symbol] = {dir, entry, best} and stop_cooldown[symbol] as a
Unix timestamp in the existing atomic StateStore journal. Entry is the first
observed fresh mid for a held direction, not the actual fill cost. Initialize
entry/best on first observation or a direction change; remove metadata when
flat. Existing journal metadata carries forward unchanged on upgrade from v2;
a holding without metadata starts tracking at its first observation.
Update best with max(best, mid) for longs and min(best, mid) for shorts.

For direction d in {+1, -1}, compute:

- unreal = d * (mid / entry - 1).
- peak_gain = d * (best / entry - 1).
- pullback = d * (best - mid) / best.

With a valid signal and daily_vol > 1e-8, force target zero if unreal <=
-2.50 * daily_vol (purpose stop), and persist a two-hour entry cooldown from
that observation. Otherwise force target zero if peak_gain >= 2.50 * daily_vol
and pullback >= 1.00 * daily_vol (purpose trail). Trailing exits do not add a
stop cooldown. New entries, including participation sleeves, are blocked while
now < stop_cooldown[symbol]. Existing reductions are never blocked by it.

Forced exits bypass both ordinary rebalance band and holding wait, and use
purpose stop or trail (other risk trims use risk). They still respect order
caps, venue tradability, the race window and unresolved-order reconciliation.
An oversized position may therefore require multiple reconciled orders to
flatten. Persist changed entry/best/cooldown metadata even on hold cycles.
These are local polled exits, not exchange-native resting stops or guaranteed
loss/profit limits. If the volatility signal is unavailable, position stops
cannot be evaluated; independent equity/cap risk reductions remain available.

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
New sleeves must obey persisted stop cooldowns, with no BTC alignment gate.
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

The sole root sandbox entrypoint, main.py, only copies PREDICTED.json.
No authenticated trading, funded execution or profitability backtest is part
of the build's validation.

## Upgrade rationale and evidence scope

The supplied out-of-sample evaluation motivated replacing v2's 15-minute,
16-hour momentum gates and tight stops with the slower EMA trend and wider
volatility exits. The reported 180-day BTC/ETH/SOL evaluation gives v3
+$11,460 PnL, +0.191 MPPM, 3.71% maximum drawdown and 304 orders at 1x fees,
versus v2's +$739, -0.001 MPPM, 4.13% and 688 orders. It reports positive
MPPM at 2x/3x fees, improvement on all seven pair subsets, three positive
quarters out of four, and 29 positive rolling seven-day windows out of 54
(versus 24 for v2). These are user-supplied research results, not independently
reproduced by this build, not live execution evidence and not a guarantee of
future returns. Unit tests check formulas and safety invariants;
`python/offline_check.py` checks real public candles and hypothetical sizing,
not PnL or MPPM.
