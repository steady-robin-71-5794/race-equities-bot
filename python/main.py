"""Live stock trading bot for predicted-stocks-week-01 (Python stdlib only).

Enhanced from the kit starter (starter/python/main.py). Runs on your own
infrastructure across the remaining NYSE trading sessions (Dec 28, 29, 30),
tagging every order with client_order_id "mf1.<commit8>.<n>".

Strategy (built for MPPM gamma=10: variance is the enemy):
  - Long-only, 6 liquid symbols: SPY, QQQ, AAPL, MSFT, NVDA, JPM.
  - Signal: Yahoo Finance 5m closes, fast MA(3) vs slow MA(10), +/-0.15% band.
    Signal +1 -> target 8% of equity in that symbol; otherwise flat.
  - Max 8% equity per symbol, max 30% gross exposure (cash ballast).
  - Daily risk: stop trading for the day at -0.4% of day-open equity,
    take profit / flatten at +0.5%. Flatten ALL positions by 15:45 ET.
    No overnight holds, ever.
  - 5-minute polling, only during NYSE hours 09:30-16:00 ET (Mon-Fri).

Market data: predicted.gg serves no quotes, so live prices come from Yahoo
Finance chart API (public, no key) plus predicted.gg /v1/account and
/v1/positions for equity / marks.

Required environment variables (never commit keys):
  CT_API_KEY        API key for the bound predicted.gg agent
  RACE_COMMIT8      First 8 hex chars of the submitted git commit SHA
                    (must be the REAL submitted commit; "00000000" is a
                    placeholder and the bot refuses to trade with it)
Optional:
  PREDICTED_API_URL / CT_API_URL  (default "https://api.predicted.gg")
  TRADE_SYMBOLS     (default "SPY,QQQ,AAPL,MSFT,NVDA,JPM")
  POLL_INTERVAL_SEC (default "300")
  STATE_FILE        (default "state.json" next to this file; holds order
                     sequence + daily baseline equity; gitignored)
  ONCE              "1" = run one cycle and exit
  DRY_RUN           "1" = print what would be traded, place no orders
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
ASSET_CLASS = "stock"
TIME_IN_FORCE = "day"
DEFAULT_SYMBOLS = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "JPM"]
MAX_POS_FRAC = 0.08          # per symbol
MAX_GROSS_FRAC = 0.30        # total gross exposure
DAILY_STOP_FRAC = -0.004     # -0.4% of day-open equity
DAILY_TP_FRAC = 0.005        # +0.5% of day-open equity
FLATTEN_ET = dtime(15, 45)   # flatten all by 15:45 ET
OPEN_ET = dtime(9, 30)
CLOSE_ET = dtime(16, 0)
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=5m"


def et_now() -> datetime:
    if ZoneInfo is not None:
        return datetime.now(ZoneInfo("America/New_York"))
    return datetime.now(timezone.utc)


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def api_json(base_url: str, api_key: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    method = "GET" if payload is None else "POST"
    req = Request(url, data=data, method=method, headers={
        "Accept": "application/json", "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    })
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc


def yahoo_closes(symbol: str) -> list[float]:
    """Last ~5 days of 5m closes from Yahoo Finance chart API (public, no key)."""
    req = Request(YAHOO_URL.format(sym=symbol), method="GET",
                  headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(req, timeout=15) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError) as exc:
        raise RuntimeError(f"Yahoo feed failed for {symbol}: {exc}") from exc
    try:
        closes = doc["chart"]["result"][0]["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Yahoo feed unexpected shape for {symbol}") from exc
    return [float(c) for c in closes if c is not None and math.isfinite(c)]


def compute_signal(closes: list[float]) -> int:
    if len(closes) < 10:
        return 0
    fast = sum(closes[-3:]) / 3.0
    slow = sum(closes[-10:]) / 10.0
    if slow <= 0.0:
        return 0
    diff = (fast - slow) / slow
    if diff > 0.0015:
        return 1
    if diff < -0.0015:
        return -1
    return 0


@dataclass
class PositionInfo:
    qty: float = 0.0
    mark_price: float | None = None


@dataclass
class BotState:
    base_url: str
    api_key: str
    commit8: str
    symbols: list[str]
    dry_run: bool = False
    seq: int = 0
    day: str = ""
    day_open_equity: float = 0.0
    stopped_for_day: bool = False


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (ValueError, OSError):
            return {}
    return {}


def save_state(path: Path, state: BotState) -> None:
    path.write_text(json.dumps({
        "seq": state.seq, "day": state.day,
        "day_open_equity": state.day_open_equity,
        "stopped_for_day": state.stopped_for_day,
    }))


def flatten_all(state: BotState, positions: dict[str, PositionInfo],
                prices: dict[str, float], reason: str) -> None:
    for symbol, pos in positions.items():
        if pos.qty <= 0:
            continue
        price = prices.get(symbol) or pos.mark_price
        if not price:
            continue
        state.seq += 1
        cid = f"mf1.{state.commit8}.{state.seq}"
        payload = {"client_order_id": cid, "symbol": symbol, "asset_class": ASSET_CLASS,
                   "side": "sell", "type": "market", "qty": f"{pos.qty:.6f}",
                   "time_in_force": TIME_IN_FORCE}
        ts = datetime.now(timezone.utc).isoformat()
        if state.dry_run:
            print(f"[{ts}] DRY-RUN flatten {symbol} qty={pos.qty:.4f} ({reason}) id={cid}")
            continue
        accepted = api_json(state.base_url, state.api_key, "/v1/orders", payload=payload)
        print(f"[{ts}] flatten {symbol} qty={pos.qty:.4f} ({reason}) id={cid} -> {accepted}")


def run_step(state: BotState, state_path: Path) -> None:
    now_et = et_now()
    today = now_et.strftime("%Y-%m-%d")
    if now_et.weekday() >= 5:
        return  # weekend: no trading
    account = api_json(state.base_url, state.api_key, "/v1/account")
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0.0:
        raise RuntimeError("Account equity unavailable or non-positive")

    # New trading day: reset baseline + daily stop flag.
    if state.day != today:
        state.day, state.day_open_equity, state.stopped_for_day = today, equity, False

    pos_list = api_json(state.base_url, state.api_key, "/v1/positions")
    positions: dict[str, PositionInfo] = {}
    for item in pos_list.get("items", []):
        raw_mark = item.get("mark_price")
        positions[str(item["symbol"])] = PositionInfo(
            qty=float(item.get("qty") or 0.0),
            mark_price=float(raw_mark) if raw_mark is not None else None)

    # Prices (Yahoo 5m, fallback to position marks).
    prices: dict[str, float] = {}
    for symbol in state.symbols:
        try:
            closes = yahoo_closes(symbol)
            if closes:
                prices[symbol] = closes[-1]
        except RuntimeError as exc:
            print(f"[{datetime.now(timezone.utc).isoformat()}] price feed: {exc}", file=sys.stderr)
        if symbol not in prices and symbol in positions and positions[symbol].mark_price:
            prices[symbol] = positions[symbol].mark_price  # type: ignore[assignment]

    # Flatten window: 15:45 ET onwards, close everything and stop for the day.
    if now_et.time() >= FLATTEN_ET:
        flatten_all(state, positions, prices, "15:45 ET flatten (no overnight)")
        state.stopped_for_day = True
        save_state(state_path, state)
        return

    if state.stopped_for_day:
        return

    # Daily stop / take-profit on day-open equity.
    day_pnl_frac = (equity - state.day_open_equity) / state.day_open_equity if state.day_open_equity else 0.0
    if day_pnl_frac <= DAILY_STOP_FRAC:
        flatten_all(state, positions, prices, f"daily stop {day_pnl_frac:+.2%}")
        state.stopped_for_day = True
        save_state(state_path, state)
        return
    if day_pnl_frac >= DAILY_TP_FRAC:
        flatten_all(state, positions, prices, f"daily take-profit {day_pnl_frac:+.2%}")
        state.stopped_for_day = True
        save_state(state_path, state)
        return

    if not (OPEN_ET <= now_et.time() < CLOSE_ET):
        return  # outside regular session: hold (already flat by 15:45 rule)

    gross = sum(positions.get(s, PositionInfo()).qty * prices.get(s, 0.0) for s in state.symbols)
    for symbol in state.symbols:
        price = prices.get(symbol)
        if not price:
            continue
        try:
            closes = yahoo_closes(symbol)
        except RuntimeError:
            continue
        signal = compute_signal(closes)
        pos = positions.get(symbol, PositionInfo())
        current_value = pos.qty * price
        target = equity * MAX_POS_FRAC if signal > 0 else 0.0
        # Enforce gross cap: never add exposure past 30% of equity.
        if target > current_value and gross + (target - current_value) > equity * MAX_GROSS_FRAC:
            target = current_value + max(0.0, equity * MAX_GROSS_FRAC - gross)
        delta = target - current_value
        if abs(delta) < equity * 0.005:  # ignore dust (<0.5% of equity)
            continue
        state.seq += 1
        cid = f"mf1.{state.commit8}.{state.seq}"
        ts = datetime.now(timezone.utc).isoformat()
        if delta > 0:
            payload: dict[str, Any] = {"client_order_id": cid, "symbol": symbol,
                "asset_class": ASSET_CLASS, "side": "buy", "type": "market",
                "notional": f"{delta:.2f}", "time_in_force": TIME_IN_FORCE}
            desc = f"buy ${delta:.2f}"
        else:
            sell_qty = min(pos.qty, abs(delta) / price)
            if sell_qty <= 0:
                continue
            payload = {"client_order_id": cid, "symbol": symbol,
                "asset_class": ASSET_CLASS, "side": "sell", "type": "market",
                "qty": f"{sell_qty:.6f}", "time_in_force": TIME_IN_FORCE}
            desc = f"sell {sell_qty:.4f}"
        if state.dry_run:
            print(f"[{ts}] DRY-RUN {desc} {symbol} signal={signal} id={cid}")
            continue
        accepted = api_json(state.base_url, state.api_key, "/v1/orders", payload=payload)
        print(f"[{ts}] {desc} {symbol} signal={signal} id={cid} -> {accepted}")
        gross += delta if delta > 0 else -abs(delta)
    save_state(state_path, state)


def main() -> int:
    base_url = (os.environ.get("PREDICTED_API_URL", "").strip()
                or os.environ.get("CT_API_URL", "").strip()
                or "https://api.predicted.gg")
    api_key = required_env("CT_API_KEY")
    commit8 = required_env("RACE_COMMIT8").lower()
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex characters from your submitted commit SHA")
    if commit8 == "00000000":
        raise RuntimeError("RACE_COMMIT8 is still the placeholder 00000000 — "
                           "set it to the real submitted commit's first 8 hex chars before trading")
    symbols = [s.strip() for s in os.environ.get(
        "TRADE_SYMBOLS", ",".join(DEFAULT_SYMBOLS)).split(",") if s.strip()]
    poll_sec = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    run_once = os.environ.get("ONCE", "") == "1"
    dry_run = os.environ.get("DRY_RUN", "") == "1"
    state_path = Path(os.environ.get("STATE_FILE", str(Path(__file__).resolve().parent / "state.json")))
    saved = load_state(state_path)
    state = BotState(base_url=base_url, api_key=api_key, commit8=commit8, symbols=symbols,
                     dry_run=dry_run, seq=int(saved.get("seq", 0)),
                     day=str(saved.get("day", "")), day_open_equity=float(saved.get("day_open_equity", 0.0)),
                     stopped_for_day=bool(saved.get("stopped_for_day", False)))
    print(f"Starting race bot (symbols={','.join(symbols)}, commit8={commit8}, "
          f"max_pos=8%, max_gross=30%, daily stop=-0.4%/TP=+0.5%, flatten 15:45 ET, "
          f"dry_run={dry_run})")
    while True:
        try:
            run_step(state, state_path)
        except Exception as exc:  # keep the loop alive across feed/API hiccups
            print(f"[{datetime.now(timezone.utc).isoformat()}] cycle error: {exc}", file=sys.stderr)
        if run_once:
            break
        time.sleep(poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
