"""Claude's simulated S2 account — the master copy lives here and is updated in the cloud once per trading day.

Called from evening_report.py after today's whole-market close is saved. For every trading day after the
account's last_day (catches up if GitHub skipped a day), in order:
  1. pay last month's fee rebates
  2. fill Claude's market orders at that day's OPEN (the same rule the PC used)
  3. run S2 on the close (sim_rules.claude_s2, identical to dashboard/sim.py) -> orders for the next open
  4. record the day's equity
The PC dashboard only downloads data/claude_account.json and shows it; it never trades this account.
Pure simulation: no broker, no real money.
"""
import copy
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import sim_rules as sim

HERE = Path(__file__).resolve().parent
ACCT = HERE / "data" / "claude_account.json"


def load():
    return json.loads(ACCT.read_text(encoding="utf-8"))


def save(obj):
    tmp = ACCT.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, ACCT)


def _upto(bars, day):
    return {c: [x for x in b if x["time"] <= day] for c, b in bars.items()}


def _quotes(src):
    return {c: {"last": b[-1]["close"]} for c, b in src.items() if b}


def step(a, settings, bars, day, filt):
    """One trading day. filt(day) -> (on, 0050 close, sma200) from the split-adjusted 0050 history."""
    f = sim.fees(settings)
    src = _upto(bars, day)
    stamp = f"{day[5:7]}/{day[8:]} 09:00:00"
    month = day[:7]
    for r in a.get("rebates", []):
        if not r["paid"] and r["month"] < month and int(day[8:]) >= int(f.get("rebate_day", 10)):
            a["cash"] += r["amount"]
            r.update(paid=True, paid_on=day)
    for o in a["orders"]:
        if o["status"] != "open" or o.get("fill_from", o["day"]) > day:
            continue
        b = src.get(o["code"]) or []
        if not b or b[-1]["time"] != day:
            continue                                   # no trade today (suspended): try again tomorrow
        adj = 1 + f["slippage_pct"] / 100 if o["side"] == "buy" else 1 - f["slippage_pct"] / 100
        rec, err = sim._fill(a, o["code"], o["side"], int(o["shares"]), round(b[-1]["open"] * adj, 2), o.get("why"), stamp, f)
        if rec:
            o.update(status="filled", fill_price=rec["price"], fill_time=stamp, fee=rec["fee"], tax=rec["tax"], reserve=0)
        else:
            o.update(status="rejected", reason=err)
    q = _quotes(src)
    eq = sim.equity(a, q)
    dd = eq / a["start_equity"] - 1
    nxt = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    sim.market_filter = lambda _src, d: filt(d)       # 0050 needs 200+ days; the store keeps 130
    sim.claude_s2(a, src, day, nxt, eq, dd, settings)
    a["history"] = [h for h in a["history"] if h["day"] != day] + [{"day": day, "equity": round(sim.equity(a, q))}]


def update(bars, today, filt, keep=True):
    """Bring the account up to `today`. keep=False works on a copy (dry runs / test days). Returns the state."""
    st = load()
    work = st if keep else copy.deepcopy(st)
    days = sorted({x["time"] for x in bars.get("0050", []) if work["last_day"] < x["time"] <= today})[-10:]
    for d in days:
        step(work["account"], work["settings"], bars, d, filt)
        work["last_day"] = d
    if keep and days:
        work["updated"] = datetime.now(sim.TPE).strftime("%Y-%m-%d %H:%M")
        save(work)
    return work


def mail_lines(st, bars, nm, today):
    a, settings = st["account"], st["settings"]
    q = _quotes(_upto(bars, today))
    s = sim.summary(a, q, settings)
    L = [f"【Claude 模擬帳戶】（S2 全市場，雲端自動執行）總資產 {s['equity']:,} 元，"
         f"起始 {s['start']:,}（{s['ret_pct']:+.2f}%），現金 {s['cash']:,}，最大回撤 {s['mdd_pct']:.1f}%"]
    fills = [x for x in a["fills"] if x["time"].startswith(f"{today[5:7]}/{today[8:]}")]
    for x in fills:
        L.append(f"  今天成交：{x['side']} {x['code']} {nm.get(x['code'], '')} {x['shares']:,} 股 @ {x['price']:g}"
                 + (f"，損益 {x['pnl']:+,}" if "pnl" in x else ""))
    for p in s["positions"]:
        L.append(f"  持股 {p['code']} {nm.get(p['code'], '')}：{p['shares']:,} 股，成本 {p['cost']:.2f}，收 {p['last']:g}，"
                 f"未實現 {p['unrealized']:+,}（{p['unrealized_pct']:+.1f}%）")
    orders = [o for o in a["orders"] if o["status"] == "open"]
    for o in orders:
        L.append(f"  明天開盤：{'買進' if o['side'] == 'buy' else '賣出'} {o['code']} {nm.get(o['code'], '')} {o['shares']:,} 股｜{o.get('why', '')}")
    if not s["positions"] and not orders:
        L.append("  目前空手，沒有掛單")
    # the yardstick: is S2 doing better than simply holding 0050 since the account started?
    try:
        start_day = a.get("started", "")[:10]
        z = [x for x in bars.get("0050", []) if x["time"] <= today]
        base = [x for x in z if x["time"] < start_day][-1]["close"]   # close of the day before the account started
        b_ret = (z[-1]["close"] / base - 1) * 100
        diff = s["ret_pct"] - b_ret
        L.append(f"  對照：同期一直抱 0050 是 {b_ret:+.2f}%，S2 {'領先' if diff >= 0 else '落後'} {abs(diff):.2f} 個百分點")
    except (IndexError, KeyError, ZeroDivisionError):
        pass
    closed = [x for x in a["fills"] if "pnl" in x]
    if closed:
        avg = sum(x.get("pnl_pct", 0) for x in closed) / len(closed) if all("pnl_pct" in x for x in closed) else None
        L.append(f"  已完成交易 {len(closed)}／25 筆" + (f"，平均每筆 {avg:+.2f}%" if avg is not None else "")
                 + "（滿 25 筆檢查：平均虧錢或帳戶 -15% 就停用；每筆 > +1% 且贏 0050 才考慮真錢）")
    else:
        L.append("  已完成交易 0／25 筆（滿 25 筆檢查：平均虧錢或帳戶 -15% 就停用；每筆 > +1% 且贏 0050 才考慮真錢）")
    return L
