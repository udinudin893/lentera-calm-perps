"""Lentera Calm Perps — a calm long/flat crypto-perps bot for predicted.gg.

Design notes (written for the predicted-perps-week-01 race):

The score is an annualized MPPM with gamma = 10, which punishes variance
hard and scores a liquidation at the floor. So this bot deliberately does
the boring thing well instead of reaching for leverage:

* Long or flat only. Never short, never leveraged: total target notional
  is about 30% of paper equity, so effective leverage stays well under 1x
  and a liquidation is practically out of reach.
* A small basket of the most liquid USD perpetuals — BTC, ETH, SOL —
  weighted 50/30/20 toward BTC, the lowest-volatility leg.
* Entries are staged: each tick closes only a slice of the gap to target,
  so one bad print never decides the whole position and fills accumulate
  steadily across the week.
* A simple trend guard halves a leg's target when its price sits below
  the average of recent tick prices (long/flat discipline, no heroics).
* Daily tail rules on equity: down more than 1.2% from the UTC day start
  trims half the book, down more than 2% flattens it; up more than 1.5%
  banks a third. Each rule fires at most once per UTC day.
* Funding is charged hourly on perpetuals, so the bot refuses to churn:
  it only trades when the gap to target is material, and it skips adding
  to a leg whose hourly funding rate is unusually expensive for longs.

Reference prices come from Hyperliquid's public API (predicted.gg itself
serves no quotes). Orders go to predicted.gg tagged
``mf1.<commit8>.<n>`` with a persistent counter kept in a local state
file outside this repository, so repeated ticks are idempotent-ish: a
tick that finds the book already at target places no orders.

Usage:
    CT_API_KEY=... RACE_COMMIT8=<8 hex> python3 bot.py tick [--dry-run]
    CT_API_KEY=... python3 bot.py status

Standard library only. The API key is read from the environment and is
never printed or committed.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL") or os.environ.get(
    "CT_API_URL", "https://api.predicted.gg"
)
HL_INFO = "https://api.hyperliquid.xyz/info"
USER_AGENT = "lentera-calm-perps"

# symbol -> (weight of target notional, qty decimals, min qty)
LEGS = {
    "BTC-PERP.HYPERLIQUID": (0.50, 5, 0.00001),
    "ETH-PERP.HYPERLIQUID": (0.30, 4, 0.0001),
    "SOL-PERP.HYPERLIQUID": (0.20, 2, 0.01),
}
TARGET_FRACTION = 0.30        # total notional target / equity (~0.3x)
SLICE = 1.0 / 3.0             # fraction of the gap closed per tick:
                              # ~3 ticks to full size, fills spread out,
                              # no single print decides the whole book
MIN_GAP_USD = 300.0           # ignore gaps smaller than this (anti-churn;
                              # hourly funding makes churn a steady leak)
TREND_SCALE = 0.5             # target scale when below recent average
TAIL_TRIM = -0.012            # -1.2% day equity -> trim half
TAIL_FLAT = -0.020            # -2.0% day equity -> flatten
TAKE_PROFIT = 0.015           # +1.5% day equity -> bank a third
HISTORY_KEEP = 24             # tick prices remembered per leg


def state_path() -> Path:
    env = os.environ.get("BOT_STATE", "").strip()
    if env:
        return Path(env)
    # Default: ../private/state.json next to this repo (kept out of git).
    return Path(__file__).resolve().parent.parent / "private" / "state.json"


def load_state() -> dict:
    path = state_path()
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"counter": 0, "day": None, "day_start_equity": None,
            "fired": [], "history": {}}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def http_json(url: str, payload=None, api_key: str | None = None,
              method: str | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT,
               "Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        url, data=data, method=method or ("GET" if data is None else "POST"),
        headers=headers)
    # Public price feeds hiccup; retry reads (and idempotent price
    # lookups) a couple of times. Order placement is a POST to the
    # trading API and is never blindly retried here — a duplicate order
    # would be worse than a missed tick.
    attempts = 3 if (data is None or "hyperliquid" in url) else 1
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                print(f"request to {url} failed ({exc}); retrying")
    raise RuntimeError(f"request to {url} failed: {last_exc}")


def api(path: str, api_key: str, payload=None) -> dict:
    return http_json(API_BASE.rstrip("/") + path, payload=payload,
                     api_key=api_key)


def reference_prices() -> dict[str, float]:
    """Mid prices for BTC/ETH/SOL from Hyperliquid's public API."""
    mids = http_json(HL_INFO, payload={"type": "allMids"})
    prices = {}
    for symbol in LEGS:
        base = symbol.split("-")[0]
        if base in mids:
            prices[symbol] = float(mids[base])
    return prices


# Longs pay funding when the hourly rate is positive. Above this rate
# (0.03%/hour, roughly 0.72%/day) carrying a fresh long is a real drag
# on a variance-penalized score, so the bot waits instead of adding.
FUNDING_SKIP_HOURLY = 0.0003


def funding_rates() -> dict[str, float]:
    """Current hourly funding per leg from Hyperliquid's public API.

    Best-effort: any failure returns an empty dict and the tick proceeds
    on prices alone rather than not trading at all.
    """
    try:
        meta, ctxs = http_json(HL_INFO, payload={"type": "metaAndAssetCtxs"})
        names = [asset.get("name") for asset in meta.get("universe", [])]
        by_base = {name: float(ctx.get("funding", 0) or 0)
                   for name, ctx in zip(names, ctxs)}
    except Exception as exc:  # public feed hiccup must not kill the tick
        print(f"funding lookup failed ({exc}); continuing without it")
        return {}
    return {symbol: by_base[symbol.split("-")[0]]
            for symbol in LEGS if symbol.split("-")[0] in by_base}


def get_equity(api_key: str) -> float:
    account = api("/v1/account", api_key)
    return float(account.get("equity") or account.get("cash") or 0)


def get_positions(api_key: str) -> dict[str, float]:
    """Signed qty per symbol (long positive). Tolerant of field naming."""
    data = api("/v1/positions", api_key)
    items = data.get("items", []) if isinstance(data, dict) else data
    out: dict[str, float] = {}
    for item in items or []:
        symbol = item.get("symbol")
        if not symbol:
            continue
        qty = item.get("qty", item.get("quantity", item.get("position_qty", 0)))
        qty = float(qty or 0)
        side = str(item.get("side", "")).lower()
        if side in ("short", "sell") and qty > 0:
            qty = -qty
        out[symbol] = out.get(symbol, 0.0) + qty
    return out


def fmt_qty(qty: float, decimals: int) -> str:
    text = f"{qty:.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


def place_order(api_key: str, commit8: str, state: dict, symbol: str,
                side: str, qty: float, ref_price: float,
                dry_run: bool) -> dict | None:
    """One tagged order. Market first; a near-touch limit as fallback."""
    _, decimals, min_qty = LEGS[symbol]
    qty = round(qty, decimals)
    if qty < min_qty:
        return None
    def next_id() -> str:
        state["counter"] = int(state.get("counter", 0)) + 1
        # Persist the counter BEFORE sending: if the connection drops
        # after the server accepted the order, the next tick must never
        # reuse this client_order_id with a different body (the API
        # rightly answers 409 idempotency_conflict).
        if not dry_run:
            save_state(state)
        return f"mf1.{commit8}.{state['counter']}"

    client_id = next_id()
    base = {"client_order_id": client_id, "symbol": symbol,
            "asset_class": "crypto", "side": side,
            "qty": fmt_qty(qty, decimals)}
    if dry_run:
        print(f"[dry] {side} {base['qty']} {symbol} @~{ref_price} ({client_id})")
        return {"dry_run": True, "client_order_id": client_id}
    payload = {**base, "type": "market", "time_in_force": "gtc"}
    try:
        accepted = api("/v1/orders", api_key, payload=payload)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"market order rejected ({exc.code}): {body[:200]}; "
              "retrying as near-touch limit", file=sys.stderr)
        limit = ref_price * (1.002 if side == "buy" else 0.998)
        # A different body needs a fresh client_order_id.
        client_id = next_id()
        accepted = api("/v1/orders", api_key,
                       payload={**base, "client_order_id": client_id,
                                "type": "limit",
                                "limit_price": f"{limit:.4f}",
                                "time_in_force": "gtc"})
    except RuntimeError:
        # Connection dropped mid-flight: the order may already exist.
        # Look it up by client_order_id; only if it truly is absent is
        # resending the identical body safe (idempotency key).
        existing = find_order(api_key, client_id)
        if existing is not None:
            print(f"{side} {base['qty']} {symbol} -> recovered after "
                  f"dropped connection, status={existing.get('status')} "
                  f"filled={existing.get('filled_qty')} ({client_id})")
            return existing
        accepted = api("/v1/orders", api_key, payload=payload)
    order = accepted.get("order", accepted)
    print(f"{side} {base['qty']} {symbol} -> status={order.get('status')} "
          f"filled={order.get('filled_qty')} ({client_id})")
    return order


def find_order(api_key: str, client_id: str) -> dict | None:
    try:
        data = api("/v1/orders", api_key)
    except Exception:
        return None
    for item in data.get("items", []) if isinstance(data, dict) else []:
        if item.get("client_order_id") == client_id:
            return item
    return None


def trend_scale(state: dict, symbol: str, price: float) -> float:
    history = state.get("history", {}).get(symbol, [])
    if len(history) >= 4 and price < sum(history) / len(history):
        return TREND_SCALE
    return 1.0


def tick(api_key: str, commit8: str, dry_run: bool) -> int:
    state = load_state()
    equity = get_equity(api_key)
    positions = get_positions(api_key)
    prices = reference_prices()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("day") != today:
        state["day"] = today
        state["day_start_equity"] = equity
        state["fired"] = []
    day_start = float(state.get("day_start_equity") or equity)
    day_ret = (equity / day_start - 1.0) if day_start else 0.0
    fired = set(state.get("fired", []))
    print(f"equity={equity:.2f} day_start={day_start:.2f} "
          f"day_ret={day_ret:+.3%} positions={positions}")

    # Remember prices for the trend guard (this tick included last).
    history = state.setdefault("history", {})
    for symbol, price in prices.items():
        series = history.setdefault(symbol, [])
        series.append(price)
        del series[:-HISTORY_KEEP]

    def sell_fraction(fraction: float, label: str) -> None:
        for symbol in LEGS:
            held = positions.get(symbol, 0.0)
            if held > 0 and symbol in prices:
                try:
                    place_order(api_key, commit8, state, symbol, "sell",
                                held * fraction, prices[symbol], dry_run)
                except Exception as exc:
                    print(f"{symbol} sell failed ({exc}); "
                          "continuing with other legs", file=sys.stderr)
        fired.add(label)

    # Daily tail / take-profit rules, each at most once per UTC day.
    if day_ret <= TAIL_FLAT and "flat" not in fired:
        sell_fraction(1.0, "flat")
    elif day_ret <= TAIL_TRIM and "trim" not in fired:
        sell_fraction(0.5, "trim")
    elif day_ret >= TAKE_PROFIT and "bank" not in fired:
        sell_fraction(1.0 / 3.0, "bank")
    else:
        # Normal staged entry / rebalance toward the calm target.
        funding = funding_rates()
        target_total = equity * TARGET_FRACTION
        for symbol, (weight, _dec, _min) in LEGS.items():
            if symbol not in prices:
                print(f"no reference price for {symbol}; skipping")
                continue
            price = prices[symbol]
            scale = trend_scale(state, symbol, price)
            target_usd = target_total * weight * scale
            held_usd = positions.get(symbol, 0.0) * price
            gap_usd = target_usd - held_usd
            if abs(gap_usd) < MIN_GAP_USD:
                print(f"{symbol}: at target (held ${held_usd:,.0f}, "
                      f"target ${target_usd:,.0f})")
                continue
            step_usd = gap_usd * SLICE
            side = "buy" if step_usd > 0 else "sell"
            if side == "buy" and funding.get(symbol, 0.0) > FUNDING_SKIP_HOURLY:
                print(f"{symbol}: hourly funding "
                      f"{funding[symbol]:.4%} too rich for longs; "
                      "waiting a tick")
                continue
            qty = abs(step_usd) / price
            if side == "sell":
                qty = min(qty, max(positions.get(symbol, 0.0), 0.0))
            try:
                place_order(api_key, commit8, state, symbol, side, qty,
                            price, dry_run)
            except Exception as exc:
                print(f"{symbol} {side} failed ({exc}); "
                      "continuing with other legs", file=sys.stderr)

    state["fired"] = sorted(fired)
    if not dry_run:
        save_state(state)
    return 0


def status(api_key: str) -> int:
    equity = get_equity(api_key)
    positions = get_positions(api_key)
    prices = reference_prices()
    print(f"equity={equity:.2f}")
    total = 0.0
    for symbol in LEGS:
        qty = positions.get(symbol, 0.0)
        price = prices.get(symbol, 0.0)
        total += abs(qty * price)
        print(f"{symbol}: qty={qty} ref={price} notional=${qty * price:,.2f}")
    print(f"gross notional=${total:,.2f} "
          f"({total / equity:.1%} of equity)" if equity else "no equity")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("tick", "status"):
        print(__doc__.split("Usage:")[1].split("\n\n")[0].strip())
        return 2
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        print("CT_API_KEY is not set", file=sys.stderr)
        return 2
    if argv[1] == "status":
        return status(api_key)
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the "
              "submitted commit", file=sys.stderr)
        return 2
    return tick(api_key, commit8, dry_run="--dry-run" in argv[2:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
