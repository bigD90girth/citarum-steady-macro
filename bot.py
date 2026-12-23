#!/usr/bin/env python3
"""Citarum Steady Macro: a small, patient, long-only paper-trading bot.

The idea is boring on purpose. In a 24-hour race scored on risk-adjusted
return across two 12-hour splits, one heroic trade is worth less than two
small green splits that stay green. So this bot only buys BTC/ETH/SOL when
the short trend, the medium trend and 4-hour momentum all agree, keeps
gross exposure near 12% of equity, and — most importantly — knows when to
stop: lock a split once it is up enough, trail a peak, cut a split that is
going wrong, and be flat before the split ends.

Paper only: it talks to predicted.gg's simulated venue. The API key is read
from ~/.predicted-race/agent.json at runtime and is never printed or logged.
Set DRY_RUN=1 to fetch live prices and print decisions without ordering.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

API_BASE = "https://api.predicted.gg"
COINBASE_BASE = "https://api.exchange.coinbase.com"
USER_AGENT = "citarum-steady-macro/1.0"
SYMBOLS = ("BTC-USD", "ETH-USD", "SOL-USD")

HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / "bot-state.json"
CONFIG_PATH = HERE / "bot-config.json"
KEY_PATH = Path.home() / ".predicted-race" / "agent.json"

DEFAULT_CAP = 0.12          # target gross exposure, fraction of equity
HARD_CAP = 0.25             # never exceed this, whatever the config says
CHUNK_USD = 3000.0          # max notional per order
MIN_REBALANCE_USD = 800.0   # ignore smaller drift (fees/noise)
POLL_SECONDS = 300

LOCK_PNL = 0.0008           # +0.08% split P&L: lock it in, go flat
TRAIL_ARM = 0.0005          # trailing lock arms once peak reaches +0.05%
TRAIL_GIVEBACK = 0.55       # ...and fires after giving back 55% of peak
STOP_PNL = -0.0006          # -0.06% split P&L: flatten, cool down, retry
ASSET_STOP = -0.008         # per-asset -0.8% from entry: cut that asset
NO_ENTRY_MINUTES = 45       # no new entries in the last 45m of a split
FLAT_MINUTES = 25           # fully flat in the last 25m of a split
COOLDOWN = timedelta(hours=2)


# --------------------------------------------------------------------------
# Pure helpers (unit-tested in test_bot.py)
# --------------------------------------------------------------------------

def ema(values: list[float], period: int) -> float:
    """Exponential moving average of the tail of `values`."""
    if not values:
        raise ValueError("ema needs at least one value")
    if period <= 0:
        raise ValueError("period must be positive")
    k = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = value * k + result * (1.0 - k)
    return result


def momentum(closes: list[float], lookback: int = 4) -> float:
    """Fractional change over the last `lookback` bars (4 hourly = 4h)."""
    if len(closes) <= lookback or closes[-lookback - 1] <= 0:
        return 0.0
    return closes[-1] / closes[-lookback - 1] - 1.0


@dataclass
class Signal:
    symbol: str
    price: float
    score: float
    tradable: bool
    reason: str


def evaluate(symbol: str, closes: list[float]) -> Signal:
    """Score one asset. Below the 72h EMA, or with EMA8 under EMA24, the
    answer is cash no matter how exciting the last hour looked."""
    if len(closes) < 30:
        return Signal(symbol, closes[-1] if closes else 0.0, 0.0, False,
                      "not enough history")
    price = closes[-1]
    fast, slow, regime = ema(closes, 8), ema(closes, 24), ema(closes, 72)
    mom = momentum(closes, 4)
    trend = fast / slow - 1.0 if slow > 0 else 0.0
    score = trend + 0.5 * mom
    if price < regime:
        return Signal(symbol, price, score, False, "below EMA72")
    if fast <= slow:
        return Signal(symbol, price, score, False, "EMA8<=EMA24")
    if score <= 0:
        return Signal(symbol, price, score, False, "score<=0")
    return Signal(symbol, price, score, True, "uptrend")


def pick_targets(signals: list[Signal], equity: float, cap: float,
                 probe: bool = False) -> dict[str, float]:
    """Target notional per symbol: top-2 tradable names, equal weight,
    gross capped at `cap` of equity. With probe on and nothing tradable,
    put a small slice into the least-bad name instead of sitting out."""
    cap = max(0.0, min(cap, HARD_CAP))
    gross = equity * cap
    ranked = sorted((s for s in signals if s.tradable),
                    key=lambda s: s.score, reverse=True)[:2]
    if ranked:
        each = gross / len(ranked)
        return {s.symbol: each for s in ranked}
    if probe and signals and gross > 0:
        least_bad = max(signals, key=lambda s: s.score)
        return {least_bad.symbol: min(gross, equity * 0.03)}
    return {}


def chunk_notional(notional: float, chunk: float = CHUNK_USD) -> list[float]:
    """Split a signed notional into order-sized pieces of at most `chunk`,
    preserving sign and total."""
    if notional == 0:
        return []
    sign = 1.0 if notional > 0 else -1.0
    remaining = abs(notional)
    pieces: list[float] = []
    while remaining > chunk:
        pieces.append(sign * chunk)
        remaining -= chunk
    pieces.append(sign * remaining)
    return pieces


def make_client_order_id(commit8: str, seq: int) -> str:
    """Race tag: mf1.<commit8>.<n> with a monotonic sequence number."""
    if not commit8 or len(commit8) != 8:
        raise ValueError("commit8 must be exactly 8 characters")
    if seq <= 0:
        raise ValueError("seq must be positive")
    return f"mf1.{commit8}.{seq}"


def split_bounds(now: datetime) -> tuple[datetime, datetime]:
    """Splits run 00:00-12:00Z and 12:00-24:00Z."""
    start = now.replace(minute=0, second=0, microsecond=0)
    start = start.replace(hour=0 if now.hour < 12 else 12)
    return start, start + timedelta(hours=12)


def stopping_decision(pnl: float, peak: float, minutes_left: float,
                      locked: bool, in_cooldown: bool,
                      stop_threshold: float = STOP_PNL) -> str:
    """One of: flat_end, locked, lock, stop, cooldown, no_entry, trade.

    Order matters: end-of-split flatness beats everything, then the lock
    rules (protect a green split), then the stop, then the clock.
    """
    if minutes_left <= FLAT_MINUTES:
        return "flat_end"
    if locked:
        return "locked"
    if pnl >= LOCK_PNL:
        return "lock"
    if peak >= TRAIL_ARM and pnl <= peak * (1.0 - TRAIL_GIVEBACK):
        return "lock"
    if pnl <= stop_threshold:
        return "stop"
    if in_cooldown:
        return "cooldown"
    if minutes_left <= NO_ENTRY_MINUTES:
        return "no_entry"
    return "trade"


def asset_stopped(entry_price: float, price: float) -> bool:
    return entry_price > 0 and price / entry_price - 1.0 <= ASSET_STOP


def decimal_str(value: float, places: int = 8) -> str:
    """Decimal string for order quantities, no exponent, no trailing junk."""
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


# --------------------------------------------------------------------------
# HTTP (stdlib only)
# --------------------------------------------------------------------------

def http_json(url: str, method: str = "GET", body: Optional[dict] = None,
              api_key: Optional[str] = None, timeout: float = 20.0) -> Any:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def fetch_closes(symbol: str) -> list[float]:
    """Hourly closes from Coinbase's public candles, oldest first."""
    url = f"{COINBASE_BASE}/products/{symbol}/candles?granularity=3600"
    rows = http_json(url)
    # Rows are [time, low, high, open, close, volume], newest first.
    closes = [float(row[4]) for row in reversed(rows)]
    return closes


class Venue:
    """Thin predicted.gg client. Retries reuse the same client_order_id,
    which the venue treats idempotently, so a retry can never double-fill."""

    def __init__(self, api_key: str) -> None:
        self._key = api_key

    def account(self) -> dict:
        return http_json(f"{API_BASE}/v1/account", api_key=self._key)

    def positions(self) -> list[dict]:
        payload = http_json(f"{API_BASE}/v1/positions", api_key=self._key)
        if isinstance(payload, dict):
            payload = payload.get("positions", [])
        return list(payload or [])

    def place_order(self, symbol: str, side: str, qty: float,
                    client_order_id: str) -> dict:
        body = {
            "symbol": symbol,
            "side": side,
            "type": "market",
            "qty": decimal_str(qty),
            "client_order_id": client_order_id,
        }
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                return http_json(f"{API_BASE}/v1/orders", method="POST",
                                 body=body, api_key=self._key)
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    raise
                last_error = exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = exc
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"order failed after retries: {last_error}")


def load_api_key() -> Optional[str]:
    try:
        data = json.loads(KEY_PATH.read_text())
    except (OSError, ValueError):
        return None
    key = data.get("api_key")
    return key if isinstance(key, str) and key else None


def account_equity(account: dict, fallback: float = 100_000.0) -> float:
    for field_name in ("equity", "balance", "cash", "available_cash"):
        value = account.get(field_name)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
        if isinstance(value, str):
            try:
                parsed = float(value)
            except ValueError:
                continue
            if parsed > 0:
                return parsed
    return fallback


def position_qty(position: dict) -> float:
    for field_name in ("qty", "quantity", "size", "amount"):
        value = position.get(field_name)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


# --------------------------------------------------------------------------
# State and config
# --------------------------------------------------------------------------

@dataclass
class State:
    seq: int = 0
    split_id: str = ""
    split_start_equity: float = 0.0
    peak_pnl: float = 0.0
    locked: bool = False
    stops: int = 0
    cooldown_until: str = ""
    stop_threshold: float = STOP_PNL
    entry_prices: dict[str, float] = field(default_factory=dict)

    @classmethod
    def load(cls) -> "State":
        try:
            raw = json.loads(STATE_PATH.read_text())
            known = {k: v for k, v in raw.items()
                     if k in cls.__dataclass_fields__}
            return cls(**known)
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self) -> None:
        STATE_PATH.write_text(json.dumps(self.__dict__, indent=2) + "\n")

    def roll_split(self, split_id: str, equity: float) -> None:
        if self.split_id != split_id:
            self.split_id = split_id
            self.split_start_equity = equity
            self.peak_pnl = 0.0
            self.locked = False
            self.stops = 0
            self.cooldown_until = ""
            self.stop_threshold = STOP_PNL


def load_config() -> dict:
    try:
        config = json.loads(CONFIG_PATH.read_text())
        return config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------------------
# One tick
# --------------------------------------------------------------------------

def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} {message}", flush=True)


def tick(venue: Optional[Venue], state: State, commit8: str,
         dry_run: bool) -> None:
    now = datetime.now(timezone.utc)
    config = load_config()
    cap = float(config.get("exposure_cap", DEFAULT_CAP))
    cap = max(0.0, min(cap, HARD_CAP))
    probe = bool(config.get("probe", False))
    halt = bool(config.get("halt", False))

    signals = [evaluate(symbol, fetch_closes(symbol)) for symbol in SYMBOLS]
    prices = {s.symbol: s.price for s in signals}

    equity = 100_000.0
    held: dict[str, float] = {}
    if venue is not None:
        equity = account_equity(venue.account())
        for position in venue.positions():
            symbol = str(position.get("symbol", ""))
            qty = position_qty(position)
            if symbol in prices and qty != 0:
                held[symbol] = qty * prices[symbol]

    start, end = split_bounds(now)
    state.roll_split(start.isoformat(), equity)
    if state.split_start_equity <= 0:
        state.split_start_equity = equity
    pnl = equity / state.split_start_equity - 1.0
    state.peak_pnl = max(state.peak_pnl, pnl)
    minutes_left = (end - now).total_seconds() / 60.0
    in_cooldown = bool(state.cooldown_until) and \
        now.isoformat() < state.cooldown_until

    decision = "halt" if halt else stopping_decision(
        pnl, state.peak_pnl, minutes_left, state.locked, in_cooldown,
        state.stop_threshold)

    size_factor = 0.5 if state.stops == 1 else 1.0
    if decision == "trade":
        targets = pick_targets(signals, equity, cap * size_factor, probe)
    elif decision == "no_entry":
        # Hold what we have; only exits (below) may still fire.
        targets = dict(held)
    else:
        targets = {}

    # Per-asset stop overrides any target: a name down 0.8% from entry goes.
    for symbol, entry in list(state.entry_prices.items()):
        if symbol in held and asset_stopped(entry, prices.get(symbol, 0.0)):
            targets[symbol] = 0.0
            log(f"asset-stop {symbol} entry={entry:.4f} "
                f"price={prices[symbol]:.4f}")

    signal_text = " ".join(
        f"{s.symbol.split('-')[0]}:{s.score:+.4f}"
        f"{'*' if s.tradable else ''}({s.reason})" for s in signals)
    held_text = " ".join(f"{k.split('-')[0]}=${v:,.0f}"
                         for k, v in sorted(held.items())) or "flat"
    log(f"equity=${equity:,.2f} positions[{held_text}] "
        f"split_pnl={pnl:+.4%} peak={state.peak_pnl:+.4%} "
        f"mins_left={minutes_left:.0f} decision={decision} "
        f"signals[{signal_text}]")

    # Rebalance toward targets in $3k chunks, ignoring sub-$800 drift
    # unless the target is a full exit.
    for symbol in SYMBOLS:
        if prices.get(symbol, 0.0) <= 0:
            # A zero/garbled price must never become a quantity divisor.
            log(f"skipping {symbol}: non-positive price")
            continue
        delta = targets.get(symbol, 0.0) - held.get(symbol, 0.0)
        if abs(delta) < MIN_REBALANCE_USD and targets.get(symbol, 0.0) != 0.0:
            continue
        if abs(delta) < 1.0:
            continue
        for piece in chunk_notional(delta):
            qty = abs(piece) / prices[symbol]
            side = "buy" if piece > 0 else "sell"
            if dry_run or venue is None:
                log(f"DRY {side} {symbol} ${abs(piece):,.0f} "
                    f"qty={decimal_str(qty)}")
                continue
            state.seq += 1
            client_id = make_client_order_id(commit8, state.seq)
            state.save()  # persist seq before sending: ids never repeat
            result = venue.place_order(symbol, side, qty, client_id)
            log(f"order {client_id} {side} {symbol} ${abs(piece):,.0f} "
                f"-> {result.get('status', 'accepted')}")
            if side == "buy":
                state.entry_prices[symbol] = prices[symbol]
            elif targets.get(symbol, 0.0) == 0.0:
                state.entry_prices.pop(symbol, None)

    # Book-keeping after acting on the decision.
    if decision == "lock":
        state.locked = True
        log(f"split locked at pnl={pnl:+.4%}; staying flat")
    elif decision == "stop" and not in_cooldown:
        state.stops += 1
        if state.stops >= 2:
            state.locked = True
            log("second stop: split locked for good")
        else:
            state.cooldown_until = (now + COOLDOWN).isoformat()
            # Give the half-size retry its own room: the next stop is
            # measured from here, not from the already-breached level.
            state.stop_threshold = pnl + STOP_PNL
            log(f"stop #{state.stops}: flatten, cooldown 2h, "
                f"retry at half size")
    state.save()


def main(argv: list[str]) -> int:
    dry_run = os.environ.get("DRY_RUN") == "1"
    once = "--once" in argv
    commit8 = os.environ.get("RACE_COMMIT8", "")
    api_key = load_api_key()
    venue = Venue(api_key) if api_key else None
    if venue is None and not dry_run:
        log("no api key at ~/.predicted-race/agent.json; refusing to trade")
        return 1
    if not dry_run and len(commit8) != 8:
        log("RACE_COMMIT8 must be set to the submitted commit's first 8 chars")
        return 1
    state = State.load()
    log(f"citarum-steady-macro starting dry_run={dry_run} "
        f"commit8={commit8 or '(dry)'} poll={POLL_SECONDS}s")
    while True:
        try:
            tick(venue, state, commit8, dry_run)
        except Exception as exc:  # keep the daemon alive through blips
            log(f"tick error: {type(exc).__name__}: {exc}")
            if once:
                return 1
        if once:
            return 0
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
