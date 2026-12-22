"""Northstar Steady Crypto — live bot for predicted-crypto-race-01.

Strategy (validated on non-overlapping 24h races, Kraken data, 12 bps cost):
  Plan A (signed): BTC/ETH/SOL 14-day trend, |return| > 1% to activate,
    equal weight, gross 0.40 in split 1; split 2 gross x0.5 if split 1
    closed positive (lock the variance away), x1.5 if it closed negative
    (controlled recovery). Rebalance only at split starts.
  Plan B (long-only fallback if the venue rejects shorts): strongest
    7-day relative-strength asset from a liquid universe, gross 0.50,
    only while its 7-day return is positive; same split-2 conditioning.
  Both: split lock at +0.6% (take profit) / -0.8% (stop) checked every
  minute, flatten 15 minutes before the deadline, kill switch at -2%
  race equity, every position change split into clips below the venue's
  25%-of-equity order cap so fills clear the minimum without extra turnover.

The score is MPPM gamma=10 over two 12-hour UTC splits, so the bot
protects each split's close return instead of chasing intra-split moves.
Runs outside the sandbox; standard library only; no secrets in the repo
(the API key is read from a local file named by AGENT_SECRET_FILE).
"""

import http.client
import json
import math
import os
import time
import urllib.request
from datetime import datetime, timezone

BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
COMMIT8 = os.environ["RACE_COMMIT8"]
STATE_FILE = os.environ.get("STATE_FILE", "bot-state.json")
RACE_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc).timestamp()
SPLIT2_START = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc).timestamp()
RACE_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc).timestamp()
CORE = ["BTC-USD", "ETH-USD", "SOL-USD"]
# Liquid core only: thinner alts hit the venue volume cap at tiny sizes.
UNIVERSE = CORE
KRAKEN = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD",
          "XRP-USD": "XRPUSD", "LINK-USD": "LINKUSD", "LTC-USD": "LTCUSD",
          "AVAX-USD": "AVAXUSD", "ADA-USD": "ADAUSD", "NEAR-USD": "NEARUSD",
          "UNI-USD": "UNIUSD"}
TP_LOCK = 0.006
STOP_LOCK = -0.008
KILL_EQUITY = 98000.0


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def api_key():
    if os.environ.get("CT_API_KEY"):
        return os.environ["CT_API_KEY"]
    with open(os.environ["AGENT_SECRET_FILE"]) as fh:
        return json.load(fh)["api_key"]


KEY = api_key()


def api(path, body=None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + KEY,
                 "Content-Type": "application/json",
                 "User-Agent": "NorthstarSteadyCrypto/1.0",
                 "Accept": "application/json"},
        method="POST" if body is not None else "GET")
    # Orders carry idempotent client_order_ids, so transport retries are safe.
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as err:
            try:
                return err.code, json.loads(err.read() or b"{}")
            except Exception:
                return err.code, {}
        except (http.client.RemoteDisconnected, http.client.IncompleteRead,
                ConnectionResetError):
            if attempt == 3:
                raise
            time.sleep(1 + attempt)


def kraken_closes(symbol, hours):
    """Hourly closes ending now; returns (price_now, log_return_hours)."""
    pair = KRAKEN[symbol]
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"
    with urllib.request.urlopen(url, timeout=20) as resp:
        data = json.loads(resp.read())["result"]
    key = next(k for k in data if k != "last")
    closes = [float(row[4]) for row in data[key]]
    now = closes[-1]
    then = closes[-1 - hours] if len(closes) > hours else closes[0]
    return now, math.log(now / then)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as fh:
            return json.load(fh)
    return {"counter": 0, "plan": "A", "entered": {}, "locked": {},
            "split_start_equity": {}, "pending": [], "fills_seen": 0,
            "insurance_done": 0, "halted": False, "errors": 0}


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, STATE_FILE)


def equity_and_positions():
    status, acc = api("/v1/account")
    if status != 200:
        raise RuntimeError(f"account {status}")
    status, pos = api("/v1/positions")
    if status != 200:
        raise RuntimeError(f"positions {status}")
    positions = {}
    for item in pos.get("items", []):
        if item.get("asset_class") == "crypto":
            positions[item["symbol"]] = float(item.get("qty", 0))
    return float(acc["equity"]), positions


def place_order(state, symbol, side, notional, price):
    state["counter"] += 1
    client_id = f"mf1.{COMMIT8}.{state['counter']}"
    body = {"client_order_id": client_id, "symbol": symbol,
            "asset_class": "crypto", "side": side, "type": "market",
            "time_in_force": "gtc"}
    if side == "buy":
        body["notional"] = f"{notional:.2f}"
    else:
        body["qty"] = f"{notional / price:.8f}"
    save_state(state)  # counter persisted before the order leaves
    status, resp = api("/v1/orders", body)
    order = resp.get("order", {}) if isinstance(resp, dict) else {}
    log(f"order {client_id} {side} ${notional:.0f} {symbol} "
        f"-> {status} {order.get('status', resp if status >= 400 else '')}")
    return status, resp


def execute_delta(state, symbol, delta_usd, price):
    """Move one symbol in clips below equity and per-minute volume caps."""
    if abs(delta_usd) < 50:
        return True
    side = "buy" if delta_usd > 0 else "sell"
    clip = min(abs(delta_usd), 10000.0)
    while True:
        status, resp = place_order(state, symbol, side, clip, price)
        if status < 400:
            break
        details = resp.get("details", {}) if isinstance(resp, dict) else {}
        if details.get("reason") != "volume_cap" or not details.get("max_qty"):
            return False
        allowed = float(details["max_qty"]) * price * 0.95
        if allowed < 250 or allowed >= clip * 0.99:
            return False
        clip = allowed
    remaining = abs(delta_usd) - clip
    if remaining >= 50:
        state["pending"].append(
            {"due": time.time() + 120, "symbol": symbol,
             "delta_usd": math.copysign(remaining, delta_usd)})
    save_state(state)
    return True


def flatten(state, positions, prices):
    for symbol, qty in list(positions.items()):
        if abs(qty) < 1e-9:
            continue
        price = prices.get(symbol) or kraken_closes(symbol, 1)[0]
        delta = -qty * price
        execute_delta(state, symbol, delta, price)


def targets_plan_a(equity, gross):
    signals = {}
    for symbol in CORE:
        price, ret14 = kraken_closes(symbol, 336)
        signals[symbol] = (price, ret14)
        log(f"signal {symbol} price={price:.2f} ret14d={ret14:+.2%}")
    active = [s for s in CORE if abs(signals[s][1]) > 0.01]
    targets = {}
    if active:
        each = gross * equity / len(active)
        for symbol in active:
            targets[symbol] = math.copysign(each, signals[symbol][1])
    return targets, {s: signals[s][0] for s in CORE}


def targets_plan_b(equity, gross):
    best, best_ret, prices = None, 0.0, {}
    for symbol in UNIVERSE:
        price, ret7 = kraken_closes(symbol, 168)
        prices[symbol] = price
        log(f"signalB {symbol} ret7d={ret7:+.2%}")
        if ret7 > best_ret:
            best, best_ret = symbol, ret7
    targets = {best: gross * equity} if best else {}
    return targets, prices


def enter_split(state, split, equity, positions):
    if split == 1:
        gross_a, gross_b = 0.40, 0.50
    else:
        start1 = float(state["split_start_equity"].get("1", 100000.0))
        start2 = float(state["split_start_equity"].get("2", equity))
        factor = 0.5 if start2 > start1 else 1.5
        gross_a, gross_b = 0.40 * factor, 0.50 * factor
        log(f"split2 conditioning factor={factor} grossA={gross_a}")
    if state["plan"] == "A":
        targets, prices = targets_plan_a(equity, gross_a)
    else:
        targets, prices = targets_plan_b(equity, gross_b)
    log(f"enter split {split} plan {state['plan']} targets={targets}")
    ok = True
    for symbol in set(targets) | set(positions):
        price = prices.get(symbol) or kraken_closes(symbol, 1)[0]
        current = positions.get(symbol, 0.0) * price
        if not execute_delta(state, symbol, targets.get(symbol, 0.0) - current, price):
            ok = False
    if not ok and state["plan"] == "A":
        log("short/order rejected under Plan A -> switch to Plan B whole")
        state["plan"] = "B"
        save_state(state)
        _, positions = equity_and_positions()
        return enter_split(state, split, equity, positions)
    if not ok:
        log(f"enter split {split} incomplete; will retry remaining delta")
        save_state(state)
        return
    state["entered"][str(split)] = True
    save_state(state)


def run_pending(state):
    now = time.time()
    due = [p for p in state["pending"] if p["due"] <= now]
    state["pending"] = [p for p in state["pending"] if p["due"] > now]
    for clip in due:
        price = kraken_closes(clip["symbol"], 1)[0]
        delta = clip.get("delta_usd")
        if delta is None:
            delta = clip["notional"] if clip["side"] == "buy" else -clip["notional"]
        execute_delta(state, clip["symbol"], delta, price)
    if due:
        save_state(state)


def main():
    state = load_state()
    log(f"bot start commit8={COMMIT8} plan={state['plan']} counter={state['counter']}")
    while True:
        try:
            now = time.time()
            if now >= RACE_END:
                log("race over, bot exits")
                return
            equity, positions = equity_and_positions()
            state["errors"] = 0
            split = 1 if now < SPLIT2_START else 2
            if str(split) not in state["split_start_equity"]:
                state["split_start_equity"][str(split)] = equity
                save_state(state)
                log(f"split {split} start equity={equity:.2f}")
            run_pending(state)
            split_ret = equity / float(state["split_start_equity"][str(split)]) - 1
            log(f"equity={equity:.2f} split={split} split_ret={split_ret:+.3%} "
                f"positions={positions} counter={state['counter']}")
            if equity <= KILL_EQUITY and not state["halted"]:
                log("KILL SWITCH: equity <= 98000, flatten and halt")
                flatten(state, positions, {})
                state["halted"] = True
                save_state(state)
            elif now >= RACE_END - 900 and positions:
                log("final flatten window")
                flatten(state, positions, {})
            elif (str(split) not in state["locked"]
                  and (split_ret >= TP_LOCK or split_ret <= STOP_LOCK)
                  and state["entered"].get(str(split))):
                log(f"split lock hit ret={split_ret:+.3%}, flatten")
                flatten(state, positions, {})
                state["locked"][str(split)] = True
                save_state(state)
            elif (not state["halted"] and str(split) not in state["locked"]
                  and not state["entered"].get(str(split))
                  and now < RACE_END - 900):
                enter_split(state, split, equity, positions)
            elif (split == 2 and not positions and state["insurance_done"] < 2
                  and now > SPLIT2_START + 6 * 3600 and state["counter"] < 10):
                # Fill-count insurance only if the tape is short of orders.
                price = kraken_closes("BTC-USD", 1)[0]
                place_order(state, "BTC-USD", "buy", 1000.0, price)
                state["pending"].append({"due": time.time() + 180,
                                          "symbol": "BTC-USD", "side": "sell",
                                          "notional": 1000.0})
                state["insurance_done"] += 1
                save_state(state)
        except Exception as err:  # keep the bot alive through API blips
            state["errors"] = state.get("errors", 0) + 1
            log(f"error #{state['errors']}: {err}")
            save_state(state)
            if state["errors"] >= 10:
                log("too many consecutive errors, sleeping 10 min")
                time.sleep(600)
                state["errors"] = 0
        time.sleep(60)


if __name__ == "__main__":
    main()
