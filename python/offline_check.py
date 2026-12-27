"""Public-candle indicator smoke test. Never calls predicted.gg or reads keys."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import importlib.util
from pathlib import Path
import sys

# File-relative loading cannot accidentally import the sandbox main.py.
spec = importlib.util.spec_from_file_location("perps_strategy", Path(__file__).with_name("main.py"))
assert spec is not None and spec.loader is not None
strategy = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = strategy
spec.loader.exec_module(strategy)


def main() -> int:
    symbols = strategy.DEFAULT_SYMBOLS.split(",")
    with ThreadPoolExecutor(max_workers=3) as pool:
        candles = dict(zip(symbols, pool.map(strategy.fetch_candles, symbols)))
    equity = 10000.0  # Hypothetical sizing input, not an account balance.
    signals = {symbol: strategy.compute_signal([r["c"] for r in rows]) for symbol, rows in candles.items()}
    targets = strategy.cap_targets({symbol: strategy.target_notional(equity, signal) for symbol, signal in signals.items()}, equity)
    assert sum(abs(x) for x in targets.values()) <= equity * strategy.GROSS_CAP + 1e-8
    for symbol, signal in signals.items():
        assert signal is not None
        assert abs(targets[symbol]) <= equity * strategy.PER_SYMBOL_CAP + 1e-8
        rows = candles[symbol]
        print(json.dumps({"symbol": symbol, "closed_bars": len(rows),
                          "last_bar_utc": datetime.fromtimestamp(rows[-1]["t"] / 1000, timezone.utc).isoformat(),
                          "close": rows[-1]["c"], "direction": signal.direction,
                          "momentum_z": round(signal.momentum_z, 4),
                          "daily_vol_pct": round(signal.daily_vol * 100, 4),
                          "target_usd_on_10000": round(targets[symbol], 2)}))
    # Historical prefixes exercise non-neutral sizing without inventing prices.
    counts = {"long": 0, "short": 0, "flat": 0}
    max_gross = 0.0
    for length in range(strategy.MIN_BARS, min(map(len, candles.values())) + 1):
        historical = {symbol: strategy.compute_signal([r["c"] for r in rows[:length]])
                      for symbol, rows in candles.items()}
        sized = strategy.cap_targets({symbol: strategy.target_notional(equity, signal)
                                      for symbol, signal in historical.items()}, equity)
        gross = sum(abs(x) for x in sized.values()) / equity
        assert gross <= strategy.GROSS_CAP + 1e-8
        max_gross = max(max_gross, gross)
        for value in sized.values():
            counts["long" if value > 0 else "short" if value < 0 else "flat"] += 1
    print(json.dumps({"historical_prefix_targets": counts, "max_gross_fraction": round(max_gross, 6),
                      "note": "indicator/sizing checks only; not a returns backtest"}))
    print("PUBLIC_CANDLES_OK gross_fraction=" + str(round(sum(abs(x) for x in targets.values()) / equity, 6)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
