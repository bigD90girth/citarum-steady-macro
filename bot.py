"""Citarum Steady Macro — live paper-trading bot for predicted-crypto-race-01.

The race is scored by annualized MPPM (gamma=10) over two 12-hour splits.
That metric punishes variance hard and pays nothing at or below cash par, so
this bot does not chase the biggest return. It takes small, trend-filtered
long positions in BTC/ETH/SOL spot, locks a split's gain into cash once the
split is clearly ahead, cuts a split that is clearly behind, and flattens
before each split boundary so both splits have to stand on their own.

Paper only: every order goes to predicted.gg's simulated arena. No real
funds, no wallet, no leverage, long-only spot, crypto asset class only.

Environment (never commit the key):
  CT_API_KEY          predicted.gg agent key (required unless DRY_RUN=1)
  RACE_COMMIT8        first 8 hex chars of the submitted commit SHA
  PREDICTED_API_URL   default https://api.predicted.gg
  STATE_FILE          default ./bot-state.json (seq, split P&L, cooldowns)
  CONFIG_FILE         default ./bot-config.json (optional live overrides:
                      {"exposure_cap": 0.12, "halt": false})
  POLL_INTERVAL_SEC   default 300
  ONCE=1              run one tick and exit
  DRY_RUN=1           read live Coinbase prices, print decisions, no orders
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
COINBASE = "https://api.exchange.coinbase.com"

# Race window (UTC): two equal 12-hour splits.
SPLIT_BOUNDS = [
    datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
    datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc),
    datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
]

BASE_EXPOSURE_CAP = 0.12      # gross long notional / equity in normal mode
HARD_EXPOSURE_CAP = 0.25      # never exceed, whatever the config says
LOCK_GAIN_FRAC = 0.0008       # split P&L +0.08% of equity -> cash, split done
STOP_LOSS_FRAC = -0.0006      # split P&L -0.06% -> flatten, cooldown, retry small
TRAIL_PEAK_FRAC = 0.0005      # trailing lock arms once peak split gain >= +0.05%
TRAIL_KEEP_FRAC = 0.55        # ...and fires if we give back to 55% of that peak
POSITION_STOP_FRAC = -0.008   # single-asset -0.8% from entry -> exit that asset
MIN_ORDER_USD = 800.0         # ignore rebalances smaller than this (churn guard)
MAX_CHUNK_USD = 3000.0        # split orders into chunks (fills gate, gentler fills)
NO_ENTRY_LAST_MIN = 45        # no new entries in the last 45 min of a split
FLATTEN_LAST_MIN = 25         # fully in cash for the last 25 min of a split


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


# --------------------------------------------------------------------------
# Pure strategy math (unit-tested in test_bot.py)
# --------------------------------------------------------------------------

def ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    k = 2.0 / (period + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


@dataclass
class Signal:
    symbol: str
    price: float
    score: float        # >0 means trend is up; magnitude ranks the symbols
    extended: bool      # price stretched too far above trend to chase


def compute_signal(symbol: str, closes: list[float]) -> Signal:
    """Trend score from 15-minute closes: EMA8/24 slope plus 4h momentum.

    Long-only spot has no short side, so a downtrend simply scores <= 0 and
    the bot holds cash for that symbol — cash is the hedge.
    """
    price = closes[-1]
    e8, e24, e72 = ema(closes, 8), ema(closes, 24), ema(closes, 72)
    slope = (e8 / e24 - 1.0) if e24 > 0 else 0.0
    mom_4h = (price / closes[-17] - 1.0) if len(closes) >= 17 and closes[-17] > 0 else 0.0
    score = slope * 100.0 + mom_4h * 20.0
    if price < e72:            # below the 18h trend: no long, whatever the bounce
        score = min(score, 0.0)
    extended = e24 > 0 and (price / e24 - 1.0) > 0.010
    return Signal(symbol=symbol, price=price, score=score, extended=extended)


def target_weights(signals: list[Signal], exposure_cap: float) -> dict[str, float]:
    """Equity fractions for the top-2 positive, non-extended trends."""
    ranked = sorted(
        (s for s in signals if s.score > 0 and not s.extended),
        key=lambda s: s.score, reverse=True,
    )[:2]
    if not ranked:
        return {}
    total = sum(s.score for s in ranked)
    return {s.symbol: exposure_cap * s.score / total for s in ranked}


def split_index(now: datetime) -> int:
    """0 or 1 inside the race window, -1 outside it."""
    for i in range(2):
        if SPLIT_BOUNDS[i] <= now < SPLIT_BOUNDS[i + 1]:
            return i
    return -1


def split_decision(pnl_frac: float, peak_frac: float, stops_used: int) -> str:
    """Optimal-stopping rule for one split: 'lock', 'stop', or 'trade'."""
    if pnl_frac >= LOCK_GAIN_FRAC:
        return "lock"
    if peak_frac >= TRAIL_PEAK_FRAC and pnl_frac <= peak_frac * TRAIL_KEEP_FRAC:
        return "lock"
    if pnl_frac <= STOP_LOSS_FRAC:
        return "lock" if stops_used >= 1 else "stop"
    return "trade"


def mppm_gamma10(split_returns: list[float]) -> float:
    """Annualized MPPM at gamma=10, rf=0 — for reporting, mirrors the scorer."""
    if not split_returns:
        return 0.0
    gamma = 10.0
    terms = [(1.0 + r) ** (1.0 - gamma) for r in split_returns]
    return (365.0 / (1.0 - gamma)) * math.log(sum(terms) / len(terms))


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

class RateLimited(Exception):
    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after


def http_json(url: str, api_key: str | None = None,
              payload: dict[str, Any] | None = None, timeout: float = 30.0,
              method: str | None = None) -> Any:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": "citarum-steady-macro/1.0"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(url, data=data,
                  method=method or ("POST" if payload is not None else "GET"),
                  headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        if exc.code == 429:
            wait = float(exc.headers.get("Retry-After") or 30)
            raise RateLimited(wait) from exc
        raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc


def coinbase_closes(symbol: str) -> list[float]:
    """15-minute closes, oldest first, from Coinbase's public feed."""
    rows = http_json(f"{COINBASE}/products/{symbol}/candles?granularity=900", timeout=15)
    rows = sorted(rows, key=lambda r: r[0])
    return [float(r[4]) for r in rows]


# --------------------------------------------------------------------------
# Bot
# --------------------------------------------------------------------------

class Bot:
    def __init__(self) -> None:
        self.dry_run = os.environ.get("DRY_RUN") == "1"
        self.base_url = (os.environ.get("PREDICTED_API_URL")
                         or os.environ.get("CT_API_URL")
                         or "https://api.predicted.gg").rstrip("/")
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not self.dry_run:
            if not self.api_key:
                raise RuntimeError("CT_API_KEY is required")
            if len(self.commit8) != 8 or any(c not in "0123456789abcdef" for c in self.commit8):
                raise RuntimeError("RACE_COMMIT8 must be 8 hex chars of the submitted commit")
        self.state_path = Path(os.environ.get("STATE_FILE", "bot-state.json"))
        self.config_path = Path(os.environ.get("CONFIG_FILE", "bot-config.json"))
        self.state: dict[str, Any] = self._load(self.state_path, {
            "seq": 0, "fills": 0, "split": -1, "split_start_equity": None,
            "split_peak_frac": 0.0, "locked_split": -1, "stops_used": 0,
            "cooldown_until": {}, "entry_price": {}, "split_returns": [],
        })

    @staticmethod
    def _load(path: Path, default: dict[str, Any]) -> dict[str, Any]:
        try:
            loaded = json.loads(path.read_text())
            return {**default, **loaded} if isinstance(loaded, dict) else default
        except (OSError, json.JSONDecodeError):
            return default

    def save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2) + "\n")
        tmp.replace(self.state_path)

    def config(self) -> dict[str, Any]:
        return self._load(self.config_path, {})

    # -- venue reads -------------------------------------------------------
    def account_equity(self) -> float:
        if self.dry_run:
            return 100_000.0
        acct = http_json(f"{self.base_url}/v1/account", self.api_key)
        equity = float(acct.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError(f"bad equity in account response: {acct!r:.200}")
        return equity

    def positions(self) -> dict[str, float]:
        if self.dry_run:
            return {}
        doc = http_json(f"{self.base_url}/v1/positions", self.api_key)
        out: dict[str, float] = {}
        for item in doc.get("items", []):
            qty = float(item.get("qty") or 0.0)
            if qty != 0.0:
                out[str(item["symbol"])] = qty
        return out

    # -- orders ------------------------------------------------------------
    def place_order(self, symbol: str, side: str, usd: float, price: float) -> None:
        """One tagged market order. Seq is persisted before sending, so a
        crash-and-retry reuses the same client_order_id and the venue
        answers with the original order instead of double-filling."""
        chunks = max(1, math.ceil(usd / MAX_CHUNK_USD))
        chunk_usd = usd / chunks
        for _ in range(chunks):
            self.state["seq"] += 1
            client_id = f"mf1.{self.commit8 or 'dryrun00'}.{self.state['seq']}"
            self.save_state()
            if side == "buy":
                payload: dict[str, Any] = {
                    "client_order_id": client_id, "symbol": symbol,
                    "asset_class": "crypto", "side": "buy", "type": "market",
                    "notional": f"{chunk_usd:.2f}", "time_in_force": "gtc",
                }
            else:
                payload = {
                    "client_order_id": client_id, "symbol": symbol,
                    "asset_class": "crypto", "side": "sell", "type": "market",
                    "qty": f"{chunk_usd / price:.8f}", "time_in_force": "gtc",
                }
            if self.dry_run:
                log(f"DRY {side} ${chunk_usd:,.0f} {symbol} id={client_id}")
                continue
            accepted = http_json(f"{self.base_url}/v1/orders", self.api_key, payload)
            order = accepted.get("order") or {}
            status = str(order.get("status", "accepted"))
            if "fill" in status:
                self.state["fills"] += 1
            self.save_state()
            log(f"{side} ${chunk_usd:,.0f} {symbol} id={client_id} status={status} "
                f"fills_so_far={self.state['fills']}")

    def flatten(self, positions: dict[str, float], prices: dict[str, float], why: str) -> None:
        for symbol, qty in positions.items():
            if symbol in prices and qty > 0:
                log(f"flatten {symbol} ({why})")
                self.place_order(symbol, "sell", qty * prices[symbol], prices[symbol])
                self.state["entry_price"].pop(symbol, None)
        self.save_state()

    # -- one tick ----------------------------------------------------------
    def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        cfg = self.config()
        if cfg.get("halt"):
            log("halt flag set in config; holding positions, no orders")
            return
        idx = split_index(now)
        if idx < 0 and not self.dry_run:
            log("outside race window; no orders")
            return
        equity = self.account_equity()
        positions = self.positions()
        signals = []
        prices: dict[str, float] = {}
        for symbol in SYMBOLS:
            closes = coinbase_closes(symbol)
            sig = compute_signal(symbol, closes)
            signals.append(sig)
            prices[symbol] = sig.price
        log("equity=${:,.2f} pos={} signals={}".format(
            equity, {k: round(v, 6) for k, v in positions.items()},
            {s.symbol: round(s.score, 3) for s in signals}))

        # Split bookkeeping: a new split resets the stopping rule.
        if idx != self.state["split"]:
            if self.state["split"] >= 0 and self.state["split_start_equity"]:
                ret = equity / self.state["split_start_equity"] - 1.0
                self.state["split_returns"].append(ret)
                log(f"split {self.state['split']} closed return={ret:+.4%} "
                    f"mppm_so_far={mppm_gamma10(self.state['split_returns']):.4f}")
            self.state.update(split=idx, split_start_equity=equity,
                              split_peak_frac=0.0, stops_used=0)
            self.save_state()
        start_equity = self.state["split_start_equity"] or equity
        pnl_frac = equity / start_equity - 1.0
        self.state["split_peak_frac"] = max(self.state["split_peak_frac"], pnl_frac)

        minutes_left = (SPLIT_BOUNDS[idx + 1] - now).total_seconds() / 60.0 if idx >= 0 else 999
        decision = split_decision(pnl_frac, self.state["split_peak_frac"],
                                  self.state["stops_used"])
        log(f"split={idx} pnl={pnl_frac:+.4%} peak={self.state['split_peak_frac']:+.4%} "
            f"decision={decision} locked={self.state['locked_split']} "
            f"fills={self.state['fills']} mins_left={minutes_left:.0f}")

        if self.state["locked_split"] == idx:
            if positions:
                self.flatten(positions, prices, "split locked")
            return
        if minutes_left <= FLATTEN_LAST_MIN:
            self.flatten(positions, prices, "end of split")
            self.state["locked_split"] = idx
            self.save_state()
            return
        if decision == "lock":
            self.flatten(positions, prices, f"lock split at {pnl_frac:+.4%}")
            self.state["locked_split"] = idx
            self.save_state()
            return
        if decision == "stop":
            self.flatten(positions, prices, f"split stop at {pnl_frac:+.4%}")
            self.state["stops_used"] += 1
            cooldown = now.timestamp() + 2 * 3600
            for symbol in SYMBOLS:
                self.state["cooldown_until"][symbol] = cooldown
            self.save_state()
            return

        # Per-asset stop: one bad coin should not drag the split.
        for symbol, qty in list(positions.items()):
            entry = self.state["entry_price"].get(symbol)
            if entry and prices[symbol] / entry - 1.0 <= POSITION_STOP_FRAC:
                log(f"position stop {symbol} entry={entry} now={prices[symbol]}")
                self.place_order(symbol, "sell", qty * prices[symbol], prices[symbol])
                self.state["cooldown_until"][symbol] = now.timestamp() + 90 * 60
                self.state["entry_price"].pop(symbol, None)
                positions.pop(symbol)
        self.save_state()

        if minutes_left <= NO_ENTRY_LAST_MIN:
            return

        cap = float(cfg.get("exposure_cap", BASE_EXPOSURE_CAP))
        if self.state["stops_used"] >= 1:
            cap = min(cap, BASE_EXPOSURE_CAP / 2)   # retry after a stop at half size
        cap = max(0.0, min(cap, HARD_EXPOSURE_CAP))
        weights = target_weights(signals, cap)
        if not weights and cfg.get("probe"):
            # Behind late in the race with no uptrend anywhere: a small probe
            # in the least-bad coin beats a guaranteed cash-par split. Only
            # enabled by hand via config; the stopping rules still apply.
            best = max(signals, key=lambda s: s.score)
            if best.score > -1.5 and not best.extended:
                weights = {best.symbol: min(0.05, cap)}
                log(f"probe mode: {best.symbol} score={best.score:.3f}")
        for symbol in SYMBOLS:
            if self.state["cooldown_until"].get(symbol, 0) > now.timestamp():
                weights.pop(symbol, None)
        log(f"cap={cap:.2%} target_weights={ {k: round(v, 4) for k, v in weights.items()} }")

        for symbol in SYMBOLS:
            current_usd = positions.get(symbol, 0.0) * prices[symbol]
            target_usd = weights.get(symbol, 0.0) * equity
            delta = target_usd - current_usd
            if abs(delta) < MIN_ORDER_USD:
                continue
            if delta > 0:
                self.place_order(symbol, "buy", delta, prices[symbol])
                prev = self.state["entry_price"].get(symbol, prices[symbol])
                self.state["entry_price"][symbol] = (
                    (prev * current_usd + prices[symbol] * delta) / (current_usd + delta)
                    if current_usd > 0 else prices[symbol])
            else:
                self.place_order(symbol, "sell", min(-delta, current_usd), prices[symbol])
                if target_usd < MIN_ORDER_USD:
                    self.state["entry_price"].pop(symbol, None)
            self.save_state()

    def run(self) -> int:
        poll = max(30, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
        once = os.environ.get("ONCE") == "1" or self.dry_run
        log(f"start dry_run={self.dry_run} commit8={self.commit8 or '-'} poll={poll}s")
        while True:
            try:
                self.tick()
            except RateLimited as exc:
                log(f"rate limited; waiting {exc.retry_after:.0f}s")
                time.sleep(min(exc.retry_after, 600))
            except Exception as exc:  # keep the daemon alive through feed blips
                log(f"tick error: {exc}")
            if once:
                return 0
            time.sleep(poll)


if __name__ == "__main__":
    sys.exit(Bot().run())
