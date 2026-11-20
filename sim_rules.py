"""Advice + two simulated accounts (user vs Claude) for the dashboard. Pure local simulation, never a broker.

Claude's strategy (the best rule set validated so far; on Yageo it is CONDITIONAL / paper-only):
  entry : close > highest high of the prior 55 sessions (Donchian 55)      -> buy at the next session's open
  exit  : close < lowest low of the prior 20 sessions                      -> sell at the next session's open
  size  : risk 1% of account equity with the stop at the 20-day low, capped at 30% of equity per stock
  guard : no new buys while the account is at or below -15% from its starting equity
Costs (Taiwan): buy 0.1855% (fee 0.0855% + 0.1% slippage), sell 0.4855% (fee + 0.3% tax + slippage).
"""
import json
import time
import os
import math
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

TPE = timezone(timedelta(hours=8))
DATA = Path(__file__).resolve().parent / "data"
SIM = DATA / "sim_accounts.json"
BUY = 0.001855   # used only for the advice size estimate
LOCK = threading.Lock()


def jload(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def jsave(p, obj):
    """Write to a temp file then swap it in, so a crash mid-write can never leave a half-written account file."""
    p = Path(p)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    for i in range(5):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:          # Windows: a reader may hold the file for a moment
            time.sleep(0.1 * (i + 1))
    os.replace(tmp, p)


def now_tpe():
    return datetime.now(TPE)


def market_open(t=None):
    t = t or now_tpe()
    return t.weekday() < 5 and (t.hour, t.minute) >= (9, 0) and (t.hour, t.minute) < (13, 30)


def after_close(t=None):
    t = t or now_tpe()
    return t.weekday() < 5 and (t.hour, t.minute) >= (13, 35)


# ----------------------------------------------------------------- indicators from daily bars
def levels_from_bars(bars):
    """bars: list of {time, open, high, low, close}, oldest first, last may be today's partial bar."""
    if len(bars) < 22:
        return {}
    prior = bars[:-1]
    hi55 = max(b["high"] for b in prior[-55:]) if len(prior) >= 55 else None
    lo20 = min(b["low"] for b in prior[-20:])
    closes = [b["close"] for b in bars]
    sma200 = sum(closes[-200:]) / 200 if len(closes) >= 200 else None
    e = None
    for c in closes:
        e = c if e is None else e + (c - e) * 2 / 21
    return {"hi55": hi55, "lo20": lo20, "sma200": sma200, "ema20": e}


# ----------------------------------------------------------------- advice per watchlist stock
def advise(w, q, bars, settings, equity_total, tail=None):
    out = []
    if not q or not q.get("last"):
        return {"summary": "等待報價", "items": out}
    last = q["last"]
    lv = levels_from_bars(bars)
    shares, cost = w.get("shares") or 0, w.get("cost")
    tgt, mlp = w.get("target"), w.get("max_loss_pct")
    stop = cost * (1 - mlp / 100) if cost and mlp else None
    pos_val = shares * last
    if cost and shares:
        pnl = (last / cost - 1) * 100
        out.append(("info", f"持股 {shares} 股，成本 {cost:g}，未實現 {pnl:+.1f}%（{shares * (last - cost):+,.0f} 元）"))
    if stop and last <= stop:
        out.append(("crit", f"已達你設定的最大虧損 {mlp:g}%（{stop:.1f}）：依你的規則應考慮出場。最終由你決定。"))
    elif tgt and last >= tgt:
        out.append(("good", f"已達你的目標價 {tgt:g}：依你的規則可以賣出。最終由你決定。"))
    else:
        parts = []
        if tgt:
            parts.append(f"距目標 {tgt:g} 還要 {(tgt / last - 1) * 100:+.1f}%")
        if stop:
            parts.append(f"距停損 {stop:.1f} 還有 {(stop / last - 1) * 100:+.1f}%")
        elif cost:
            parts.append("尚未設定最大虧損：建議設定，系統才能幫你提醒")
        out.append(("info", "；".join(parts) or "持有中"))
    hi55, lo20, sma = lv.get("hi55"), lv.get("lo20"), lv.get("sma200")
    if hi55 and last > hi55:
        trend = "up"
        risk_amt = equity_total * 0.01
        per = max(last - lo20, last * 0.02)
        n = int(risk_amt / per)
        cap = int(max(0, equity_total * 0.30 - pos_val) / last)
        n = max(0, min(n, cap, int(settings.get("cash_available", 0) / (last * (1 + BUY)))))
        out.append(("good", f"趨勢突破：收盤站上 55 日高點 {hi55:.1f}。Claude 策略會進場，建議最多 {n} 股（停損放 20 日低點 {lo20:.1f}，每筆風險 1%，單一股票 ≤ 30%）"))
    elif lo20 and last < lo20:
        trend = "down"
        l1, l2, l3 = (round(last * k * 2) / 2 for k in (0.97, 0.91, 0.85))
        out.append(("warn", f"下跌趨勢：跌破 20 日低點 {lo20:.1f}。Claude 策略不加碼、空手等待。"
                            f"若你仍要加碼，歷史上分批低接比一次買進好：{l1:g}／{l2:g}／{l3:g}"))
    else:
        trend = "range"
        txt = f"盤整：等收盤突破 55 日高點 {hi55:.1f}" if hi55 else "盤整"
        if sma:
            txt += f"，或站回 200 日均線 {sma:.1f}"
        out.append(("info", txt + " 再考慮加碼。"))
    share = pos_val / equity_total * 100 if equity_total else 0
    if share > 30:
        out.append(("warn", f"此檔占你總資金 {share:.0f}%，超過建議上限 30%：系統建議不再加碼"))
    if tail is not None:
        lvl = "crit" if tail >= 0.5 else "warn" if tail >= 0.2 else "info"
        out.append((lvl, f"大跌警報：今天盤中比昨收跌 ≥ 6% 的機率 {tail * 100:.0f}%（一般日子約 5%）"))
    summary = {"up": "可依風控加碼", "down": "不加碼／等待", "range": "觀望"}[trend]
    if stop and last <= stop:
        summary = "達最大虧損"
    elif tgt and last >= tgt:
        summary = "達目標價"
    return {"summary": summary, "trend": trend, "stop": stop, "levels": lv,
            "items": [{"level": a, "text": b} for a, b in out]}


# ----------------------------------------------------------------- simulated accounts
# Taiwan cash-equity cost model (rates as of 2026; editable in settings):
#   commission  : 0.1425% of the amount, buy and sell, rounded down, at least the broker minimum
#                 fee_mode "rebate": the full 0.1425% is charged at the fill and the discount is refunded
#                 the next month on rebate_day (most brokers); "instant": the discounted fee is charged at once
#   transaction tax (sell only, rounded down): stocks 0.3%; ETFs (codes 00xx) 0.1%; bond ETFs (00xxxB) 0%;
#                 day trade (sell of shares bought the same day) of stocks 0.15%
#   tick sizes and the +-10% price limits are enforced on limit orders, as the exchange does
#   market orders fill at the best ask (buy) / best bid (sell) plus optional extra slippage %
FEE_DEFAULT = {"fee_rate": 0.001425, "fee_discount": 0.6, "min_fee": 1, "min_fee_board": 20,
               "fee_mode": "rebate", "rebate_day": 10, "slippage_pct": 0.0}


def fees(settings):
    f = dict(FEE_DEFAULT)
    f.update({k: settings[k] for k in FEE_DEFAULT if k in settings and settings[k] is not None})
    return f


def commission(amount, shares, f):
    """Returns (charged at the fill, true cost after any rebate)."""
    mn = f["min_fee_board"] if shares >= 1000 else f["min_fee"]
    net = max(mn, math.floor(amount * f["fee_rate"] * f["fee_discount"]))
    full = max(mn, math.floor(amount * f["fee_rate"]))
    return (full if f.get("fee_mode") == "rebate" else net), net


def is_etf(code):
    return code.startswith("00")


def tax_rate(code, day_trade=False):
    if is_etf(code):
        return 0.0 if code.upper().endswith("B") else 0.001
    return 0.0015 if day_trade else 0.003


def tax(amount, code, shares=0, dt_shares=0):
    """Sell tax; dt_shares of the sale are a same-day round trip (day-trade rate)."""
    if shares and dt_shares:
        px = amount / shares
        return math.floor(px * dt_shares * tax_rate(code, True)) + math.floor(px * (shares - dt_shares) * tax_rate(code))
    return math.floor(amount * tax_rate(code))


def tick_size(price, code=""):
    if is_etf(code):
        return 0.01 if price < 50 else 0.05
    for lim, t in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < lim:
            return t
    return 5.0


def on_tick(price, code):
    t = tick_size(price, code)
    return abs(round(price / t) * t - price) < 1e-6


def blank(capital):
    return {"capital": capital, "cash": capital, "positions": {}, "orders": [], "fills": [], "history": [],
            "start_equity": capital, "realized": 0.0, "fees_paid": 0.0, "adjustments": [],
            "started": now_tpe().strftime("%Y-%m-%d %H:%M")}


def load_sim():
    return jload(SIM, None)


def reset(capital_user, capital_claude, include_holdings, watchlist, quotes):
    s = {"user": blank(capital_user), "claude": blank(capital_claude), "last_signal_day": ""}
    if include_holdings:
        for w in watchlist:
            sh, cost = int(w.get("shares") or 0), w.get("cost")
            if sh and cost:
                s["user"]["positions"][w["code"]] = {"shares": sh, "cost": cost}
                s["user"]["cash"] -= sh * cost
    for k in ("user", "claude"):
        s[k]["start_equity"] = equity(s[k], quotes)
    jsave(SIM, s)
    return s


def pending_rebate(a):
    return sum(r["amount"] for r in a.get("rebates", []) if not r.get("paid"))


def equity(a, quotes):
    v = a["cash"] + pending_rebate(a)
    for c, p in a["positions"].items():
        v += p["shares"] * ((quotes.get(c) or {}).get("last") or p["cost"])
    return v


def reserved(a):
    """Cash held for open buy orders (limit price, or last-known price for market orders) incl. commission."""
    return sum(o.get("reserve", 0) for o in a["orders"] if o["status"] == "open" and o["side"] == "buy")


def held_for_sale(a, code):
    return sum(int(o["shares"]) for o in a["orders"] if o["status"] == "open" and o["side"] == "sell" and o["code"] == code)


# ---------------------------------------------------------------- market microstructure
# Board lots (multiples of 1,000 shares) trade continuously against the 5-level book: a marketable order walks the
# book level by level (volume-limited, partial fills), the unfilled rest of a limit order rests in the queue.
# A resting limit order waits behind the volume that was already queued at its price when it arrived; it fills
# only as traded volume at or through its price eats that queue. Intraday odd lots (< 1,000 shares) are matched in
# a call auction once a minute; no free odd-lot feed exists, so the board-lot book is used as the price reference.
def business_days_after(day, n):
    """T+n settlement date: skips weekends and TWSE holidays (days marked settlement-only still count)."""
    try:
        import market
        ok = market.is_settlement_day
    except Exception:
        ok = lambda s: datetime.strptime(s, "%Y-%m-%d").weekday() < 5  # noqa: E731
    d = datetime.strptime(day, "%Y-%m-%d")
    while n:
        d += timedelta(days=1)
        if ok(d.strftime("%Y-%m-%d")):
            n -= 1
    return d.strftime("%Y-%m-%d")


def book_levels(q, side):
    """Levels a buyer takes (asks) or a seller hits (bids): [(price, shares)]."""
    lv = q.get("asks") if side == "buy" else q.get("bids")
    return [(p, (v or 0) * 1000) for p, v in (lv or []) if p]


def walk_book(q, side, shares, limit=None, slip=0.0):
    """Fill against the book up to `shares` (and up to `limit`). Returns [(price, shares)]."""
    out, left = [], shares
    for px, vol in book_levels(q, side):
        if limit is not None and ((side == "buy" and px > limit + 1e-9) or (side == "sell" and px < limit - 1e-9)):
            break
        take = min(left, vol)
        if take > 0:
            adj = px * (1 + slip / 100) if side == "buy" else px * (1 - slip / 100)
            out.append((round(adj, 2), take))
            left -= take
        if left <= 0:
            break
    return out


def _today_buys(a):
    d = now_tpe().strftime("%Y-%m-%d")
    if a.get("day_buys", {}).get("day") != d:
        a["day_buys"] = {"day": d, "codes": {}}
    return a["day_buys"]["codes"]


def _rebate(a, amount):
    if amount > 0:
        a.setdefault("rebates", []).append({"month": now_tpe().strftime("%Y-%m"), "amount": amount, "paid": False})


def _fill(a, code, side, shares, price, why, t, f):
    amt = shares * price
    charged, net_fee = commission(amt, shares, f)
    if side == "buy":
        if amt + charged > a["cash"] + 1e-6:
            return None, f"資金不足：需要 {amt + charged:,.0f}，現金 {a['cash']:,.0f}"
        p = a["positions"].get(code, {"shares": 0, "cost": 0.0})
        p["cost"] = (p["cost"] * p["shares"] + amt + net_fee) / (p["shares"] + shares)
        p["shares"] += shares
        a["positions"][code] = p
        a["cash"] -= amt + charged
        _rebate(a, charged - net_fee)
        a["fees_paid"] = a.get("fees_paid", 0) + net_fee
        tb = _today_buys(a)
        tb[code] = tb.get(code, 0) + shares
        rec = {"time": t, "code": code, "side": "買進", "shares": shares, "price": price, "amount": round(amt),
               "fee": charged, "rebate": charged - net_fee, "tax": 0, "tax_kind": "", "net": -round(amt + charged), "why": why}
    else:
        p = a["positions"].get(code)
        if not p or p["shares"] < shares:
            return None, f"庫存不足：持有 {p['shares'] if p else 0} 股"
        tb = _today_buys(a)
        dt = min(shares, tb.get(code, 0))
        tb[code] = tb.get(code, 0) - dt
        tx = tax(amt, code, shares, dt)
        kind = ("債券ETF免稅" if tax_rate(code) == 0 else "ETF 0.1%" if is_etf(code) else
                ("當沖 0.15%" if dt == shares else f"當沖{dt}股0.15%＋0.3%" if dt else "0.3%"))
        cash_in = amt - charged - tx
        pnl = amt - net_fee - tx - shares * p["cost"]
        p["shares"] -= shares
        if p["shares"] <= 0:
            a["positions"].pop(code)
        a["cash"] += cash_in
        _rebate(a, charged - net_fee)
        a["realized"] = a.get("realized", 0) + pnl
        a["fees_paid"] = a.get("fees_paid", 0) + net_fee + tx
        rec = {"time": t, "code": code, "side": "賣出", "shares": shares, "price": price, "amount": round(amt),
               "fee": charged, "rebate": charged - net_fee, "tax": tx, "tax_kind": kind, "net": round(cash_in),
               "pnl": round(pnl), "why": why}
    rec["settle"] = business_days_after(now_tpe().strftime("%Y-%m-%d"), 2)
    a.setdefault("settlements", []).append({"date": rec["settle"], "code": code, "side": rec["side"], "amount": rec["net"]})
    a["fills"].insert(0, rec)
    return rec, None


def quote_fill_price(q, side, f):
    """Marketable price: best ask for a buy, best bid for a sell, plus optional extra slippage."""
    if side == "buy":
        px = (q.get("asks") or [[None]])[0][0] or q.get("last")
        return px * (1 + f["slippage_pct"] / 100) if px else None
    px = (q.get("bids") or [[None]])[0][0] or q.get("last")
    return px * (1 - f["slippage_pct"] / 100) if px else None


def estimate(code, side, shares, typ, limit, quotes, settings):
    """Pre-trade preview shown in the order form."""
    f = fees(settings)
    q = quotes.get(code) or {}
    px = float(limit) if typ == "limit" and limit else quote_fill_price(q, side, f)
    if not px:
        return {"ok": False, "msg": "沒有報價"}
    amt = shares * px
    charged, net_fee = commission(amt, shares, f)
    dt = 0
    if side == "sell":
        s = load_sim()
        if s:
            dt = min(shares, _today_buys(s["user"]).get(code, 0))
    tx = tax(amt, code, shares, dt) if side == "sell" else 0
    warn = []
    if typ == "limit" and limit:
        if not on_tick(float(limit), code):
            warn.append(f"價格不符升降單位（{tick_size(float(limit), code):g} 元一跳）")
        if q.get("limit_up") and float(limit) > q["limit_up"] + 1e-9:
            warn.append(f"超過漲停 {q['limit_up']:g}")
        if q.get("limit_down") and float(limit) < q["limit_down"] - 1e-9:
            warn.append(f"低於跌停 {q['limit_down']:g}")
    return {"ok": True, "price": round(px, 2), "amount": round(amt), "fee": charged, "rebate": charged - net_fee,
            "tax": tx, "tax_rate": tax_rate(code, dt == shares and dt > 0) if side == "sell" else 0, "day_trade_shares": dt,
            "fee_mode": f.get("fee_mode"), "warn": warn,
            "total": round(amt + charged) if side == "buy" else round(amt - charged - tx)}


def place_user_order(o, quotes, settings):
    """o: {code, side, shares, type: market|limit, limit}. Validates cash / holdings, reserves cash."""
    with LOCK:
        s = load_sim()
        if not s:
            return {"ok": False, "msg": "請先設定模擬資金"}
        a, f, t = s["user"], fees(settings), now_tpe()
        sh = int(o["shares"])
        if sh <= 0:
            return {"ok": False, "msg": "股數要大於 0"}
        est = estimate(o["code"], o["side"], sh, o["type"], o.get("limit"), quotes, settings)
        if not est["ok"]:
            return est
        if est["warn"]:
            return {"ok": False, "msg": "委託被拒（交易所規則）：" + "；".join(est["warn"])}
        first = t if (t.hour, t.minute) < (13, 30) else t + timedelta(days=1)
        o = {**o, "shares": sh, "id": f"o{int(datetime.now().timestamp() * 1000)}", "day": first.strftime("%Y-%m-%d"),
             "fill_from": first.strftime("%Y-%m-%d"), "status": "open", "placed": t.strftime("%m/%d %H:%M:%S"), "by": "user"}
        avail = a["cash"] - reserved(a)
        if o["side"] == "buy":
            need = est["total"] * (1.02 if o["type"] == "market" else 1)   # market: 2% buffer for the price moving
            if need > avail:
                o.update(status="rejected", reason=f"可用資金不足：需要約 {need:,.0f}，可用 {avail:,.0f}")
                a["orders"].insert(0, o)
                jsave(SIM, s)
                return {"ok": False, "msg": o["reason"]}
            o["reserve"] = need
        else:
            have = (a["positions"].get(o["code"]) or {}).get("shares", 0) - held_for_sale(a, o["code"])
            if sh > have:
                o.update(status="rejected", reason=f"可賣庫存不足：可賣 {have} 股")
                a["orders"].insert(0, o)
                jsave(SIM, s)
                return {"ok": False, "msg": o["reason"]}
        if o["type"] == "limit":
            q0 = quotes.get(o["code"]) or {}
            same = [v for p_, v in (q0.get("bids") if o["side"] == "buy" else q0.get("asks")) or [] if p_ is not None and abs(p_ - float(o["limit"])) < 1e-9]
            o["queue_ahead"] = (same[0] or 0) * 1000 if same else 0
            o["seen_vol"] = (q0.get("vol_lots") or 0) * 1000
        a["orders"].insert(0, o)
        msg = "委託成功（等待成交）" + (f"，前面排隊約 {o['queue_ahead'] // 1000:,.0f} 張" if o.get("queue_ahead") else "")
        if market_open(t):
            msg = _try_fill(a, o, quotes.get(o["code"]) or {}, f, t.strftime("%m/%d %H:%M:%S")) or msg
        jsave(SIM, s)
        return {"ok": True, "msg": msg}


def _try_fill(a, o, q, f, stamp):
    """Volume-aware fill. Board lots walk the book; odd lots match once a minute; resting orders queue."""
    left = int(o["shares"]) - int(o.get("filled", 0))
    if left <= 0:
        return None
    odd = left % 1000 != 0 and int(o["shares"]) < 1000
    minute = now_tpe().strftime("%H:%M")
    if odd and o.get("last_auction") == minute:
        return None                                   # odd lots: one call auction per minute
    if odd:
        o["last_auction"] = minute
    lim = None if o["type"] == "market" else float(o["limit"])
    side = o["side"]
    fills = []
    if odd:
        px = quote_fill_price(q, side, f)
        if px and (lim is None or (side == "buy" and px <= lim + 1e-9) or (side == "sell" and px >= lim - 1e-9)):
            fills = [(round(px if lim is None else (min(lim, px) if side == "buy" else max(lim, px)), 2), left)]
    else:
        fills = walk_book(q, side, left, lim, f["slippage_pct"])
        if not fills and lim is not None and q.get("last") is not None:
            # resting order: traded volume at/through our price eats the queue ahead of us
            vol = (q.get("vol_lots") or 0) * 1000
            prev_vol = o.get("seen_vol", vol)
            o["seen_vol"] = vol
            at_or_through = (q["last"] <= lim + 1e-9) if side == "buy" else (q["last"] >= lim - 1e-9)
            if at_or_through and vol > prev_vol:
                o["queue_ahead"] = o.get("queue_ahead", 0) - (vol - prev_vol)
                if o["queue_ahead"] < 0:
                    fills = [(lim, min(left, -o["queue_ahead"]))]
                    o["queue_ahead"] = 0
    if not fills:
        if o["type"] == "market" and not odd:
            o.update(status="cancelled", reason="市價單：五檔內無量可成交，剩餘取消")
            return "市價單無量可成交，已取消"
        return None
    default_why = "你的市價單" if o["type"] == "market" else "你的限價單"
    msgs = []
    for px, n in fills:
        rec, err = _fill(a, o["code"], side, int(n), px, o.get("why") or default_why, stamp, f)
        if not rec:
            o.update(status="rejected", reason=err)
            return "失敗：" + err
        o["filled"] = int(o.get("filled", 0)) + int(n)
        o["fee"] = o.get("fee", 0) + rec["fee"]
        o["tax"] = o.get("tax", 0) + rec["tax"]
        o["net"] = o.get("net", 0) + rec["net"]
        o["rebate"] = o.get("rebate", 0) + rec.get("rebate", 0)
        o["tax_kind"] = rec.get("tax_kind", "")
        o["fill_value"] = o.get("fill_value", 0) + px * n
        msgs.append(f"{int(n)} 股 @ {px}")
    o["fill_price"] = round(o["fill_value"] / o["filled"], 2)
    o["fill_time"] = stamp
    done = o["filled"] >= int(o["shares"])
    if done:
        o["status"] = "filled"
        if o["side"] == "buy":
            o["reserve"] = 0
    elif o["type"] == "market":
        o.update(status="filled", reason=f"部分成交 {o['filled']}/{o['shares']} 股，剩餘因五檔無量取消")
    else:
        o["status"] = "open"
        o["reason"] = f"部分成交 {o['filled']}/{o['shares']} 股，其餘繼續排隊"
        o["reserve"] = o.get("reserve", 0) * (int(o["shares"]) - o["filled"]) / int(o["shares"])
    side_txt = "買進" if side == "buy" else "賣出"
    return f"{'成交' if done else '部分成交'}：{side_txt} " + "、".join(msgs) + f"，手續費 {o['fee']}" + (f"、證交稅 {o['tax']}" if o.get("tax") else "")


def cancel_order(account, oid):
    with LOCK:
        s = load_sim()
        for o in s[account]["orders"]:
            if o["id"] == oid and o["status"] == "open":
                o["status"] = "cancelled"
        jsave(SIM, s)


def adjust_holding(code, shares, cost, quotes):
    """Sync the user account with a real-world holding typed in the watchlist (counted as a deposit/withdrawal
    at the current price so the performance number is not distorted)."""
    with LOCK:
        s = load_sim()
        if not s:
            return
        a = s["user"]
        last = (quotes.get(code) or {}).get("last") or cost or 0
        old = a["positions"].get(code, {"shares": 0})
        a["start_equity"] += (shares - old["shares"]) * last
        if shares > 0:
            a["positions"][code] = {"shares": shares, "cost": cost}
        else:
            a["positions"].pop(code, None)
        a.setdefault("adjustments", []).append({"time": now_tpe().strftime("%m/%d %H:%M"), "code": code, "shares": shares, "cost": cost})
        jsave(SIM, s)


def set_cash(amount):
    with LOCK:
        s = load_sim()
        if not s:
            return
        a = s["user"]
        a["start_equity"] += amount - a["cash"]
        a["cash"] = amount
        a.setdefault("adjustments", []).append({"time": now_tpe().strftime("%m/%d %H:%M"), "cash": amount})
        jsave(SIM, s)


def process(quotes, bars_by_code, watchlist, settings, market_bars=None, market_day=None):
    """Every ~30 s: fill open orders against live quotes, apply authorized rules, Claude's daily signals."""
    with LOCK:
        s = load_sim()
        if not s:
            return
        f, t = fees(settings), now_tpe()
        day, stamp = t.strftime("%Y-%m-%d"), t.strftime("%m/%d %H:%M:%S")
        month = t.strftime("%Y-%m")
        # claude_cloud: Claude's account is traded by GitHub Actions (cloud/claude_account.py); the PC only shows a copy
        ACC = ("user",) if settings.get("claude_cloud") else ("user", "claude")
        for k in ACC:
            for r in s[k].get("rebates", []):
                if not r["paid"] and r["month"] < month and t.day >= int(f.get("rebate_day", 10)):
                    s[k]["cash"] += r["amount"]
                    r.update(paid=True, paid_on=day)
        if market_open(t):
            for k in ACC:
                a = s[k]
                for o in a["orders"]:
                    if o["status"] != "open" or o.get("fill_from", o["day"]) > day:
                        continue
                    q = quotes.get(o["code"]) or {}
                    if o.get("by") == "claude" and o["type"] == "market":
                        if not q.get("open"):
                            continue
                        adj = 1 + f["slippage_pct"] / 100 if o["side"] == "buy" else 1 - f["slippage_pct"] / 100
                        rec, err = _fill(a, o["code"], o["side"], int(o["shares"]), round(q["open"] * adj, 2), o.get("why"), stamp, f)
                        if rec:
                            o.update(status="filled", fill_price=rec["price"], fill_time=stamp, fee=rec["fee"], tax=rec["tax"])
                        else:
                            o.update(status="rejected", reason=err)
                    else:
                        _try_fill(a, o, q, f, stamp)
            if settings.get("authorize_claude"):
                for w in watchlist:
                    q, p = quotes.get(w["code"]) or {}, s["user"]["positions"].get(w["code"])
                    if not p or not q.get("last"):
                        continue
                    stop = w["cost"] * (1 - w["max_loss_pct"] / 100) if w.get("cost") and w.get("max_loss_pct") else None
                    why = "授權：達目標價" if w.get("target") and q["last"] >= w["target"] else "授權：達最大虧損" if stop and q["last"] <= stop else None
                    if why:
                        _fill(s["user"], w["code"], "sell", p["shares"], round(quote_fill_price(q, "sell", f), 2), why, stamp, f)
        for k in ACC:
            for o in s[k]["orders"]:
                if o["status"] == "open" and o["type"] == "limit" and o.get("fill_from", o["day"]) < day and not o.get("gtc"):
                    o.update(status="expired", reason="當日有效（ROD）未成交")
        mode = settings.get("claude_universe", "watchlist")
        ready = mode != "market" or (market_bars is not None and market_day == day)
        if after_close(t) and s.get("last_signal_day") != day and ready:
            nxt = (t + timedelta(days=1)).strftime("%Y-%m-%d")
            for k in [x for x in ACC if x == "claude"] + (["user"] if settings.get("authorize_claude") else []):
                a = s[k]
                eq = equity(a, quotes)
                dd = eq / a["start_equity"] - 1
                if k == "claude" and mode == "market":
                    claude_s2(a, market_bars, day, nxt, eq, dd, settings)
                    continue
                if False:
                    src = market_bars
                    liquid = [c for c, b in src.items() if len(b) >= 56 and b[-1]["time"] == day
                              and sum(x.get("value", 0) for x in b[-20:]) / 20 >= settings.get("min_value", 50e6)]
                    codes = sorted(set(liquid) | set(a["positions"]),
                                   key=lambda c: -sum(x.get("value", 0) for x in src.get(c, [])[-20:]))
                else:
                    src = bars_by_code
                    codes = [w["code"] for w in watchlist]
                open_names = len(a["positions"]) + sum(1 for o in a["orders"] if o["status"] == "open" and o["side"] == "buy")
                for code in codes:
                    bars, q = src.get(code) or [], quotes.get(code) or {}
                    lv = levels_from_bars(bars)
                    last = bars[-1]["close"] if bars and bars[-1]["time"] == day else q.get("last")
                    if not lv.get("hi55") or not last:
                        continue
                    held = a["positions"].get(code)
                    if k == "claude" and (mode != "market" or held or last > lv["hi55"]):
                        a.setdefault("journal", []).insert(0, {"day": day, "code": code, "close": last,
                                                               **decision_text(last, lv, held, dd)})
                        del a["journal"][300:]
                    if not held and last > lv["hi55"] and dd > -0.15:
                        if mode == "market" and k == "claude" and open_names >= settings.get("max_positions", 5):
                            continue
                        per = max(last - lv["lo20"], last * 0.02)
                        n = min(int(eq * 0.01 / per), int(eq * 0.30 / last), int((a["cash"] - reserved(a)) / (last * 1.02)))
                        if n > 0:
                            open_names += 1
                            a["orders"].insert(0, {"id": f"c{day}{code}", "code": code, "side": "buy", "shares": n,
                                                   "type": "market", "day": day, "fill_from": nxt, "status": "open", "by": "claude",
                                                   "reserve": n * last * 1.02, "placed": "收盤後",
                                                   "why": f"55 日突破（收 {last:g} > {lv['hi55']:.1f}）"})
                    elif held and last < lv["lo20"] and k == "claude":
                        a["orders"].insert(0, {"id": f"c{day}{code}x", "code": code, "side": "sell", "shares": held["shares"],
                                               "type": "market", "day": day, "fill_from": nxt, "status": "open", "by": "claude",
                                               "placed": "收盤後", "why": f"跌破 20 日低點（收 {last:g} < {lv['lo20']:.1f}）"})
            for k in ACC:
                a = s[k]
                a["history"] = [h for h in a["history"] if h["day"] != day] + [{"day": day, "equity": round(equity(a, quotes))}]
            s["last_signal_day"] = day
        jsave(SIM, s)


def summary(a, quotes, settings=None):
    f = fees(settings or {})
    eq = equity(a, quotes)
    hist = [h["equity"] for h in a["history"]] + [eq]
    peak, mdd = a["start_equity"], 0.0
    for v in hist:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    sells = [x for x in a["fills"] if x["side"] == "賣出" and "pnl" in x]
    pos = []
    for c, p in a["positions"].items():
        last = (quotes.get(c) or {}).get("last") or p["cost"]
        mv = p["shares"] * last
        exit_cost = commission(mv, p["shares"], f)[1] + tax(mv, c)
        basis = p["shares"] * p["cost"]
        pos.append({"code": c, "shares": p["shares"], "cost": p["cost"], "last": last, "value": round(mv),
                    "unrealized": round(mv - exit_cost - basis),
                    "unrealized_pct": ((mv - exit_cost) / basis - 1) * 100 if basis else None})
    res = reserved(a)
    return {"equity": round(eq), "start": round(a["start_equity"]), "capital": a.get("capital"),
            "ret_pct": (eq / a["start_equity"] - 1) * 100, "mdd_pct": mdd * 100, "cash": round(a["cash"]),
            "reserved": round(res), "available": round(a["cash"] - res), "realized": round(a.get("realized", 0)),
            "rebate_pending": round(pending_rebate(a)), "fee_mode": f.get("fee_mode"),
            "settlements": [x for x in a.get("settlements", []) if x["date"] >= now_tpe().strftime("%Y-%m-%d")][-20:],
            "journal": a.get("journal", [])[:40],
            "fees_paid": round(a.get("fees_paid", 0)), "trades": len(a["fills"]),
            "win_pct": (sum(x["pnl"] > 0 for x in sells) / len(sells) * 100) if sells else None,
            "positions": pos, "orders": a["orders"][:30], "fills": a["fills"][:30], "history": a["history"][-120:],
            "started": a.get("started")}



# ---------------------------------------------------------------- Claude's reasoning, in plain words
STRATEGY = {
    "name": "Donchian 55/20 順勢＋固定風險部位",
    "rules": [
        "進場：收盤價高於過去 55 個交易日的最高價（創近 3 個月新高）→ 隔天開盤買進",
        "出場：收盤價低於過去 20 個交易日的最低價（跌破近 1 個月低點）→ 隔天開盤賣出",
        "部位：停損距離（現價到 20 日低點）乘上股數，等於帳戶的 1%；單一股票最多占帳戶 30%",
        "保險絲：帳戶從起點虧到 −15% 時，停止所有新買進",
    ],
    "why": [
        "只在「價格已經證明往上」時進場，不猜底部。國巨這類景氣循環股常一路跌很久，猜底會一直接刀",
        "跌破一個月低點就走，讓每筆虧損有上限；大漲時一路抱著，讓獲利自己跑",
        "每筆只冒帳戶 1% 的風險：連錯 10 次也只少約 10%，不會一次重傷",
        "不預測漲跌，只照規則反應，所以決策可以事先寫好、事後檢查",
    ],
    "evidence": [
        {"period": "2012–2026（有投信資料的期間）", "strategy": "年化 42.1%，Sharpe 1.24，最大回撤 −38%", "hold": "年化 38.4%，Sharpe 0.94，最大回撤 −77%"},
        {"period": "2001–2026 全期", "strategy": "年化 20.4%，Sharpe 0.78，最大回撤 −62%", "hold": "年化 15.4%，Sharpe 0.54，最大回撤 −89%"},
        {"period": "2001–2016", "strategy": "Sharpe 0.21（幾乎沒優勢）", "hold": "Sharpe 0.23"},
    ],
    "caveats": [
        "在國巨上只算「有條件通過」：好的表現集中在 2012 年後，63 組參數的過擬合機率（PBO）71%",
        "趨勢策略勝率通常不到一半，靠少數大波段賺錢；盤整時會被來回停損",
        "需要模擬交易累積 25 筆以上的真實紀錄，才能判斷是否真的有效",
    ],
}


def s2_levels(bars):
    """S2 inputs from daily bars (oldest first; the last bar is the signal day)."""
    if len(bars) < 61:
        return None
    prior = bars[:-1]
    trs = []
    for i in range(len(bars) - 20, len(bars)):
        b, pc = bars[i], bars[i - 1]["close"]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    jumps = any(abs(bars[i]["close"] / bars[i - 1]["close"] - 1) > 0.105 for i in range(len(bars) - 60, len(bars)) if bars[i - 1]["close"])
    return {"hi55": max(b["high"] for b in prior[-55:]), "lo20": min(b["low"] for b in prior[-20:]), "atr20": sum(trs) / 20,
            "avg_value": sum(b.get("value", 0) for b in bars[-20:]) / 20, "jump": jumps}


def market_filter(src, day):
    b = [x for x in src.get("0050", []) if x["time"] <= day]
    if len(b) < 200:
        return None, None, None
    sma = sum(x["close"] for x in b[-200:]) / 200
    return b[-1]["close"] > sma, b[-1]["close"], sma


def claude_s2(a, src, day, nxt, eq, dd, settings):
    """S2 大盤過濾突破 on the whole market (see STRATEGY)."""
    meta = a.setdefault("s2_meta", {})
    on, m_last, m_sma = market_filter(src, day)
    a.setdefault("journal", [])
    note = (f"大盤濾網：0050 收 {m_last:g}，200 日均線 {m_sma:.1f} → {'開（可以買）' if on else '關（不買新股票）'}"
            if on is not None else "大盤濾網：0050 歷史不足 200 天，暫不買進")
    a["journal"].insert(0, {"day": day, "code": "大盤", "close": m_last, "decision": "可進場" if on else "不進場", "why": note})
    # exits for every position
    for code, p in list(a["positions"].items()):
        bars = [x for x in src.get(code, []) if x["time"] <= day]
        if not bars or bars[-1]["time"] != day:
            continue
        lv = s2_levels(bars) or {}
        m = meta.setdefault(code, {"entry": day, "stop": p["cost"] - 2 * (lv.get("atr20") or p["cost"] * 0.03)})
        held = sum(1 for x in bars if x["time"] > m["entry"])
        last = bars[-1]["close"]
        why = None
        if lv.get("lo20") and last < lv["lo20"]:
            why = f"跌破 20 日低點（收 {last:g} < {lv['lo20']:.1f}）"
        elif last < m["stop"]:
            why = f"觸及 2 倍 ATR 停損（收 {last:g} < {m['stop']:.1f}）"
        elif held >= 60:
            why = f"持有滿 60 個交易日（約 3 個月），時間到出場"
        if why and not any(o["status"] == "open" and o["code"] == code and o["side"] == "sell" for o in a["orders"]):
            a["orders"].insert(0, {"id": f"c{day}{code}x", "code": code, "side": "sell", "shares": p["shares"], "type": "market",
                                   "day": day, "fill_from": nxt, "status": "open", "by": "claude", "placed": "收盤後", "why": why})
            a["journal"].insert(0, {"day": day, "code": code, "close": last, "decision": "賣出（隔天開盤）", "why": why})
        elif not why:
            a["journal"].insert(0, {"day": day, "code": code, "close": last, "decision": "續抱",
                                    "why": f"第 {held} 天；出場線：20 日低 {lv.get('lo20', 0):.1f}、停損 {m['stop']:.1f}、或滿 60 天"})
    for code in list(meta):
        if code not in a["positions"] and not any(o["status"] == "open" and o["code"] == code for o in a["orders"]):
            del meta[code]
    if not on or dd <= -0.15:
        if dd <= -0.15:
            a["journal"].insert(0, {"day": day, "code": "帳戶", "close": None, "decision": "不買（保險絲）", "why": f"帳戶已虧 {dd * 100:.1f}%"})
        del a["journal"][300:]
        return
    maxp = int(settings.get("max_positions", 5))
    busy = set(a["positions"]) | {o["code"] for o in a["orders"] if o["status"] == "open"}
    slots = maxp - len(set(a["positions"]) | {o["code"] for o in a["orders"] if o["status"] == "open" and o["side"] == "buy"})
    cands = []
    for code, b in src.items():
        if code in busy or not b or b[-1]["time"] != day:
            continue
        lv = s2_levels(b)
        if not lv or lv["jump"] or lv["avg_value"] < settings.get("min_value", 50e6):
            continue
        if b[-1]["close"] > lv["hi55"]:
            cands.append((lv["avg_value"], code, b[-1]["close"], lv))
    cands.sort(reverse=True)
    avail = a["cash"] - reserved(a)
    for _, code, last, lv in cands[:max(0, slots)]:
        n = int(min(eq * 0.20, avail) / (last * 1.02))
        if n <= 0:
            break
        avail -= n * last * 1.02
        why = f"突破 55 日高點（收 {last:g} > {lv['hi55']:.1f}），大盤濾網開；停損約 {last - 2 * lv['atr20']:.1f}"
        a["orders"].insert(0, {"id": f"c{day}{code}", "code": code, "side": "buy", "shares": n, "type": "market", "day": day,
                               "fill_from": nxt, "status": "open", "by": "claude", "reserve": n * last * 1.02, "placed": "收盤後", "why": why})
        a["journal"].insert(0, {"day": day, "code": code, "close": last, "decision": "買進（隔天開盤）", "why": why})
    if len(cands) > max(0, slots):
        a["journal"].insert(0, {"day": day, "code": "掃描", "close": None, "decision": "略過",
                                "why": f"今天共 {len(cands)} 檔突破，持股上限 {maxp} 檔，只買成交額最大的 {max(0, slots)} 檔"})
    del a["journal"][300:]


STRATEGY_S2 = {
    "name": "S2 大盤過濾突破（全市場，持有 1～3 個月）",
    "rules": [
        "範圍：全部上市櫃股票與 ETF，20 日平均成交額至少 5,000 萬（可在設定調整）",
        "大盤濾網：0050 收盤在 200 日均線之上才買新股票；在下面就只管理持股、不新買",
        "進場：收盤價高於過去 55 個交易日最高價 → 隔天開盤買進；同一天太多檔時，挑成交額最大的",
        "部位：每檔約帳戶的 20%，最多同時 5 檔",
        "出場（任一條件成立，隔天開盤賣）：跌破 20 日低點；或跌破「買進價 − 2 倍 ATR」停損；或持有滿 60 個交易日",
        "保險絲：帳戶從起點虧到 −15% 時停止新買進",
    ],
    "why": [
        "大盤在長期均線下時，多數突破都是假突破；濾網讓策略在空頭時休息（2022 年空頭幾乎全部避開）",
        "2 倍 ATR 停損依每檔的波動大小設定：波動小的停得近，波動大的給比較多空間，比固定 % 合理",
        "最多 60 天強制出場，符合你 1～3 個月的持有習慣，資金不會卡在不動的股票",
        "只追已經證明轉強的股票，不猜底",
    ],
    "evidence": [
        {"period": "2022/9–2026/11 全市場 20 萬帳戶（5 年資料）", "strategy": "總報酬 +279%，年化 39%，Sharpe 1.13，最大回撤 −29%",
         "hold": "0050：+268%，年化 38%，Sharpe 1.43，最大回撤 −27%"},
        {"period": "逐年（策略 / 0050）", "strategy": "2023 +23%、2024 +36%、2025 +19%、2026 +91%", "hold": "2023 +28%、2024 +49%、2025 +37%、2026 +46%"},
        {"period": "每個訊號當一筆（4,400 筆）", "strategy": "勝率 27%，平均每筆 +2.45%（95% 區間 +1.6～+3.4%），獲利因子 1.41", "hold": "比同期間全市場平均每筆多 +1.27%"},
    ],
    "caveats": [
        "風險調整後沒有贏 0050；2023～2025 每年都輸 0050，主要靠 2026 年追上",
        "過擬合檢查 DSR 0.949，剛好低於 0.95 的門檻：可能有效，但還不能確定",
        "回測只含現在還上市的股票，結果偏樂觀；網站用的是未還原權息的價格，除息日可能誤觸停損",
        "這是模擬帳戶的前瞻測試：要累積幾個月、25 筆以上的真實紀錄才算數",
    ],
}


def decision_text(last, lv, held, dd):
    hi55, lo20 = lv.get("hi55"), lv.get("lo20")
    if held:
        if last < lo20:
            return {"decision": "賣出（隔天開盤）", "why": f"收盤 {last:g} 跌破 20 日低點 {lo20:.1f}：趨勢結束，照規則出場，把虧損鎖在預先設定的範圍"}
        return {"decision": "續抱", "why": f"收盤 {last:g} 仍在 20 日低點 {lo20:.1f} 之上：趨勢還在，讓獲利繼續跑（出場線跟著 20 日低點上移）"}
    if dd <= -0.15:
        return {"decision": "不買（保險絲）", "why": f"帳戶已虧 {dd * 100:.1f}%：達到 −15% 保險絲，暫停新買進"}
    if hi55 and last > hi55:
        return {"decision": "買進（隔天開盤）", "why": f"收盤 {last:g} 突破 55 日高點 {hi55:.1f}：價格證明了上升趨勢，以 1% 風險計算股數進場"}
    gap = (hi55 / last - 1) * 100 if hi55 else None
    trend = "下跌趨勢（低於 20 日低點）" if lo20 and last < lo20 else "盤整"
    return {"decision": "空手等待", "why": f"{trend}：收盤 {last:g}，要漲到 55 日高點 {hi55:.1f} 以上（還差 {gap:+.1f}%）才會進場。不猜底、不攤平"}


def strategy_view(watchlist, quotes, bars_by_code, s):
    out = {"strategy": STRATEGY, "stocks": []}
    for w in watchlist:
        q, bars = quotes.get(w["code"]) or {}, bars_by_code.get(w["code"]) or []
        lv = levels_from_bars(bars)
        if not q.get("last") or not lv.get("hi55"):
            continue
        c_pos = (s or {}).get("claude", {}).get("positions", {}).get(w["code"]) if s else None
        u_pos = (s or {}).get("user", {}).get("positions", {}).get(w["code"]) if s else None
        u_open = [o for o in (s or {}).get("user", {}).get("orders", []) if o["status"] == "open" and o["code"] == w["code"]] if s else []
        dd = 0.0
        if s:
            c = s["claude"]
            dd = equity(c, quotes) / c["start_equity"] - 1
        d = decision_text(q["last"], lv, c_pos, dd)
        # how far the entry trigger will drift down if the price just stays put
        highs = [b["high"] for b in bars[:-1]]
        future = [max(highs[-55 + k:]) if len(highs) >= 55 else None for k in (5, 10, 20, 40)]
        you = []
        if u_pos:
            you.append(f"持有 {u_pos['shares']} 股，平均成本 {u_pos['cost']:.1f}")
        for o in u_open:
            you.append(f"掛單：{'買' if o['side'] == 'buy' else '賣'} {o['shares']} 股 {'限價 ' + str(o['limit']) if o['type'] == 'limit' else '市價'}")
        if w.get("target"):
            you.append(f"目標價 {w['target']:g}")
        you.append(f"最大虧損 {w['max_loss_pct']:g}%" if w.get("max_loss_pct") else "未設最大虧損（不停損）")
        diff = []
        if u_pos and not c_pos:
            diff.append("你持有、Claude 空手：你在承擔下跌趨勢的風險，Claude 選擇等趨勢轉強，可能會錯過低點，但避開續跌")
        if any(o["side"] == "buy" for o in u_open) and not c_pos and q["last"] < (lv.get("hi55") or 0):
            diff.append("你在低接（逢低買），Claude 等突破（追強）：低接買得便宜但可能繼續跌；突破買得貴但方向已確認")
        if not w.get("max_loss_pct"):
            diff.append(f"你沒有停損；Claude 的停損是 20 日低點（目前 {lv['lo20']:.1f}）")
        out["stocks"].append({"code": w["code"], "name": w.get("name"), "last": q["last"], "levels": lv,
                              "claude_position": c_pos, "decision": d, "entry_trigger_if_flat": future,
                              "you": you, "differences": diff})
    return out
