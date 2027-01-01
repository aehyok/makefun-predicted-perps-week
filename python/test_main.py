"""Offline fixtures and mocked ledger tests: no credentials, network, or orders."""

from contextlib import redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time
import unittest
from unittest.mock import call, patch

spec = importlib.util.spec_from_file_location("perps_strategy", Path(__file__).with_name("main.py"))
assert spec is not None and spec.loader is not None
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)

BTC = "BTC-PERP.HYPERLIQUID"
ETH = "ETH-PERP.HYPERLIQUID"
SOL = "SOL-PERP.HYPERLIQUID"


def instrument(symbol=BTC):
    return {"symbol": symbol, "asset_class": "crypto", "instrument_type": "perp",
            "multiplier": "1", "qty_increment": "0.00001", "min_qty": "0.00001",
            "shortable": True, "tradable": True, "close_only": False}


def bar_fixture(count=402):
    now = (int(time.time() * 1000) // m.BAR_MS) * m.BAR_MS + 1234
    rows = [{"t": now - 1234 - i * m.BAR_MS,
             "T": now - 1234 - (i - 1) * m.BAR_MS - 1,
             "s": "BTC", "i": "1h", "c": str(100 + 0.1 * math.sin(i))}
            for i in range(count - 1, -1, -1)]
    return rows, now


class Indicators(unittest.TestCase):
    def setUp(self):
        guard = patch.object(m, "fetch_json", side_effect=AssertionError("network is forbidden in unit tests"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_v3_1_parameters_and_unchanged_risk_limits(self):
        expected = {
            "BAR_MS": 3_600_000, "CANDLE_INTERVAL": "1h", "MAX_BARS": 400,
            "MIN_BARS": 289, "VOL_LOOKBACK": 72, "EMA_FAST": 96, "EMA_SLOW": 288,
            "SPREAD_ENTER": 0.0100, "SPREAD_EXIT": 0.0, "STOP_VOL_MULT": 2.50,
            "TRAIL_ACTIVATE_VOL": 2.50, "TRAIL_DIST_VOL": 1.00,
            "STOP_COOLDOWN_SECONDS": 7200, "TRAIL_COOLDOWN_SECONDS": 21600,
            "PER_SYMBOL_CAP": 0.12, "GROSS_CAP": 0.28,
            "DAILY_VOL_TARGET": 0.0028, "REBALANCE_BAND": 0.030, "TRIM_BUFFER": 0.015,
            "MIN_ORDER_FRACTION": 0.005, "ORDER_CAP": 0.12, "HOLD_SECONDS": 5400,
            "SOFT_DRAWDOWN": 0.025, "HARD_DRAWDOWN": 0.05, "PARTICIPATION_GOAL": 12,
            "PARTICIPATION_MAX": 24, "PARTICIPATION_INTERVAL": 7200,
        }
        for name, value in expected.items():
            with self.subTest(parameter=name):
                self.assertEqual(getattr(m, name), value)

    def test_flat_and_insufficient(self):
        self.assertIsNone(m.compute_signal([100] * (m.MIN_BARS - 1)))
        signal = m.compute_signal([100] * m.MIN_BARS, previous=1)
        self.assertEqual(signal, m.Signal(0, 0.0, 0.0, 0.0, 0.0, 0.0))
        self.assertEqual(m.target_notional(10000, signal), 0)

    def test_long_and_short(self):
        for direction in [1, -1]:
            prices = [100 * math.exp(direction * i * 0.001 + 0.0002 * math.sin(i)) for i in range(m.MAX_BARS)]
            signal = m.compute_signal(prices)
            self.assertEqual(signal.direction, direction)
            self.assertGreater(direction * m.target_notional(10000, signal), 0)

    def test_sizing_decreases_as_vol_increases(self):
        low = m.Signal(1, 1, 0.03, 0.01)
        high = m.Signal(1, 1, 0.10, 0.01)
        self.assertGreater(m.target_notional(10000, low), m.target_notional(10000, high))
        self.assertLessEqual(abs(m.target_notional(10000, low)), 1200)
        self.assertEqual(m.target_notional(10000, low, 0), 0)

    def test_portfolio_cap(self):
        targets = m.cap_targets({BTC: 1200, ETH: -1200, SOL: 1200}, 10000)
        self.assertLessEqual(sum(abs(x) for x in targets.values()), 10000 * m.GROSS_CAP)
        self.assertAlmostEqual(targets[ETH], -10000 * m.GROSS_CAP / 3)

    def test_efficiency_ratio_uses_last_lookback_prices(self):
        self.assertEqual(m.efficiency_ratio([], 64), 0.0)
        self.assertEqual(m.efficiency_ratio([100] * 65, 64), 0.0)
        self.assertEqual(m.efficiency_ratio([0, 100, 101, 102], 2), 1.0)
        self.assertEqual(m.efficiency_ratio([102, 101, 100], 2), 1.0)
        self.assertEqual(m.efficiency_ratio([100, 101, 100], 2), 0.0)

    def test_efficiency_ratio_is_observability_not_an_entry_gate(self):
        for direction in [1, -1]:
            prices = [100 * math.exp(direction * (0.001 * i + 0.003 * (-1) ** i)) for i in range(m.MAX_BARS)]
            signal = m.compute_signal(prices)
            self.assertGreater(direction * signal.ema_spread, m.SPREAD_ENTER)
            self.assertLess(signal.efficiency_ratio, 0.20)
            self.assertEqual(signal.direction, direction)

    def test_momentum_confirmation_is_observability_not_an_entry_gate(self):
        for direction in [1, -1]:
            prices = [100 * math.exp(direction * (0.004 * min(i, 351) - 0.001 * max(0, i - 351))
                                     + 0.0002 * math.sin(i)) for i in range(m.MAX_BARS)]
            signal = m.compute_signal(prices)
            self.assertGreater(direction * signal.ema_spread, m.SPREAD_ENTER)
            self.assertLess(direction * signal.confirm_z, 0)
            self.assertEqual(signal.direction, direction)
            self.assertEqual(m.compute_signal(prices, direction).direction, direction)
            self.assertEqual(m.compute_signal(prices, -direction).direction, direction)

    def test_ema_entry_and_zero_bps_hysteresis_exit(self):
        prices = [100 + 0.1 * math.sin(i) for i in range(m.MIN_BARS)]
        for spread in [-0.011, -0.009, -0.0001, 0.0, 0.0001, 0.009, 0.011]:
            for previous in [-1, 0, 1]:
                with self.subTest(spread=spread, previous=previous):
                    expected = (1 if spread > 0.01 else -1 if spread < -0.01
                                else previous if previous * spread > 0 else 0)
                    with patch.object(m, "ema", side_effect=[1.0 + spread, 1.0]) as mocked:
                        signal = m.compute_signal(prices, previous)
                    self.assertEqual(signal.direction, expected)
                    self.assertEqual(mocked.call_args_list, [call(prices, 96), call(prices, 288)])

    def test_ema_entry_threshold_is_strict(self):
        prices = [100 + 0.1 * math.sin(i) for i in range(m.MIN_BARS)]
        for direction in [-1, 1]:
            fast = 1.0 + direction * 0.01
            exact_spread = fast / 1.0 - 1.0
            with patch.object(m, "SPREAD_ENTER", abs(exact_spread)):
                for previous in [0, direction, -direction]:
                    with patch.object(m, "ema", side_effect=[fast, 1.0]):
                        signal = m.compute_signal(prices, previous)
                    self.assertEqual(signal.direction, direction if previous == direction else 0)

    def test_near_zero_volatility_cannot_enter_or_hold_even_with_trend(self):
        prices = [100 * math.exp(0.001 * i) for i in range(m.MAX_BARS)]
        signal = m.compute_signal(prices, previous=1)
        self.assertGreater(signal.ema_spread, m.SPREAD_ENTER)
        self.assertEqual(signal.direction, 0)
        self.assertEqual((signal.momentum_z, signal.daily_vol, signal.confirm_z), (0.0, 0.0, 0.0))

    def test_signal_formulas_and_backward_compatible_fields(self):
        prices = [100 * math.exp(0.001 * i + 0.0002 * math.sin(i)) for i in range(m.MIN_BARS)]
        signal = m.compute_signal(prices)
        sigma = statistics.stdev([math.log(b / a) for a, b in zip(prices, prices[1:])][-72:])
        self.assertAlmostEqual(signal.momentum_z, math.log(prices[-1] / prices[-97]) / (sigma * math.sqrt(96)))
        self.assertAlmostEqual(signal.confirm_z, math.log(prices[-1] / prices[-49]) / (sigma * math.sqrt(48)))
        self.assertAlmostEqual(signal.daily_vol, sigma * math.sqrt(24))
        self.assertAlmostEqual(signal.ema_spread, m.ema(prices, 96) / m.ema(prices, 288) - 1)
        self.assertAlmostEqual(signal.efficiency_ratio, m.efficiency_ratio(prices, 96))
        self.assertEqual(signal.direction, 1)
        self.assertEqual(m.Signal(1, 2, 0.02, 0.01).confirm_z, 0.0)
        self.assertEqual(m.Signal(1, 2, 0.02, 0.01).efficiency_ratio, 0.0)

    def test_volatility_uses_only_last_72_hourly_returns(self):
        prices = [100 * math.exp(0.001 * i + (0.02 if i < 327 else 0.0002) * math.sin(i))
                  for i in range(m.MAX_BARS)]
        returns = [math.log(b / a) for a, b in zip(prices, prices[1:])]
        signal = m.compute_signal(prices)
        self.assertAlmostEqual(signal.daily_vol, statistics.stdev(returns[-72:]) * math.sqrt(24))
        self.assertNotAlmostEqual(signal.daily_vol, statistics.stdev(returns[-96:]) * math.sqrt(24))

    def test_signal_uses_only_last_400_prices(self):
        prices = [100 * math.exp(0.001 * i + 0.0002 * math.sin(i)) for i in range(m.MAX_BARS)]
        self.assertEqual(m.compute_signal([float("nan")] * 20 + prices), m.compute_signal(prices))

    def test_bad_prices(self):
        for value in [0, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                m.compute_signal([100] * (m.MIN_BARS - 1) + [value])

    def test_closed_sorted_deduplicated(self):
        rows, now = bar_fixture()
        bars = m.clean_candles(list(reversed(rows)) + [rows[-2]], now, "BTC")
        self.assertEqual(len(bars), 400)
        self.assertEqual(bars[0]["t"], rows[-401]["t"])
        self.assertLess(bars[-1]["t"] + m.BAR_MS - 1, now)
        self.assertNotEqual(bars[-1]["t"], rows[-1]["t"])
        self.assertTrue(all(b["t"] - a["t"] == 3_600_000 for a, b in zip(bars, bars[1:])))

    def test_bad_candles(self):
        rows, now = bar_fixture()
        for broken in [None, {}, [], rows[:-5], rows[:100] + rows[101:],
                       [{**r, "c": "nan"} for r in rows]]:
            with self.assertRaises(ValueError):
                m.clean_candles(broken, now, "BTC")
        with self.assertRaises(ValueError):
            m.clean_candles(rows, now, "ETH")

    def test_hourly_candle_identity_validation(self):
        rows, now = bar_fixture()
        for changes in [{"t": rows[100]["t"] + 1}, {"T": rows[100]["T"] - 1},
                        {"s": "ETH"}, {"s": None}, {"i": "15m"}, {"i": None}]:
            with self.subTest(changes=changes):
                broken = rows[:100] + [{**rows[100], **changes}] + rows[101:]
                with self.assertRaises(ValueError):
                    m.clean_candles(broken, now, "BTC")

    def test_minimum_closed_hourly_history_and_staleness_boundary(self):
        rows, now = bar_fixture(m.MIN_BARS + 1)
        self.assertEqual(len(m.clean_candles(rows, now, "BTC")), 289)
        with self.assertRaises(ValueError):
            m.clean_candles(rows[1:], now, "BTC")
        closed = rows[:-1]
        latest_close = closed[-1]["t"] + m.BAR_MS
        self.assertEqual(len(m.clean_candles(closed, latest_close + m.BAR_MS, "BTC")), 289)
        with self.assertRaises(ValueError):
            m.clean_candles(closed, latest_close + m.BAR_MS + 1, "BTC")

    def test_fetch_hourly_candles_request_and_default_clock(self):
        rows, now = bar_fixture()
        for supplied_now in [now, None]:
            with patch.object(m.time, "time", return_value=now / 1000), \
                    patch.object(m, "fetch_json", return_value=rows) as fetch:
                bars = m.fetch_candles(BTC, supplied_now)
            self.assertEqual(len(bars), 400)
            fetch.assert_called_once_with(m.PUBLIC_URL, {"type": "candleSnapshot", "req": {
                "coin": "BTC", "interval": "1h", "startTime": now - 402 * 3_600_000, "endTime": now,
            }})
        with patch.object(m, "fetch_json") as fetch:
            with self.assertRaises(ValueError):
                m.fetch_candles("BTC-USD", now)
            fetch.assert_not_called()

    def test_perp_only(self):
        self.assertTrue(m.is_perp(BTC))
        for symbol in ["BTC-USD", "BTC", "ETH/USD", "BTC-PERP.OTHER", BTC + "\n"]:
            self.assertFalse(m.is_perp(symbol))


class Execution(unittest.TestCase):
    def setUp(self):
        scratch = Path(os.environ.get("TMPDIR", str(Path.home() / ".hermes/cache/scratch")))
        scratch.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=scratch, prefix="perps-tests-")
        self.store = m.StateStore(Path(self.tmp.name) / "state.json")
        now = time.time()
        self.store.data.update(race_start=now - 10800, race_end=now + 86400)
        self.bot = m.Bot("https://api.predicted.gg", "", "abcdef12", [BTC], self.store)
        self.posts = []
        self.qty = "0"
        self.position_symbol = BTC
        self.price = 100.0
        self.equity = 10000.0
        self.fills = []
        self.open_orders = []
        self.signal = m.Signal(0, 0, 0.02, 0)
        self.bot.api = self.api
        self.bot.market = lambda symbol, previous: (self.price, self.signal)
        self.guard = patch.object(m, "fetch_json", side_effect=AssertionError("network is forbidden in unit tests"))
        self.guard.start()
        self.sink = io.StringIO()
        self.redirect = redirect_stdout(self.sink)
        self.redirect.__enter__()

    def tearDown(self):
        self.redirect.__exit__(None, None, None)
        self.guard.stop()
        self.store.lock.close()
        self.tmp.cleanup()

    def api(self, path, payload=None, **kwargs):
        if payload is not None:
            self.assertEqual(path, "/v1/orders")
            self.posts.append(dict(payload))
            return {"order": {"status": "accepted"}}
        if path == "/v1/account":
            return {"equity": str(self.equity), "agent_id": "offline-agent"}
        if path == "/v1/positions":
            return {"items": [] if Decimal(self.qty) == 0 else [
                {"symbol": self.position_symbol, "qty": self.qty, "asset_class": "crypto", "instrument_type": "perp"}]}
        if path.startswith("/v1/orders?status=open"):
            return {"items": self.open_orders, "has_more": False}
        if path.startswith("/v1/fills?"):
            return {"items": self.fills, "has_more": False}
        if path.startswith("/v1/instruments/"):
            return instrument(path.rsplit("/", 1)[-1])
        if path.startswith("/v1/orders?client_order_id="):
            return {"items": [], "has_more": False}
        raise AssertionError("unexpected mocked route")

    def submit(self, delta: float, qty: float = 0.0, **kwargs):
        return self.bot.submit(BTC, delta, qty, 100.0, instrument(), 10000.0, "trend", **kwargs)

    def test_restart_ids_and_clock_rollback(self):
        with patch.object(m.time, "time_ns", return_value=100):
            first = self.store.next_id("abcdef12")
        self.store.lock.close()
        self.store = m.StateStore(Path(self.tmp.name) / "state.json")
        with patch.object(m.time, "time_ns", return_value=50):
            second = self.store.next_id("abcdef12")
        self.assertNotEqual(first, second)
        self.assertGreater(int(second.split(".")[-1]), int(first.split(".")[-1]))
        self.assertRegex(second, r"^mf1\.abcdef12\.[0-9]+$")

    def test_lock_excludes_second_process(self):
        with self.assertRaises(BlockingIOError):
            m.StateStore(Path(self.tmp.name) / "state.json")

    def test_state_cannot_live_in_repo(self):
        with self.assertRaises(ValueError):
            m.StateStore(Path(__file__).with_name("forbidden-state.json"))

    def test_spot_order_blocked(self):
        bad = instrument("BTC-USD")
        with self.assertRaises(ValueError):
            self.bot.submit("BTC-USD", 100, 0, 100, bad, 10000, "trend")
        self.assertEqual(self.posts, [])

    def test_long_and_short_payloads(self):
        self.submit(100)
        self.assertEqual(self.posts[-1]["side"], "buy")
        self.store.data.pop("pending")  # Simulate a terminal ledger reconciliation.
        self.submit(-100)
        self.assertEqual(self.posts[-1]["side"], "sell")
        for body in self.posts:
            self.assertEqual(body["asset_class"], "crypto")
            self.assertEqual(body["symbol"], BTC)
            self.assertRegex(body["client_order_id"], r"^mf1\.abcdef12\.[0-9]+$")
            self.assertNotIn("instrument_type", body)  # Not a legal OrderRequest field.
            self.assertIn("qty", body)
            self.assertNotIn("notional", body)

    def test_oversized_close_respects_order_cap(self):
        self.submit(-5000, qty=50)
        self.assertLessEqual(Decimal(self.posts[-1]["qty"]) * 100, Decimal("1200"))

    def test_short_close_cannot_flip_long(self):
        self.submit(1000, qty=-1)
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("1"))

    def test_exact_close_preserves_decimal_text(self):
        text = "0.123456789123456789"
        self.submit(-100, qty=float(text), qty_text=text)
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal(text))

    def test_minimum_quantity(self):
        self.assertFalse(self.submit(0.00001))
        self.assertFalse(self.posts)

    def test_minimum_order_fraction_except_full_close(self):
        self.assertFalse(self.submit(49.99))
        self.assertFalse(self.submit(-49.99, qty=5))
        self.assertFalse(self.posts)
        self.assertTrue(self.submit(-10, qty=0.1, qty_text="0.100000000000000000"))
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("0.1"))

    def test_minimum_order_fraction_checked_after_rounding(self):
        venue = {**instrument(), "qty_increment": "0.0001"}
        self.assertFalse(self.bot.submit(BTC, -52.70, 0.0107, 61000.0, venue, 10000.0, "risk"))
        self.assertFalse(self.posts)
        self.assertNotIn("seq", self.store.data)
        self.assertNotIn("last_order", self.store.data)
        self.assertTrue(self.bot.submit(BTC, 61.0, 0.0, 61000.0, venue, 10000.0, "trend"))
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("0.001"))

    def test_cap_drift_within_buffer_does_not_micro_trim(self):
        self.qty = "12.01"
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["last_participation"] = time.time()
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)
        # Even a deviation over the minimum order size remains inside the band.
        self.qty = "13"
        self.store.data["last_order"] = {BTC: time.time()}
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)

    def test_symbol_breach_beyond_buffer_trims_despite_hold(self):
        self.qty = "13.6"
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["last_order"] = {BTC: time.time()}
        self.assertEqual(self.bot.run_step()["status"], "risk")
        self.assertEqual(self.posts[-1]["side"], "sell")
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("1.6"))

    def test_gross_trim_buffer_independent_of_symbol_cap(self):
        self.bot.symbols = [BTC, ETH, SOL]
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["last_order"] = {symbol: time.time() for symbol in self.bot.symbols}
        self.store.data["last_participation"] = time.time()
        qty = "9.66666"

        def api(path, payload=None, **kwargs):
            if path == "/v1/positions":
                return {"items": [{"symbol": symbol, "qty": qty, "asset_class": "crypto",
                                   "instrument_type": "perp"} for symbol in self.bot.symbols]}
            return self.api(path, payload, **kwargs)

        self.bot.api = api
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)
        qty = "10"
        self.assertEqual(self.bot.run_step()["status"], "risk")
        self.assertEqual(self.posts[-1]["side"], "sell")
        notional = Decimal(self.posts[-1]["qty"]) * 100
        self.assertGreaterEqual(notional, Decimal("50"))
        self.assertLess(notional, Decimal("300"))

    def test_soft_risk_micro_delta_does_not_bypass_hold(self):
        self.store.data["peak"] = self.equity / 0.97
        self.qty = "6.01"
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["last_order"] = {BTC: time.time()}
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)

    def configure_alt(self, direction=1, btc_spread=-0.01):
        self.bot.symbols = [ETH, BTC]
        self.position_symbol = ETH
        self.signal = m.Signal(direction, direction * 2, 0.02, direction * 0.01)
        btc_signal = m.Signal(0, 0, 0.02, btc_spread)
        self.bot.market = lambda symbol, previous: (self.price, self.signal if symbol == ETH else btc_signal)

    def test_alt_entries_ignore_opposing_or_zero_btc_trend(self):
        for direction in [1, -1]:
            for spread in [-direction * 0.01, 0.0]:
                with self.subTest(direction=direction, btc_spread=spread):
                    self.configure_alt(direction, spread)
                    self.store.data["last_participation"] = time.time()
                    self.assertEqual(self.bot.run_step()["status"], "trend")
                    self.assertEqual(self.posts[-1]["symbol"], ETH)
                    self.assertEqual(self.posts[-1]["side"], "buy" if direction > 0 else "sell")
                    self.store.data.pop("pending")
                    self.store.data.pop("last_order")

    def test_alt_entries_with_aligned_btc_trend(self):
        for direction in [1, -1]:
            with self.subTest(direction=direction):
                self.configure_alt(direction, direction * 0.01)
                self.assertEqual(self.bot.run_step()["status"], "trend")
                self.assertEqual(self.posts[-1]["symbol"], ETH)
                self.assertEqual(self.posts[-1]["side"], "buy" if direction > 0 else "sell")
                self.store.data.pop("pending")
                self.store.data.pop("last_order")

    def test_independent_alt_trend_hold_and_exit(self):
        self.configure_alt()
        self.qty = "12"
        self.store.data["last_participation"] = time.time()
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)
        self.signal = m.Signal(0, 0, 0.02, 0)
        self.assertEqual(self.bot.run_step()["status"], "trend")
        self.assertEqual(self.posts[-1]["symbol"], ETH)
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("12"))

    def test_alt_participation_ignores_btc_trend_but_obeys_stop_cooldown(self):
        for direction in [1, -1]:
            with self.subTest(direction=direction):
                self.configure_alt(direction, -direction * 0.01)
                self.signal = m.Signal(direction, direction * 2, 0.20, direction * 0.01)
                self.bot.market = lambda symbol, previous: (100, self.signal if symbol == ETH else m.Signal(0, 0, 0, 0))
                self.store.data["stop_cooldown"][ETH] = time.time() + 7200
                self.assertEqual(self.bot.run_step()["status"], "hold")
                self.assertFalse(self.posts)
                self.store.data["stop_cooldown"][ETH] = time.time() - 1
                self.assertEqual(self.bot.run_step()["status"], "participation")
                self.assertEqual(self.posts[-1]["symbol"], ETH)
                self.assertEqual(self.posts[-1]["side"], "buy" if direction > 0 else "sell")
                self.store.data.pop("pending")
                self.store.data.pop("last_order")
                self.store.data.pop("last_participation")
                self.posts.clear()

    def test_alt_trend_entry_still_obeys_stop_cooldown(self):
        self.configure_alt()
        self.store.data["last_participation"] = time.time()
        self.store.data["stop_cooldown"][ETH] = time.time() + 7200
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)

    def reopen_store(self):
        self.store.lock.close()
        self.store = m.StateStore(Path(self.tmp.name) / "state.json")
        self.bot.store = self.store

    def test_stop_loss_and_cooldown_persist_and_expire(self):
        now = time.time()
        self.qty = "1"
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["pos_meta"][BTC] = {"dir": 1, "entry": 100.0, "best": 100.0}
        self.store.data["last_order"] = {BTC: now}
        self.price = 94.9
        with patch.object(m.time, "time", return_value=now):
            self.assertEqual(self.bot.run_step()["status"], "stop")
        self.assertEqual(self.posts[-1]["side"], "sell")
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("1"))
        self.reopen_store()
        self.assertEqual(self.store.data["pos_meta"][BTC]["entry"], 100.0)
        self.assertEqual(self.store.data["stop_cooldown"][BTC], now + m.STOP_COOLDOWN_SECONDS)
        self.store.data.pop("pending")  # Mock a terminal full fill.
        self.qty = "0"
        self.price = 100.0
        with patch.object(m.time, "time", return_value=now + m.HOLD_SECONDS + 1):
            self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertEqual(len(self.posts), 1)
        self.assertNotIn(BTC, self.store.data["pos_meta"])
        self.reopen_store()
        self.assertNotIn(BTC, self.store.data["pos_meta"])
        self.assertIn(BTC, self.store.data["stop_cooldown"])
        with patch.object(m.time, "time", return_value=now + m.STOP_COOLDOWN_SECONDS + 1):
            self.assertEqual(self.bot.run_step()["status"], "trend")
        self.assertEqual(self.posts[-1]["side"], "buy")

    def test_short_stop_and_volatility_scaled_threshold(self):
        self.qty = "-1"
        self.signal = m.Signal(-1, -2, 0.04, -0.01)
        self.store.data["pos_meta"][BTC] = {"dir": -1, "entry": 100.0, "best": 100.0}
        self.store.data["last_order"] = {BTC: time.time()}
        self.price = 106.0
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)
        self.assertNotIn(BTC, self.store.data["stop_cooldown"])
        self.signal = m.Signal(-1, -2, 0.02, -0.01)
        self.assertEqual(self.bot.run_step()["status"], "stop")
        self.assertEqual(self.posts[-1]["side"], "buy")

    def test_stop_threshold_is_2_5x_daily_vol_long_and_short(self):
        for direction in [1, -1]:
            with self.subTest(direction=direction):
                self.qty = str(direction)
                self.signal = m.Signal(direction, direction * 2, 0.02, direction * 0.01)
                self.store.data["pos_meta"][BTC] = {"dir": direction, "entry": 100.0, "best": 100.0}
                self.store.data["last_order"] = {BTC: time.time()}
                self.price = 100 * (1 - direction * 0.0499)
                self.assertEqual(self.bot.run_step()["status"], "hold")
                self.assertFalse(self.posts)
                self.price = 100 * (1 - direction * 0.0501)
                self.assertEqual(self.bot.run_step()["status"], "stop")
                self.assertEqual(self.posts[-1]["side"], "sell" if direction > 0 else "buy")
                self.store.data.pop("pending")
                self.store.data["stop_cooldown"].pop(BTC)
                self.posts.clear()

    def test_forced_stop_can_fully_close_below_minimum(self):
        self.qty = "0.1"
        self.price = 94.9
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["pos_meta"][BTC] = {"dir": 1, "entry": 100.0, "best": 100.0}
        self.store.data["last_order"] = {BTC: time.time()}
        self.assertEqual(self.bot.run_step()["status"], "stop")
        self.assertEqual(self.posts[-1]["qty"], "0.1")

    def test_trailing_profit_lock_long_and_short_persisted(self):
        now = time.time()
        for direction, best, retraced in [(1, 106.0, 103.0), (-1, 94.0, 97.0)]:
            with self.subTest(direction=direction):
                self.qty = str(direction)
                self.signal = m.Signal(direction, direction * 2, 0.02, direction * 0.01)
                self.store.data["pos_meta"][BTC] = {"dir": direction, "entry": 100.0, "best": 100.0}
                self.store.data["last_order"] = {BTC: now}
                self.price = best
                self.assertEqual(self.bot.run_step()["status"], "hold")
                self.reopen_store()
                self.assertEqual(self.store.data["pos_meta"][BTC]["best"], best)
                self.price = retraced
                with patch.object(m.time, "time", return_value=now):
                    self.assertEqual(self.bot.run_step()["status"], "trail")
                self.assertEqual(self.posts[-1]["side"], "sell" if direction > 0 else "buy")
                self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("1"))
                self.reopen_store()
                self.assertEqual(self.store.data["stop_cooldown"][BTC], now + 21600)
                self.store.data.pop("pending")
                self.store.data["stop_cooldown"].pop(BTC)

    def check_trailing_cooldown_reentry(self, direction, participation=False):
        now = time.time()
        self.qty = str(direction)
        self.price = 103.0 if direction > 0 else 97.0
        self.signal = m.Signal(direction, direction * 2, 0.02, direction * 0.011)
        self.store.data["pos_meta"][BTC] = {
            "dir": direction, "entry": 100.0, "best": 106.0 if direction > 0 else 94.0,
        }
        self.store.data["last_order"] = {BTC: now}
        with patch.object(m.time, "time", return_value=now):
            self.assertEqual(self.bot.run_step()["status"], "trail")
        self.reopen_store()
        self.assertEqual(self.store.data["stop_cooldown"][BTC], now + 21600)
        self.assertIn("pending", self.store.data)
        self.store.data.pop("pending")  # Mock a terminal full fill, not live execution.
        self.qty = "0"
        self.price = 100.0
        if participation:
            # Keep the normal target below the rebalance band to isolate sleeves.
            self.signal = m.Signal(direction, direction * 2, 0.20, direction * 0.011)
        self.store.save()
        self.reopen_store()
        for elapsed in [0, m.HOLD_SECONDS + 1, 7201, 21599]:
            with self.subTest(elapsed=elapsed), patch.object(m.time, "time", return_value=now + elapsed):
                self.assertEqual(self.bot.run_step()["status"], "hold")
            self.assertEqual(len(self.posts), 1)
            self.assertNotIn("pending", self.store.data)
            self.assertNotIn(BTC, self.store.data["pos_meta"])
            self.reopen_store()
            self.assertEqual(self.store.data["stop_cooldown"][BTC], now + 21600)
        with patch.object(m.time, "time", return_value=now + 21600):
            self.assertEqual(self.bot.run_step()["status"], "participation" if participation else "trend")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[-1]["symbol"], BTC)
        self.assertEqual(self.posts[-1]["side"], "buy" if direction > 0 else "sell")

    def test_trailing_cooldown_blocks_long_trend_reentry_until_expiry(self):
        self.check_trailing_cooldown_reentry(1)

    def test_trailing_cooldown_blocks_short_trend_reentry_until_expiry(self):
        self.check_trailing_cooldown_reentry(-1)

    def test_trailing_cooldown_blocks_long_participation_until_expiry(self):
        self.check_trailing_cooldown_reentry(1, participation=True)

    def test_trailing_cooldown_blocks_short_participation_until_expiry(self):
        self.check_trailing_cooldown_reentry(-1, participation=True)

    def test_trailing_cooldown_never_shortens_existing_deadline(self):
        now = time.time()
        self.qty = "1"
        self.price = 103.0
        self.signal = m.Signal(1, 2, 0.02, 0.011)
        self.store.data["pos_meta"][BTC] = {"dir": 1, "entry": 100.0, "best": 106.0}
        self.store.data["stop_cooldown"][BTC] = now + 43200
        with patch.object(m.time, "time", return_value=now):
            self.assertEqual(self.bot.run_step()["status"], "trail")
        self.reopen_store()
        self.assertEqual(self.store.data["stop_cooldown"][BTC], now + 43200)

    def test_trailing_requires_activation_and_distance(self):
        self.qty = "1"
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.store.data["last_order"] = {BTC: time.time()}
        for best, price in [(104.9, 101.5), (106.0, 104.5)]:
            self.store.data["pos_meta"][BTC] = {"dir": 1, "entry": 100.0, "best": best}
            self.price = price
            self.assertEqual(self.bot.run_step()["status"], "hold")
            self.assertFalse(self.posts)

    def test_trailing_thresholds_are_2_5x_activation_and_1x_distance_both_sides(self):
        now = time.time()
        for direction in [1, -1]:
            for peak_gain, pullback, expected in [(0.0499, 0.0201, "hold"),
                                                   (0.0501, 0.0199, "hold"),
                                                   (0.0501, 0.0201, "trail")]:
                with self.subTest(direction=direction, peak_gain=peak_gain, pullback=pullback):
                    self.qty = str(direction)
                    self.signal = m.Signal(direction, direction * 2, 0.02, direction * 0.01)
                    best = 100 * (1 + direction * peak_gain)
                    self.store.data["pos_meta"][BTC] = {"dir": direction, "entry": 100.0, "best": best}
                    self.store.data["last_order"] = {BTC: time.time()}
                    self.price = best * (1 - direction * pullback)
                    with patch.object(m.time, "time", return_value=now):
                        self.assertEqual(self.bot.run_step()["status"], expected)
                    if expected == "trail":
                        self.assertEqual(self.posts[-1]["side"], "sell" if direction > 0 else "buy")
                        self.assertEqual(self.store.data["stop_cooldown"][BTC], now + 21600)
                        self.store.data.pop("pending")
                        self.store.data["stop_cooldown"].pop(BTC)
                        self.posts.clear()
                    else:
                        self.assertFalse(self.posts)

    def test_position_metadata_initializes_and_resets_on_direction_change(self):
        self.qty = "1"
        self.signal = None
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.reopen_store()
        self.assertEqual(self.store.data["pos_meta"][BTC], {"dir": 1, "entry": 100.0, "best": 100.0})
        self.qty = "-1"
        self.price = 99.0
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.reopen_store()
        self.assertEqual(self.store.data["pos_meta"][BTC], {"dir": -1, "entry": 99.0, "best": 99.0})

    def test_missing_volatility_does_not_trigger_position_stops(self):
        self.qty = "1"
        self.price = 90.0
        self.store.data["pos_meta"][BTC] = {"dir": 1, "entry": 100.0, "best": 100.0}
        self.store.data["last_order"] = {BTC: time.time()}
        for signal in [None, m.Signal(1, 2, 0.0, 0.01)]:
            self.signal = signal
            self.assertEqual(self.bot.run_step()["status"], "hold")
            self.assertFalse(self.posts)
            self.assertNotIn(BTC, self.store.data["stop_cooldown"])

    def test_refused_order_does_not_stay_pending(self):
        self.bot.api = lambda *a, **k: (_ for _ in ()).throw(m.ApiError(422))
        self.submit(100)
        self.assertNotIn("pending", self.store.data)
        self.assertIn('"http_status":422', self.sink.getvalue())

    def test_timeout_keeps_journal(self):
        self.bot.api = lambda *a, **k: (_ for _ in ()).throw(TimeoutError("sensitive response omitted"))
        self.submit(100)
        self.assertIn("pending", self.store.data)
        self.assertNotIn("sensitive response", self.sink.getvalue())
        self.assertNotIn("api_key", self.store.path.read_text())

    def test_unknown_order_is_idempotently_replayed(self):
        self.submit(100)
        first = self.posts[-1]
        self.bot.reconcile()
        self.assertEqual(self.posts[-1], first)

    def test_old_unknown_order_pauses_without_resending(self):
        self.submit(100)
        self.store.data["pending"]["created"] -= 1000
        self.assertTrue(self.bot.reconcile())
        self.assertEqual(len(self.posts), 1)
        self.assertIn("pending", self.store.data)

    def test_partial_fill_waits_then_cancel_reconciles(self):
        self.submit(100)
        body = self.posts[-1]
        order = {**body, "status": "partially_filled", "filled_qty": "0.5"}
        self.bot.api = lambda *a, **k: {"items": [order], "has_more": False}
        self.assertTrue(self.bot.reconcile())
        self.assertIn("pending", self.store.data)
        order["status"] = "cancelled"
        self.assertTrue(self.bot.reconcile())
        self.assertNotIn("pending", self.store.data)
        self.assertEqual(len(self.posts), 1)

    def test_stale_partial_requests_cancel_then_waits_for_readback(self):
        self.submit(100)
        self.store.data["pending"]["created"] -= 400
        order = {**self.posts[-1], "id": "offline-order", "status": "partially_filled"}
        calls = []

        def api(path, payload=None, **kwargs):
            calls.append((path, kwargs.get("method")))
            return order if kwargs.get("method") == "DELETE" else {"items": [order], "has_more": False}

        self.bot.api = api
        self.assertTrue(self.bot.reconcile())
        self.assertIn(("/v1/orders/offline-order", "DELETE"), calls)
        self.assertIn("pending", self.store.data)
        order["status"] = "cancelled"
        self.assertTrue(self.bot.reconcile())
        self.assertNotIn("pending", self.store.data)

    def test_persisted_spot_retry_is_blocked(self):
        self.submit(100)
        body = self.store.data["pending"]["body"]
        body["symbol"] = "BTC-USD"
        with self.assertRaises(ValueError):
            self.bot.reconcile()
        self.assertEqual(len(self.posts), 1)

    def test_fill_outage_still_allows_risk_reduction(self):
        self.qty = "5"
        self.store.data["peak"] = 11000
        api = self.bot.api

        def unavailable(path, payload=None, **kwargs):
            if path.startswith("/v1/fills"):
                raise m.ApiError(503)
            return api(path, payload, **kwargs)

        self.bot.api = unavailable
        result = self.bot.run_step()
        self.assertEqual(result["status"], "risk")
        self.assertIsNone(result["fills"])
        self.assertEqual(result["fill_error"], "ApiError")
        self.assertEqual(self.posts[-1]["side"], "sell")

    def test_fill_outage_blocks_entries_and_participation(self):
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        api = self.bot.api

        def unavailable(path, payload=None, **kwargs):
            if path.startswith("/v1/fills"):
                raise TimeoutError
            return api(path, payload, **kwargs)

        self.bot.api = unavailable
        result = self.bot.run_step()
        self.assertEqual(result["status"], "hold")
        self.assertIsNone(result["fills"])
        self.assertFalse(self.posts)

    def test_second_unresolved_order_is_blocked(self):
        self.submit(100)
        with self.assertRaises(ValueError):
            self.submit(100)
        self.assertEqual(len(self.posts), 1)

    def test_actual_market_method_uses_mid_and_fallback(self):
        # Remove the instance's ledger-test stub to exercise production method.
        del self.bot.market
        rows, now = bar_fixture()
        bars = m.clean_candles(rows, now, "BTC")
        close = bars[-1]["c"]
        with patch.object(m, "fetch_candles", return_value=bars), patch.object(self.bot, "mid", return_value=close * 1.001):
            price, signal = self.bot.market(BTC, 0)
            self.assertEqual(price, close * 1.001)
            self.assertIsNotNone(signal)
        with patch.object(self.bot, "mid", return_value=close * 1.04):
            self.assertIsNone(self.bot.market(BTC, 0)[1])
        self.bot.candle_cache.clear()
        with patch.object(m, "fetch_candles", side_effect=TimeoutError), patch.object(self.bot, "mid", return_value=101):
            self.assertEqual(self.bot.market(BTC, 0), (101, None))

    def test_soft_drawdown_halves_target_and_disables_participation(self):
        self.store.data["peak"] = self.equity / 0.96
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        result = self.bot.run_step()
        self.assertEqual(result["risk_scale"], 0.5)
        self.assertLessEqual(Decimal(self.posts[-1]["qty"]) * 100, Decimal("600"))
        self.assertNotIn("participation_attempts", self.store.data)

    def test_closed_signal_cannot_reverse_in_one_cycle(self):
        self.qty = "5"
        self.signal = m.Signal(-1, -2, 0.02, -0.01)
        self.bot.run_step()
        self.assertEqual(self.posts[-1]["side"], "sell")
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("5"))

    def test_mock_week_reaches_floor_without_unbounded_churn(self):
        start = time.time()
        self.store.data.update(race_start=start, race_end=start + 7 * 86400)
        base_api = self.api
        accepted = {}
        max_gross = 0.0

        def api(path, payload=None, **kwargs):
            if payload is not None:
                result = base_api(path, payload)
                change = Decimal(payload["qty"]) * (1 if payload["side"] == "buy" else -1)
                self.qty = str(Decimal(self.qty) + change)
                accepted[payload["client_order_id"]] = {**payload, "status": "filled"}
                self.fills.append({"id": str(len(self.fills)), "symbol": BTC, "asset_class": "crypto",
                                   "filled_at": datetime.fromtimestamp(m.time.time(), timezone.utc).isoformat()})
                return result
            if path.startswith("/v1/orders?client_order_id="):
                body = self.store.data["pending"]["body"]
                return {"items": [accepted[body["client_order_id"]]], "has_more": False}
            return base_api(path, payload, **kwargs)

        self.bot.api = api
        for half_hour in range(337):
            with patch.object(m.time, "time", return_value=start + half_hour * 1800):
                self.bot.run_step()
            max_gross = max(max_gross, abs(float(self.qty)) * 100 / self.equity)
        self.assertEqual(len(self.fills), 12)
        self.assertEqual(self.store.data["participation_attempts"], 6)
        self.assertLessEqual(max_gross, 0.01)
        self.assertEqual(Decimal(self.qty), 0)
        self.assertTrue(all(m.is_perp(body["symbol"]) for body in self.posts))
        self.assertTrue(all(re.fullmatch(r"mf1\.abcdef12\.[0-9]+", body["client_order_id"]) for body in self.posts))

    def test_neutral_warmup_and_participation(self):
        self.store.data["race_start"] = time.time() - 600
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)
        self.store.data["race_start"] = time.time() - 10800
        self.assertEqual(self.bot.run_step()["status"], "participation")
        self.assertEqual(Decimal(self.posts[-1]["qty"]) * 100, Decimal("100"))

    def test_participation_cooldown_and_budget(self):
        self.store.data["last_participation"] = time.time() - 60
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.store.data["last_participation"] -= 10000
        self.store.data["participation_attempts"] = m.PARTICIPATION_MAX
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)

    def test_actual_fills_disable_participation(self):
        when = datetime.now(timezone.utc).isoformat()
        self.fills = [{"id": str(i), "symbol": BTC, "asset_class": "crypto", "filled_at": when}
                      for i in range(12)]
        result = self.bot.run_step()
        self.assertEqual(result["fills"], 12)
        self.assertEqual(result["status"], "hold")
        self.assertFalse(self.posts)

    def test_hard_drawdown_flattens_and_latches(self):
        self.store.data["peak"] = 11000
        self.qty = "5"
        self.store.data["last_order"] = {BTC: time.time()}
        result = self.bot.run_step()
        self.assertTrue(self.store.data["halted"])
        self.assertEqual(result["status"], "risk")
        self.assertEqual(self.posts[-1]["side"], "sell")
        self.assertEqual(Decimal(self.posts[-1]["qty"]), Decimal("5"))

    def test_missing_candles_never_adds(self):
        self.signal = None
        self.assertEqual(self.bot.run_step()["status"], "hold")
        self.assertFalse(self.posts)

    def test_no_orders_outside_window(self):
        self.store.data["race_end"] = time.time() - 1
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.assertEqual(self.bot.run_step()["status"], "outside_window")
        self.assertFalse(self.posts)

    def test_unknown_order_must_not_replay_outside_window(self):
        self.submit(100)
        self.store.data["race_end"] = time.time() - 1
        self.bot.run_step()
        self.assertEqual(len(self.posts), 1)

    def test_open_perp_order_blocks_additions(self):
        self.open_orders = [{"id": "old", "symbol": BTC}]
        self.signal = m.Signal(1, 2, 0.02, 0.01)
        self.assertEqual(self.bot.run_step()["status"], "open_order_wait")
        self.assertFalse(self.posts)

    def test_pagination_deduplicates_fills(self):
        pages = iter([{"items": [{"id": "b"}, {"id": "a"}], "has_more": True, "next_cursor": 10},
                      {"items": [{"id": "a"}, {"id": "c"}], "has_more": False}])
        self.bot.api = lambda *a, **k: next(pages)
        self.assertEqual(len(self.bot.pages("/v1/fills")), 3)

    def test_main_once_contains_cycle_error(self):
        self.bot.run_step = lambda: (_ for _ in ()).throw(TimeoutError("not logged"))
        with patch.object(m, "build_bot", return_value=self.bot), patch.dict(os.environ, {"ONCE": "1"}):
            self.assertEqual(m.main(), 0)
        output = self.sink.getvalue()
        self.assertIn('"event":"cycle"', output)
        self.assertIn('"error":"TimeoutError"', output)
        self.assertNotIn("not logged", output)


if __name__ == "__main__":
    unittest.main()
