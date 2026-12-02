"""Claude's simulated S3 account: monthly-revenue momentum (research/revenue_momentum.py, variant C).

Backtest 2022-01..2026-10 (costs and 0.3% tax included): 31.8% a year vs 12.0% for the average liquid stock and
x3.80 vs x2.81 for 0050; worst drop -23%. Most of the gain came in 2024-2026 and it lost to the market in 2023,
so this account exists to check it on new months before anyone trusts it. Pure simulation, no broker.

Rules:
  * once a month, on the first trading day on/after the 11th (last month's revenue is then complete):
    universe = stocks with 20-day average traded value >= NT$50m;
    pick = revenue at a 12-month high and YoY > 0, top 20 by YoY
  * decided after the close, filled at the next day's open (sells first, then buys), equal NT$ per stock
  * held until the next monthly rebalance; no stop-loss (the backtest had none)
Master copy data/s3_account.json, updated from evening_report.py every trading day.
"""
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import revenue
import sim_rules as sim

HERE = Path(__file__).resolve().parent
ACCT = HERE / "data" / "s3_account.json"
TOP, CAPITAL, MIN_VALUE = 20, 200000.0, 50e6


def load():
    if ACCT.exists():
        return json.loads(ACCT.read_text(encoding="utf-8"))
    return {"last_day": "", "last_rebalance": "", "settings": {}, "account": sim.blank(CAPITAL)}


def save(obj):
    tmp = ACCT.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, ACCT)


def _upto(bars, day):
    return {c: [x for x in b if x["time"] <= day] for c, b in bars.items()}


def universe(src, day):
    out = set()
    for c, b in src.items():
        if len(c) != 4 or not c.isdigit() or not b or b[-1]["time"] != day or len(b) < 20:
            continue
        if sum(x["value"] for x in b[-20:]) / 20 >= MIN_VALUE:
            out.add(c)
    return out


def rebalance(a, src, day, nxt, month):
    picks = revenue.s3_picks(month, universe(src, day), TOP)
    if not picks:
        return []
    facts = revenue.facts(month)
    q = {c: b[-1]["close"] for c, b in src.items() if b}
    eq = sim.equity(a, {c: {"last": p} for c, p in q.items()})
    target = eq / TOP
    orders, cash = [], a["cash"]
    why = f"{month[:4]}/{int(month[4:])}月營收"
    for code, p in a["positions"].items():
        if code not in picks:
            orders.append({"id": f"s3{day}{code}x", "code": code, "side": "sell", "shares": p["shares"], "type": "market",
                           "day": day, "fill_from": nxt, "status": "open", "by": "s3", "why": why + "已不在前 20 名，換股賣出"})
            cash += p["shares"] * q.get(code, p["cost"]) * 0.995
    new = [c for c in picks if c not in a["positions"]]
    budget = min(target, cash / len(new)) if new else 0
    for code in new:
        px = q.get(code)
        sh = int(budget / (px * 1.01)) if px else 0
        if sh > 0:
            yoy = (facts.get(code) or {}).get("yoy") or 0
            orders.append({"id": f"s3{day}{code}", "code": code, "side": "buy", "shares": sh, "type": "market",
                           "day": day, "fill_from": nxt, "status": "open", "by": "s3",
                           "why": f"{why}創 12 個月新高，年增 {yoy:+.0f}%"})
    a["orders"] = orders + a["orders"]
    return picks


def step(st, bars, day):
    a = st["account"]
    f = sim.fees(st["settings"])
    src = _upto(bars, day)
    stamp = f"{day[5:7]}/{day[8:]} 09:00:00"
    due = [o for o in a["orders"] if o["status"] == "open" and o.get("fill_from", o["day"]) <= day]
    for o in sorted(due, key=lambda o: o["side"] != "sell"):          # sells first so the buys have the cash
        b = src.get(o["code"]) or []
        if not b or b[-1]["time"] != day:
            continue
        adj = 1 + f["slippage_pct"] / 100 if o["side"] == "buy" else 1 - f["slippage_pct"] / 100
        rec, err = sim._fill(a, o["code"], o["side"], int(o["shares"]), round(b[-1]["open"] * adj, 2), o.get("why"), stamp, f)
        if rec:
            o.update(status="filled", fill_price=rec["price"], fill_time=stamp, fee=rec["fee"], tax=rec["tax"])
        else:
            o.update(status="rejected", reason=err)
    d = date.fromisoformat(day)
    y, m = revenue.latest_complete(d)
    month = f"{y}{m:02d}"
    have = (revenue.DIR / f"{month}.csv").exists()
    first = not st["last_rebalance"] and not a["positions"]
    if have and (first or st["last_rebalance"] < month):
        nxt = (d + timedelta(days=1)).isoformat()
        if rebalance(a, src, day, nxt, month):
            st["last_rebalance"] = month
    q = {c: {"last": b[-1]["close"]} for c, b in src.items() if b}
    a["history"] = [h for h in a["history"] if h["day"] != day] + [{"day": day, "equity": round(sim.equity(a, q))}]


def update(bars, today, keep=True):
    st = load()
    if keep:
        try:
            revenue.ensure(date.fromisoformat(today))
        except Exception as e:                              # noqa: BLE001
            print("月營收更新失敗：", e)
    days = sorted({x["time"] for x in bars.get("0050", []) if st["last_day"] < x["time"] <= today})[-10:]
    if not st["last_day"]:
        days = days[-1:]                                   # a new account starts today, not in the past
    for d in days:
        step(st, bars, d)
        st["last_day"] = d
    if keep and days:
        st["updated"] = datetime.now(sim.TPE).strftime("%Y-%m-%d %H:%M")
        save(st)
    return st


def mail_lines(st, bars, nm, today):
    a = st["account"]
    q = {c: {"last": b[-1]["close"]} for c, b in _upto(bars, today).items() if b}
    s = sim.summary(a, q, st["settings"])
    L = [f"【S3 月營收模擬帳戶】（營收創 12 個月新高、年增最高 20 檔，每月 11 日後換股）總資產 {s['equity']:,} 元，"
         f"起始 {s['start']:,}（{s['ret_pct']:+.2f}%），現金 {s['cash']:,}"]
    try:
        start_day = a["started"][:10]
        z = [x for x in bars.get("0050", []) if x["time"] <= today]
        base = [x for x in z if x["time"] < start_day][-1]["close"]
        b_ret = (z[-1]["close"] / base - 1) * 100
        diff = s["ret_pct"] - b_ret
        L.append(f"  對照：同期抱 0050 是 {b_ret:+.2f}%，S3 {'領先' if diff >= 0 else '落後'} {abs(diff):.2f} 個百分點")
    except (IndexError, KeyError, ZeroDivisionError):
        pass
    tag = f"{today[5:7]}/{today[8:]}"
    fills = [x for x in a["fills"] if x["time"].startswith(tag)]
    if fills:
        L.append(f"  今天開盤換股成交 {len(fills)} 筆：" + "、".join(
            f"{'買' if x['side'] == 'buy' else '賣'}{x['code']}{nm.get(x['code'], '')}" for x in fills))
    orders = [o for o in a["orders"] if o["status"] == "open"]
    if orders:
        buys = [o for o in orders if o["side"] == "buy"]
        L.append(f"  明天開盤換股：賣 {len(orders) - len(buys)} 檔、買 {len(buys)} 檔："
                 + "、".join(f"{o['code']}{nm.get(o['code'], '')}" for o in buys))
    if s["positions"]:
        best = sorted(s["positions"], key=lambda p: -p["unrealized_pct"])
        L.append(f"  持股 {len(best)} 檔，最好 {best[0]['code']}{nm.get(best[0]['code'], '')} {best[0]['unrealized_pct']:+.1f}%，"
                 f"最差 {best[-1]['code']}{nm.get(best[-1]['code'], '')} {best[-1]['unrealized_pct']:+.1f}%")
    L.append("  換股時間：每月 11 日（上月營收公布完）後的第一個交易日收盤後決定，隔天開盤成交")
    return L


def watch_lines(codes, nm):
    """Plain facts for the user's stocks: last month's revenue YoY and whether it is a 12-month high."""
    f = revenue.facts()
    L = []
    for c in codes:
        v = f.get(c)
        if v and v["yoy"] is not None:
            mo = f"{v['month'][:4]}/{int(v['month'][4:])}月"
            ok = v["hi12"] and v["yoy"] > 0
            L.append(f"  {c} {nm.get(c, '')}：{mo}營收年增 {v['yoy']:+.1f}%" + ("，創 12 個月新高" if v["hi12"] else "")
                     + ("（符合 S3 條件）" if ok else ""))
    return L
