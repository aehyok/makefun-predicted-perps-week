# Candle Guard v2

Paper crypto perpetuals only. The design prioritizes small, controlled exposure
for the gamma-10 MPPM objective, not maximum raw returns. Returns are unproven.

## Signal

Use the last 200 completed 15-minute Hyperliquid bars (minimum 97). Reject gaps,
invalid values, wrong coin/interval and stale history; discard the forming bar.
Let sigma be the sample standard deviation of the last 96 log returns:

- z_main = log(close / close_64_bars_ago) / (sigma * sqrt(64)): 16h momentum.
- z_confirm = log(close / close_32_bars_ago) / (sigma * sqrt(32)): 8h confirmation.
- spread = EMA24 / EMA96 - 1: 6h/24h trend agreement.
- ER = abs(last - first) / sum(abs(successive changes)) over the last 65
  prices: Kaufman Efficiency Ratio for 64 bars; zero if path <= 1e-12.

Enter long only for ER >= 0.20, z_main > 1.25, z_confirm > 0.50 and spread >
0.0030 (30 bps). Enter short for the symmetric negative momentum/spread
thresholds with the same ER floor. A held direction persists while its signed
z_main > 0.25 and the spread still agrees, even if entry confirmation or ER
has weakened. Otherwise target flat. Near-zero volatility or insufficient
history does not produce an entry signal. The first four Signal fields remain
direction, momentum_z (now z_main), daily_vol and ema_spread; defaulted
efficiency_ratio and confirm_z fields preserve existing offline consumers.

For a new altcoin position, require target * BTC EMA spread > 0 when a BTC
signal is available. A zero BTC spread blocks new alt entries too; missing BTC
signals do not impose this additional gate. This never blocks holds or exits
of existing positions, and also applies to new participation sleeves.

## Sizing and risk

Daily volatility estimate = sigma * sqrt(96). Before portfolio scaling,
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
flat. For a pre-existing holding, tracking begins at the first v2 observation.
Update best with max(best, mid) for longs and min(best, mid) for shorts.

For direction d in {+1, -1}, compute:

- unreal = d * (mid / entry - 1).
- peak_gain = d * (best / entry - 1).
- pullback = d * (best - mid) / best.

With a valid signal and daily_vol > 1e-8, force target zero if unreal <=
-1.10 * daily_vol (purpose stop), and persist a two-hour entry cooldown from
that observation. Otherwise force target zero if peak_gain >= 1.20 * daily_vol
and pullback >= 0.55 * daily_vol (purpose trail). Trailing exits do not add a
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
New sleeves must obey BTC alignment and persisted stop cooldowns.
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
