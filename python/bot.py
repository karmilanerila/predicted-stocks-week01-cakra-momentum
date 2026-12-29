"""Cakra Momentum Levered Week - live bot for predicted-stocks-week-01.

Tournament sizing for the final two sessions: the paid-25 cutoff sits near
+4.94% raw profit (MPPM gamma=10 ~3.78) while the incumbent steady basket
is near +0.09%, so P(paid) for the incumbent is ~0. Walk-forward on ~466
rolling 2-session windows (Yahoo daily, 2y): top-3 10-session momentum
among levered ETFs at 1.90x gross gives P(>=+5.5%) ~0.33-0.35 in both
halves vs 0.000 for the incumbent. Profit lock at +6.5% equity flattens
and halts; catastrophe guard at -8%; final session flattens 15:30 ET.
No tight stop: daily-close stops hurt in walk-forward (rebound effect).

Env: CT_API_KEY, RACE_COMMIT8, optional PREDICTED_API_URL, BOT_STATE_PATH,
POLL_SEC, ONCE=1. Orders tagged mf1.<commit8>.<seq>, seq persisted.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BASE = os.environ.get("PREDICTED_API_URL", "https://predicted.gg").rstrip("/")
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["RACE_COMMIT8"].lower()
STATE_PATH = os.environ.get("BOT_STATE_PATH", "bot-state-v2.json")
POLL = int(os.environ.get("POLL_SEC", "300"))

UNIVERSE = ["SOXL", "TQQQ", "TECL", "FNGU", "SPXL", "UPRO", "NVDL"]
TOP_K = 3
GROSS = 1.90
LOOKBACK = 10
PROFIT_LOCK = 106500.0  # +6.5% on the $100k base: above paid-25 cutoff, lock it
CATASTROPHE = 92000.0   # -8%: flatten to protect MPPM from a ruin path
SESSIONS = {date(2026, 12, 29), date(2026, 12, 30)}
FINAL_DAY = date(2026, 12, 30)


def log(msg):
    print(f"[{datetime.now(ET).isoformat()}] {msg}", flush=True)


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={
        "Accept": "application/json", "Content-Type": "application/json",
        "Authorization": "Bearer " + KEY,
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"})
    last_exc = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError:
            raise
        except Exception as e:
            last_exc = e
            time.sleep(2 * (attempt + 1))
    raise last_exc


def yahoo_closes(symbol):
    doc = None
    last_exc = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{symbol}?interval=1d&range=3mo"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                doc = json.loads(r.read())
            break
        except Exception as e:
            last_exc = e
    if doc is None:
        raise last_exc
    result = doc["chart"]["result"][0]
    closes = [c for c in result["indicators"]["quote"][0]["close"] if c]
    last = float(result["meta"].get("regularMarketPrice") or closes[-1])
    return last, closes


def pick_targets():
    """Top-K by LOOKBACK-session momentum using prior closes only."""
    scored = []
    prices = {}
    for symbol in UNIVERSE:
        try:
            last, closes = yahoo_closes(symbol)
        except Exception as e:
            log(f"price feed error {symbol}: {e}; excluded")
            continue
        prices[symbol] = last
        if len(closes) > LOOKBACK:
            mom = closes[-2] / closes[-2 - LOOKBACK] - 1 if len(closes) >= LOOKBACK + 2 else 0.0
            scored.append((mom, symbol))
    scored.sort(reverse=True)
    log(f"momentum10={[(s, round(m * 100, 2)) for m, s in scored]}")
    return [s for _, s in scored[:TOP_K]], prices


def load_state():
    try:
        return json.load(open(STATE_PATH))
    except Exception:
        return {"seq": 0, "halted": False, "ranked_day": "", "targets": []}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_PATH)


def place(st, symbol, side, notional=None, qty=None):
    st["seq"] += 1
    coid = f"mf1.{COMMIT8}.{st['seq']}"
    body = {"client_order_id": coid, "symbol": symbol, "asset_class": "stock",
            "side": side, "type": "market", "time_in_force": "day"}
    if notional is not None:
        body["notional"] = f"{notional:.2f}"
    if qty is not None:
        body["qty"] = f"{qty:.6f}"
    try:
        code, d = api("POST", "/v1/orders", body)
    except urllib.error.HTTPError as e:
        log(f"ORDER REJECT {coid} {side} {symbol} HTTP {e.code} {e.read().decode(errors='replace')[:200]}")
        save_state(st)
        return False
    order = d.get("order") or {}
    log(f"ORDER {coid} {side} {symbol} notional={notional} qty={qty} "
        f"http={code} status={order.get('status')} filled_qty={order.get('filled_qty')}")
    save_state(st)
    return True


def cycle(st):
    now = datetime.now(ET)
    today = now.date()
    if today not in SESSIONS:
        log(f"not a session day ({today}); idle")
        return
    flatten_final = today == FINAL_DAY and now.time() >= dtime(15, 30)
    if now.time() < dtime(9, 35) or (now.time() >= dtime(16, 0) and not flatten_final):
        log(f"outside trade window {now.time()}; idle")
        return

    _, acct = api("GET", "/v1/account")
    equity = float(acct.get("equity") or 0)
    if equity <= 0:
        for dom in acct.get("domains", []):
            if dom.get("domain") == "equities_options":
                equity = float(dom.get("domain_equity") or 0)
    if equity <= 0:
        log("equity unavailable; idle")
        return

    _, pos_doc = api("GET", "/v1/positions")
    positions = {item["symbol"]: item for item in pos_doc.get("items", [])}

    flatten = flatten_final
    if equity >= PROFIT_LOCK and not st.get("halted"):
        log(f"PROFIT LOCK equity={equity:.2f} >= {PROFIT_LOCK}: flatten and halt")
        flatten = True
        st["halted"] = True
    if equity <= CATASTROPHE and not st.get("halted"):
        log(f"CATASTROPHE equity={equity:.2f} <= {CATASTROPHE}: flatten and halt")
        flatten = True
        st["halted"] = True
    if st.get("halted"):
        flatten = True

    if flatten:
        targets, prices = [], {}
    elif st.get("ranked_day") == str(today) and st.get("targets"):
        targets, prices = st["targets"], {}
        for symbol in targets:
            try:
                prices[symbol], _ = yahoo_closes(symbol)
            except Exception:
                pass
    else:
        targets, prices = pick_targets()
        if len(targets) < TOP_K:
            log(f"only {len(targets)} ranked; keep current book, retry next cycle")
            return
        st["ranked_day"] = str(today)
        st["targets"] = targets

    slice_notional = equity * GROSS / TOP_K if targets else 0.0
    log(f"equity={equity:.2f} targets={targets} slice={slice_notional:.0f} "
        f"flatten={flatten} positions={ {s: p.get('qty') for s, p in positions.items()} }")

    # Sell non-targets first to free margin, then rebalance targets.
    for symbol, pos in positions.items():
        if symbol not in targets:
            qty = float(pos.get("qty") or 0)
            if qty > 0:
                place(st, symbol, "sell", qty=qty)
    for symbol in targets:
        pos = positions.get(symbol, {})
        qty = float(pos.get("qty") or 0)
        mark = float(pos.get("mark_price") or prices.get(symbol) or 0)
        if mark <= 0:
            log(f"{symbol} no mark; skip")
            continue
        current = qty * mark
        delta = slice_notional - current
        log(f"{symbol} mark={mark:.2f} target={slice_notional:.0f} current={current:.0f} delta={delta:.0f}")
        if abs(delta) < max(1000.0, equity * 0.01):
            continue
        if delta > 0:
            place(st, symbol, "buy", notional=delta)
        elif qty > 0:
            place(st, symbol, "sell", qty=min(qty, abs(delta) / mark))
    save_state(st)


def main():
    st = load_state()
    log(f"bot v2 start commit8={COMMIT8} seq={st['seq']} universe={UNIVERSE} gross={GROSS}")
    while True:
        try:
            cycle(st)
        except Exception as e:
            log(f"cycle error: {type(e).__name__}: {e}")
        if os.environ.get("ONCE") == "1":
            break
        time.sleep(POLL)


if __name__ == "__main__":
    sys.exit(main())
