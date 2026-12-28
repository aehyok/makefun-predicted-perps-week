"""Conservative predicted.gg PAPER perpetuals bot; standard library only.

The root entrypoints are separate, offline receipt copiers. This module never
reads a key except from CT_API_KEY and never logs HTTP bodies or credentials.
Importing it has no side effects. See README.md and STRATEGY.md before running.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
import fcntl
import json
import math
import os
from pathlib import Path
import re
import statistics
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_SYMBOLS = "BTC-PERP.HYPERLIQUID,ETH-PERP.HYPERLIQUID,SOL-PERP.HYPERLIQUID"
SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,16}-PERP\.HYPERLIQUID$")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{8}$")
PUBLIC_URL = "https://api.hyperliquid.xyz/info"
BAR_MS = 900_000
MIN_BARS = 97
PER_SYMBOL_CAP = 0.12
GROSS_CAP = 0.28
DAILY_VOL_TARGET = 0.0028
REBALANCE_BAND = 0.030
TRIM_BUFFER = 0.015
MIN_ORDER_FRACTION = 0.005
ORDER_CAP = 0.12
SOFT_DRAWDOWN = 0.025
HARD_DRAWDOWN = 0.05
PARTICIPATION_GOAL = 12
PARTICIPATION_MAX = 24
PARTICIPATION_INTERVAL = 7200
HOLD_SECONDS = 5400
Z_ENTER = 1.25
Z_CONFIRM = 0.50
Z_HOLD = 0.25
SPREAD_ENTER = 0.0030
ER_MIN = 0.20
EMA_FAST = 24
EMA_SLOW = 96
STOP_VOL_MULT = 1.10
TRAIL_ACTIVATE_VOL = 1.20
TRAIL_DIST_VOL = 0.55
STOP_COOLDOWN_SECONDS = 7200
TERMINAL = {"filled", "cancelled", "canceled", "rejected", "expired"}


def log(event: str, **fields: Any) -> None:
    """Only callers' explicit, non-secret fields enter the log."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(json.dumps({"utc": stamp, "event": event, **fields}, separators=(",", ":")), flush=True)


class ApiError(Exception):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"HTTP {status}")


class NoRedirect(HTTPRedirectHandler):
    # In particular, never forward Authorization to a redirect destination.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_json(url: str, payload: Any = None, api_key: str | None = None, method: str | None = None) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "makefun-perps-candle-v1"}
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, allow_nan=False).encode()
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with build_opener(NoRedirect).open(req, timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        # Server error text can echo credentials or request headers. Discard it.
        raise ApiError(exc.code) from None


def number(value: Any, *, positive: bool = False) -> float:
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError("invalid numeric data")
    return result


def utc_seconds(text: str) -> float:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("a UTC offset is required")
    return parsed.timestamp()


def is_perp(symbol: str) -> bool:
    return bool(SYMBOL_RE.fullmatch(symbol))


@dataclass(frozen=True)
class Signal:
    direction: int
    momentum_z: float
    daily_vol: float
    ema_spread: float
    efficiency_ratio: float = 0.0
    confirm_z: float = 0.0


def ema(values: list[float], span: int) -> float:
    level = values[0]
    alpha = 2.0 / (span + 1)
    for value in values[1:]:
        level += alpha * (value - level)
    return level


def efficiency_ratio(values: list[float], lookback: int) -> float:
    segment = values[-(lookback + 1):]
    path = sum(abs(b - a) for a, b in zip(segment, segment[1:]))
    return abs(segment[-1] - segment[0]) / path if path > 1e-12 else 0.0


def compute_signal(closes: list[float], previous: int = 0) -> Signal | None:
    if len(closes) < MIN_BARS:
        return None
    prices = [number(x, positive=True) for x in closes[-200:]]
    returns = [math.log(b / a) for a, b in zip(prices, prices[1:])]
    sigma = statistics.stdev(returns[-96:])
    daily_vol = sigma * math.sqrt(96)
    spread = ema(prices, EMA_FAST) / ema(prices, EMA_SLOW) - 1
    er = efficiency_ratio(prices, 64)
    if sigma < 1e-8:
        return Signal(0, 0.0, 0.0, spread, er)
    z_main = math.log(prices[-1] / prices[-65]) / (sigma * math.sqrt(64))
    z_confirm = math.log(prices[-1] / prices[-33]) / (sigma * math.sqrt(32))
    direction = 0
    if er >= ER_MIN:
        if z_main > Z_ENTER and z_confirm > Z_CONFIRM and spread > SPREAD_ENTER:
            direction = 1
        elif z_main < -Z_ENTER and z_confirm < -Z_CONFIRM and spread < -SPREAD_ENTER:
            direction = -1
    # Hysteresis: hold through a modest weakening, but never through disagreement.
    if direction == 0 and previous != 0 and previous * z_main > Z_HOLD and previous * spread > 0:
        direction = previous
    return Signal(direction, z_main, daily_vol, spread, er, z_confirm)


def target_notional(equity: float, signal: Signal | None, risk_scale: float = 1.0) -> float:
    number(equity, positive=True)
    if signal is None or signal.daily_vol <= 1e-8 or not signal.direction:
        return 0.0
    fraction = min(PER_SYMBOL_CAP, DAILY_VOL_TARGET / max(signal.daily_vol, 0.005))
    return signal.direction * equity * fraction * max(0.0, min(1.0, risk_scale))


def cap_targets(targets: dict[str, float], equity: float, scale: float = 1.0) -> dict[str, float]:
    gross = sum(abs(x) for x in targets.values())
    factor = min(1.0, equity * GROSS_CAP * scale / gross) if gross else 1.0
    return {symbol: value * factor for symbol, value in targets.items()}


def clean_candles(rows: Any, now_ms: int, coin: str) -> list[dict[str, Any]]:
    """Discard the forming bar; reject malformed/gapped/stale closed history."""
    if not isinstance(rows, list):
        raise ValueError("candles must be a list")
    closed: dict[int, dict[str, Any]] = {}
    for row in rows:
        start, end = int(row["t"]), int(row["T"])
        if end >= now_ms:
            continue
        if start % BAR_MS or end != start + BAR_MS - 1 or row.get("s") != coin or row.get("i") != "15m":
            raise ValueError("invalid bar identity")
        close = number(row["c"], positive=True)
        closed[start] = {"t": start, "c": close}
    bars = [closed[t] for t in sorted(closed)][-200:]
    if len(bars) < MIN_BARS or now_ms - (bars[-1]["t"] + BAR_MS) > BAR_MS:
        raise ValueError("insufficient or stale candles")
    if any(b["t"] - a["t"] != BAR_MS for a, b in zip(bars, bars[1:])):
        raise ValueError("gapped candles")
    return bars


def fetch_candles(symbol: str, now_ms: int | None = None) -> list[dict[str, Any]]:
    if not is_perp(symbol):
        raise ValueError("only crypto perpetual symbols are allowed")
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    coin = symbol.split("-PERP.")[0]
    rows = fetch_json(PUBLIC_URL, {"type": "candleSnapshot", "req": {
        "coin": coin, "interval": "15m", "startTime": now_ms - 202 * BAR_MS, "endTime": now_ms,
    }})
    return clean_candles(rows, now_ms, coin)


class StateStore:
    """Exclusive process lock plus fsynced, atomic, credential-free journal."""
    def __init__(self, path: Path):
        self.path = path.expanduser().resolve()
        repo = Path(__file__).resolve().parents[1]
        if self.path.is_relative_to(repo):
            raise ValueError("BOT_STATE_PATH must be outside the repository")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = open(str(self.path) + ".lock", "a", encoding="utf-8")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
            if not isinstance(self.data, dict):
                raise ValueError("invalid state; do not discard an order journal")
            self.data.setdefault("pos_meta", {})
            self.data.setdefault("stop_cooldown", {})
        except Exception:
            self.lock.close()
            raise

    def save(self) -> None:
        temporary = self.path.with_name(self.path.name + ".new")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(self.data, output, allow_nan=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, self.path)
        parent = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)

    def next_id(self, commit8: str) -> str:
        # Persist BEFORE sending; clock rollback and restart cannot reuse n.
        self.data["seq"] = max(int(self.data.get("seq", 0)) + 1, time.time_ns())
        self.save()
        return f"mf1.{commit8}.{self.data['seq']}"


@dataclass
class Bot:
    base_url: str
    api_key: str = field(repr=False)
    commit8: str
    symbols: list[str]
    store: StateStore
    poll_sec: int = 60
    candle_cache: dict[str, tuple[int, list[dict[str, Any]]]] = field(default_factory=dict)
    mid_cache: tuple[float, dict[str, Any]] | None = None

    @property
    def data(self) -> dict[str, Any]:
        return self.store.data

    def api(self, path: str, payload: dict[str, Any] | None = None, *, method: str | None = None) -> Any:
        return fetch_json(self.base_url + path, payload, self.api_key, method)

    def pages(self, path: str) -> list[dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        before = None
        for _ in range(100):
            query = {"limit": 500}
            if before is not None:
                query["before"] = before
            page = self.api(path + ("&" if "?" in path else "?") + urlencode(query))
            for item in page["items"]:
                items[item["id"]] = item
            if not page["has_more"]:
                return list(items.values())
            cursor = int(page["next_cursor"])
            if before is not None and cursor >= before:
                raise ValueError("pagination did not advance")
            before = cursor
        raise ValueError("pagination safety bound exceeded")

    def reconcile(self) -> bool:
        """No new orders until a journaled order reaches a terminal state."""
        pending = self.data.get("pending")
        if not pending:
            return False
        body = pending["body"]
        self.validate_order(body)
        page = self.api("/v1/orders?" + urlencode({"client_order_id": body["client_order_id"]}))
        found = page["items"]
        if len(found) > 1 or page["has_more"]:
            raise ValueError("ambiguous order lookup")
        if not found:
            # Replaying exactly the persisted payload uses API idempotency.
            # Never introduce an old, unseen trade after a long outage.
            now = time.time()
            in_window = self.data["race_start"] <= now < self.data["race_end"]
            if now - pending["created"] > 120 or not in_window or self.data.get("halted"):
                log("order", client_order_id=body["client_order_id"], status="unknown_paused")
                return True
            self.transmit(body)
            return True
        order = found[0]
        if order["client_order_id"] != body["client_order_id"]:
            raise ValueError("order lookup identity mismatch")
        status = order["status"]
        if status in TERMINAL:
            del self.data["pending"]
            self.store.save()
        elif (time.time() - pending["created"] > 300 or self.data.get("halted")) and not order.get("cancel_requested"):
            # Cancel only our journaled order's remainder, never the bind order.
            # A cancel request is not a terminal result: read it back next cycle.
            try:
                self.api("/v1/orders/" + quote(order["id"], safe=""), method="DELETE")
            except ApiError as exc:
                if exc.status != 409:
                    raise
        log("order", client_order_id=body["client_order_id"], status=status)
        # Even a terminal partial/cancelled result waits for next cycle's ledger.
        return True

    def validate_order(self, body: dict[str, Any]) -> None:
        allowed = {"client_order_id", "symbol", "asset_class", "side", "type", "qty", "time_in_force"}
        if (set(body) != allowed or not is_perp(body["symbol"]) or body["asset_class"] != "crypto"
                or body["type"] != "market" or body["time_in_force"] != "gtc"
                or body["side"] not in {"buy", "sell"}
                or not re.fullmatch(r"mf1\." + re.escape(self.commit8) + r"\.[0-9]+", body["client_order_id"])):
            raise ValueError("invalid journaled perpetual order")
        qty = Decimal(body["qty"])
        if not qty.is_finite() or qty <= 0:
            raise ValueError("invalid journaled quantity")

    def transmit(self, body: dict[str, Any]) -> None:
        # Revalidate persisted retries too, not just newly built requests.
        self.validate_order(body)
        try:
            result = self.api("/v1/orders", body)
            order = result.get("order", {})
            log("order", symbol=body["symbol"], client_order_id=body["client_order_id"],
                side=body["side"], qty=body["qty"], status=order.get("status", "accepted"))
        except ApiError as exc:
            # Timeouts/conflicts/rate limits can have uncertain outcomes. Keep WAL.
            if exc.status in {400, 401, 403, 404, 405, 422}:
                self.data.pop("pending", None)
                self.store.save()
            log("order", client_order_id=body["client_order_id"], status="http_error", http_status=exc.status)
        except Exception as exc:
            log("order", client_order_id=body["client_order_id"], status="unknown", error=type(exc).__name__)

    def mid(self, symbol: str) -> float:
        if self.mid_cache is None or time.monotonic() - self.mid_cache[0] > 5:
            mids = fetch_json(PUBLIC_URL, {"type": "allMids"})
            if not isinstance(mids, dict):
                raise ValueError("invalid mids")
            self.mid_cache = (time.monotonic(), mids)
        return number(self.mid_cache[1][symbol.split("-PERP.")[0]], positive=True)

    def market(self, symbol: str, previous: int) -> tuple[float, Signal | None]:
        bucket = int(time.time() * 1000) // BAR_MS
        try:
            cached = self.candle_cache.get(symbol)
            if cached is None or cached[0] != bucket:
                bars = fetch_candles(symbol)
                self.candle_cache[symbol] = (bucket, bars)
            else:
                bars = cached[1]
            signal = compute_signal([row["c"] for row in bars], previous)
        except Exception:
            # A mid is NOT a substitute for a 15m bar. It can price a reduction,
            # but missing historical data may never authorize new exposure.
            return self.mid(symbol), None
        # Size against a fresh mid, not a potentially 15-minute-old close.
        price = self.mid(symbol)
        if abs(price / bars[-1]["c"] - 1) > 0.03:
            signal = None  # A gap permits de-risking, never a stale entry.
        return price, signal

    def submit(self, symbol: str, delta: float, current_qty: float,
               price: float, instrument: dict[str, Any], equity: float, purpose: str,
               qty_text: str | None = None) -> bool:
        if not is_perp(symbol) or instrument.get("asset_class") != "crypto" or instrument.get("instrument_type") != "perp":
            raise ValueError("non-perpetual order blocked")
        now = time.time()
        if not self.data["race_start"] <= now < self.data["race_end"]:
            return False
        if self.data.get("pending"):
            raise ValueError("an unresolved order already exists")
        number(delta)
        number(price, positive=True)
        number(equity, positive=True)
        amount = min(abs(delta), equity * ORDER_CAP)
        closing = current_qty * delta < 0
        # Never cross through flat in one order, even on a signal reversal.
        amount = min(amount, abs(current_qty) * price) if closing else amount
        full_close = closing and amount >= abs(current_qty) * price
        if not full_close and amount < equity * MIN_ORDER_FRACTION:
            return False
        increment = Decimal(str(instrument["qty_increment"]))
        minimum = Decimal(str(instrument["min_qty"]))
        if not increment.is_finite() or increment <= 0 or not minimum.is_finite() or minimum <= 0:
            raise ValueError("invalid quantity constraints")
        raw = Decimal(str(amount)) / Decimal(str(price))
        qty = (raw / increment).to_integral_value(rounding=ROUND_DOWN) * increment
        if full_close:
            # Full close preserves tiny quantities rather than rounding to zero.
            qty = abs(Decimal(qty_text)) if qty_text is not None else Decimal(str(abs(current_qty)))
        if not full_close and qty * Decimal(str(price)) < Decimal(str(equity)) * Decimal(str(MIN_ORDER_FRACTION)):
            return False
        if qty <= 0 or (qty < minimum and not closing):
            return False
        body = {"client_order_id": self.store.next_id(self.commit8), "symbol": symbol,
                "asset_class": "crypto", "side": "buy" if delta > 0 else "sell",
                "type": "market", "qty": format(qty, "f"), "time_in_force": "gtc"}
        now = time.time()
        self.data["pending"] = {"body": body, "created": now}
        self.data.setdefault("last_order", {})[symbol] = now
        if purpose == "participation":
            self.data["participation_attempts"] = self.data.get("participation_attempts", 0) + 1
            self.data["last_participation"] = now
        self.store.save()
        self.transmit(body)
        return True

    def run_step(self) -> dict[str, Any]:
        account = self.api("/v1/account")
        equity = number(account["equity"], positive=True)
        agent_id = str(account["agent_id"])
        if self.data.get("agent_id", agent_id) != agent_id:
            raise ValueError("state belongs to another agent")
        self.data["agent_id"] = agent_id
        peak = max(number(self.data.get("peak", equity), positive=True), equity)
        self.data["peak"] = peak
        drawdown = max(0.0, 1 - equity / peak)
        if drawdown >= HARD_DRAWDOWN:
            self.data["halted"] = True
        risk_scale = 0.0 if self.data.get("halted") else 0.5 if drawdown >= SOFT_DRAWDOWN else 1.0
        self.store.save()
        now = time.time()
        summary: dict[str, Any] = {"equity": round(equity, 2), "drawdown": round(drawdown, 6), "risk_scale": risk_scale}
        if self.reconcile():
            return {**summary, "status": "reconciling"}
        if not self.data["race_start"] <= now < self.data["race_end"]:
            return {**summary, "status": "outside_window"}

        positions = {}
        position_text = {}
        for position in self.api("/v1/positions")["items"]:
            qty = number(position["qty"])
            if not qty:
                continue
            symbol = position["symbol"]
            if symbol not in self.symbols or not is_perp(symbol) or position.get("asset_class") != "crypto" or position.get("instrument_type") != "perp":
                raise ValueError("unmanaged or out-of-class holding; additions blocked")
            if symbol in positions:
                raise ValueError("duplicate position")
            positions[symbol] = qty
            position_text[symbol] = str(position["qty"])

        # Detect every open order, including a former process's unresolved order.
        open_orders = self.pages("/v1/orders?status=open")
        if any(is_perp(order["symbol"]) for order in open_orders):
            return {**summary, "status": "open_order_wait"}

        # A fill-history outage must not prevent an equity-driven risk exit.
        # It does disable entries and participation: unknown is not zero fills.
        fill_count = None
        try:
            fills = self.pages("/v1/fills")
            window_fills = [f for f in fills if self.data["race_start"] <= utc_seconds(f["filled_at"]) < self.data["race_end"]]
        except Exception as exc:
            summary["fill_error"] = type(exc).__name__
        else:
            if any(f.get("asset_class") != "crypto" or not is_perp(f["symbol"]) for f in window_fills):
                raise ValueError("out-of-class fill detected")
            if any(f.get("liquidation") for f in window_fills):
                self.data["halted"] = True
                risk_scale = 0.0
                self.store.save()
            fill_count = len(window_fills)
        summary["risk_scale"] = risk_scale
        instruments, prices, signals, current = {}, {}, {}, {}
        errors = []
        for symbol in self.symbols:
            try:
                instrument = self.api("/v1/instruments/" + quote(symbol, safe=""))
                if instrument.get("symbol") != symbol or instrument.get("asset_class") != "crypto" or instrument.get("instrument_type") != "perp" or number(instrument["multiplier"], positive=True) != 1:
                    raise ValueError("instrument is not a unit crypto perpetual")
                instruments[symbol] = instrument
                qty = positions.get(symbol, 0.0)
                price, signal = self.market(symbol, (1 if qty > 0 else -1 if qty < 0 else 0))
                prices[symbol], signals[symbol], current[symbol] = price, signal, qty * price
            except Exception as exc:
                errors.append({"symbol": symbol, "error": type(exc).__name__})
        # Missing a held symbol's valuation makes gross unknowable: fail closed.
        if any(symbol not in prices for symbol in positions):
            return {**summary, "status": "held_price_unavailable", "errors": errors}

        pos_meta = self.data.setdefault("pos_meta", {})
        stop_cooldown = self.data.setdefault("stop_cooldown", {})
        old_meta = {symbol: dict(meta) for symbol, meta in pos_meta.items()}
        old_cooldown = dict(stop_cooldown)
        forced_close = {}
        for symbol, price in prices.items():
            qty = positions.get(symbol, 0.0)
            if qty == 0:
                pos_meta.pop(symbol, None)
                continue
            pos_dir = 1 if qty > 0 else -1
            if symbol not in pos_meta or pos_meta[symbol].get("dir") != pos_dir:
                pos_meta[symbol] = {"dir": pos_dir, "entry": price, "best": price}
            meta = pos_meta[symbol]
            meta["best"] = max(meta["best"], price) if pos_dir > 0 else min(meta["best"], price)
            signal = signals[symbol]
            if signal is not None and signal.daily_vol > 1e-8:
                unreal = pos_dir * (price / meta["entry"] - 1)
                peak_gain = pos_dir * (meta["best"] / meta["entry"] - 1)
                pullback = pos_dir * (meta["best"] - price) / meta["best"]
                if unreal <= -STOP_VOL_MULT * signal.daily_vol:
                    forced_close[symbol] = "stop"
                    stop_cooldown[symbol] = now + STOP_COOLDOWN_SECONDS
                elif peak_gain >= TRAIL_ACTIVATE_VOL * signal.daily_vol and pullback >= TRAIL_DIST_VOL * signal.daily_vol:
                    forced_close[symbol] = "trail"
        if pos_meta != old_meta or stop_cooldown != old_cooldown:
            self.store.save()

        targets = {}
        for symbol in prices:
            signal = signals[symbol]
            value = current[symbol]
            target = target_notional(equity, signal, risk_scale)
            if signal is None:
                # Keep an outage from becoming a direction signal; still trim caps.
                target = math.copysign(min(abs(value), equity * PER_SYMBOL_CAP * risk_scale), value)
            instrument = instruments[symbol]
            if instrument.get("close_only") or not instrument.get("tradable"):
                target = 0.0
            if target < 0 and not instrument.get("shortable", False):
                target = 0.0
            if symbol in forced_close:
                target = 0.0
            if current[symbol] == 0.0 and target != 0.0:
                btc_sig = signals.get("BTC-PERP.HYPERLIQUID")
                if symbol != "BTC-PERP.HYPERLIQUID" and btc_sig is not None and target * btc_sig.ema_spread <= 0:
                    target = 0.0
                if now < stop_cooldown.get(symbol, 0.0):
                    target = 0.0
            targets[symbol] = target
        targets = cap_targets(targets, equity, risk_scale)
        gross = sum(abs(x) for x in current.values())
        summary.update(fills=fill_count, gross_fraction=round(gross / equity, 6), errors=errors,
                       mid_only=[symbol for symbol, signal in signals.items() if signal is None])

        candidates = []
        for symbol, target in targets.items():
            value = current[symbol]
            # Signal reversals close first, then open on a fresh account snapshot.
            if value * target < 0:
                target = 0.0
            delta = target - value
            reducing = value * delta < 0
            risk_trim = reducing and (
                (risk_scale < 1 and abs(delta) >= equity * MIN_ORDER_FRACTION)
                or gross > equity * (GROSS_CAP + TRIM_BUFFER)
                or abs(value) > equity * (PER_SYMBOL_CAP + TRIM_BUFFER)
            )
            forced = symbol in forced_close
            close = reducing and target == 0
            if abs(delta) < equity * REBALANCE_BAND and not close and not risk_trim and not forced:
                continue
            if not risk_trim and not forced and now - self.data.get("last_order", {}).get(symbol, 0) < HOLD_SECONDS:
                continue
            if not instruments[symbol].get("tradable"):
                continue
            if not reducing:
                if account.get("at_cost") or fill_count is None:
                    continue
                room = min(equity * GROSS_CAP * risk_scale - gross,
                           equity * PER_SYMBOL_CAP * risk_scale - abs(value))
                delta = math.copysign(min(abs(delta), max(0.0, room)), delta)
            if not close and abs(delta) < equity * MIN_ORDER_FRACTION:
                continue
            if abs(delta) < 0.01:
                continue
            purpose = forced_close.get(symbol, "risk" if risk_trim else "trend")
            candidates.append((not reducing, -abs(delta), symbol, delta, purpose))
        # One globally journaled order at a time. Reductions always go first.
        for _, _, symbol, delta, purpose in sorted(candidates):
            if self.submit(symbol, delta, positions.get(symbol, 0.0), prices[symbol], instruments[symbol], equity, purpose,
                           qty_text=position_text.get(symbol)):
                return {**summary, "status": purpose}

        ready = (risk_scale == 1.0 and not account.get("at_cost") and fill_count is not None and fill_count < PARTICIPATION_GOAL
                 and now - self.data["race_start"] >= PARTICIPATION_INTERVAL
                 and now - self.data.get("last_participation", self.data["race_start"]) >= PARTICIPATION_INTERVAL
                 and self.data.get("participation_attempts", 0) < PARTICIPATION_MAX)
        if ready:
            for symbol in self.symbols:
                signal = signals.get(symbol)
                if signal is None or signal.daily_vol <= 1e-8 or not instruments[symbol].get("tradable") or instruments[symbol].get("close_only"):
                    continue
                if now - self.data.get("last_order", {}).get(symbol, 0) < HOLD_SECONDS:
                    continue
                value = current[symbol]
                # Prefer reducing an existing position; otherwise a tiny sleeve.
                direction = -1 if value > 0 else 1 if value < 0 else signal.direction or 1
                if not value:
                    if now < stop_cooldown.get(symbol, 0.0):
                        continue
                    btc_sig = signals.get("BTC-PERP.HYPERLIQUID")
                    if symbol != "BTC-PERP.HYPERLIQUID" and btc_sig is not None and direction * btc_sig.ema_spread <= 0:
                        continue
                if direction < 0 and not value and not instruments[symbol].get("shortable", False):
                    continue
                amount = min(equity * 0.01, abs(value)) if value else min(equity * 0.01, max(0.0, equity * GROSS_CAP - gross))
                if amount < equity * MIN_ORDER_FRACTION:
                    continue
                if self.submit(symbol, direction * amount, positions.get(symbol, 0.0), prices[symbol], instruments[symbol], equity, "participation",
                               qty_text=position_text.get(symbol)):
                    return {**summary, "status": "participation"}
        return {**summary, "status": "hold"}


def build_bot() -> Bot:
    key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if not key or not COMMIT_RE.fullmatch(commit8):
        raise ValueError("CT_API_KEY and an exact eight-hex RACE_COMMIT8 are required")
    symbols = list(dict.fromkeys(s.strip() for s in os.environ.get("TRADE_SYMBOLS", DEFAULT_SYMBOLS).split(",") if s.strip()))
    if not symbols or len(symbols) > 10 or not all(is_perp(s) for s in symbols):
        raise ValueError("TRADE_SYMBOLS requires 1-10 Hyperliquid crypto perpetual symbols")
    base = (os.environ.get("PREDICTED_API_URL") or os.environ.get("CT_API_URL") or "https://api.predicted.gg").rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("API URL must be HTTPS without credentials, query, or fragment")
    path = Path(os.environ.get("BOT_STATE_PATH", "~/.local/state/makefun-perps/bot.json"))
    store = StateStore(path)
    now = time.time()
    start = utc_seconds(os.environ["RACE_START_UTC"]) if os.environ.get("RACE_START_UTC") else store.data.get("race_start", now)
    end = utc_seconds(os.environ["RACE_END_UTC"]) if os.environ.get("RACE_END_UTC") else store.data.get("race_end", start + 7 * 86400)
    if end <= start or end - start > 7 * 86400:
        raise ValueError("race window must be positive and at most seven days")
    if "race_start" in store.data and (start != store.data["race_start"] or end != store.data["race_end"]):
        raise ValueError("race window cannot change within an existing state journal")
    store.data.update(race_start=start, race_end=end)
    store.save()
    return Bot(base, key, commit8, symbols, store, max(10, int(os.environ.get("POLL_INTERVAL_SEC", "60"))))


def main() -> int:
    try:
        bot = build_bot()
    except Exception as exc:
        log("startup_error", error=type(exc).__name__)
        return 1
    once = os.environ.get("ONCE") == "1"
    while True:
        started = time.monotonic()
        try:
            log("cycle", **bot.run_step())
        except Exception as exc:
            # Never interpolate exception messages, URLs, response bodies or keys.
            log("cycle", status="error", error=type(exc).__name__)
        if once:
            return 0
        try:
            time.sleep(max(1.0, bot.poll_sec - (time.monotonic() - started)))
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())