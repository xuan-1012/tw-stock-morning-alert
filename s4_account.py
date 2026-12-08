"""Claude's simulated S4 account: revenue momentum + news (research/news_revenue_check.py, group R+N).

Backtest 2022-09..2026-10, 20-session holds: R+N +3.75%/period vs revenue-only (S3-like) +2.46% and 0050 +2.33%;
better than revenue-only in all 5 years, but the gap's 95% interval still touched 0 and most of it is "has news at
all", not good-vs-bad tone (research/news_revenue_robust.py). So this account exists to test it on new months.

Rules (same schedule as S3 so the two can be compared month by month):
  * first trading day on/after the 11th: pool = liquid stocks (20-day avg value >= NT$50m) whose last month's
    revenue is at a 12-month high with YoY > 0, ranked by YoY
  * keep only names whose news tone over the last 5 sessions is > 0 (news_tone.py, fixed keyword lists), top 20
  * decided after the close, filled at the next open (sells first), equal NT$ per stock, held to the next rebalance
Pure simulation. Master copy data/s4_account.json. Run after the evening report:  python s4_account.py
"""
import csv
import io
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import news_tone
import revenue
import sim_rules as sim

HERE = Path(__file__).resolve().parent
ACCT = HERE / "data" / "s4_account.json"
MKT = HERE / "data" / "market"
TOP, CAPITAL, MIN_VALUE, NEWS_DAYS = 20, 200000.0, 50e6, 5


def load_bars():
    out = {}
    for p in sorted(MKT.glob("*.csv")):
        day = f"{p.stem[:4]}-{p.stem[4:6]}-{p.stem[6:]}"
        for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))):
            try:
                c = float(r["close"])
                out.setdefault(r["code"], []).append({"time": day, "open": float(r["open"] or c), "close": c,
                                                      "value": float(r["value"] or 0)})
            except ValueError:
                pass
    return out


def load():
    if ACCT.exists():
        return json.loads(ACCT.read_text(encoding="utf-8"))
    return {"last_day": "", "last_rebalance": "", "settings": {}, "account": sim.blank(CAPITAL)}


def save(obj):
    tmp = ACCT.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, ACCT)


def universe(src, day):
    return {c for c, b in src.items() if len(c) == 4 and c.isdigit() and b and b[-1]["time"] == day and len(b) >= 20
            and sum(x["value"] for x in b[-20:]) / 20 >= MIN_VALUE}


def picks(month, src, day, sessions):
    pool = revenue.s3_picks(month, universe(src, day), top=10000)          # ranked by YoY, all qualifying names
    lo = sessions[-NEWS_DAYS] if len(sessions) >= NEWS_DAYS else sessions[0]
    since = int(datetime.fromisoformat(lo).replace(hour=13, minute=30, tzinfo=news_tone.TPE).timestamp()) - 86400
    until = int(datetime.now(news_tone.TPE).timestamp())
    sc, _ = news_tone.scores(since, until)
    return [c for c in pool if sc.get(c, 0) > 0][:TOP], len(pool)


def rebalance(a, src, day, nxt, month, sessions):
    chosen, n_pool = picks(month, src, day, sessions)
    if not chosen:
        return []
    facts = revenue.facts(month)
    q = {c: b[-1]["close"] for c, b in src.items() if b}
    eq = sim.equity(a, {c: {"last": p} for c, p in q.items()})
    target = eq / TOP
    orders, cash = [], a["cash"]
    why = f"{month[:4]}/{int(month[4:])}月營收"
    for code, p in a["positions"].items():
        if code not in chosen:
            orders.append({"id": f"s4{day}{code}x", "code": code, "side": "sell", "shares": p["shares"], "type": "market",
                           "day": day, "fill_from": nxt, "status": "open", "by": "s4", "why": why + "或新聞條件不再符合，換股賣出"})
            cash += p["shares"] * q.get(code, p["cost"]) * 0.995
    new = [c for c in chosen if c not in a["positions"]]
    budget = min(target, cash / len(new)) if new else 0
    for code in new:
        px = q.get(code)
        sh = int(budget / (px * 1.01)) if px else 0
        if sh > 0:
            yoy = (facts.get(code) or {}).get("yoy") or 0
            orders.append({"id": f"s4{day}{code}", "code": code, "side": "buy", "shares": sh, "type": "market",
                           "day": day, "fill_from": nxt, "status": "open", "by": "s4",
                           "why": f"{why}創 12 個月新高、年增 {yoy:+.0f}%，近 {NEWS_DAYS} 日新聞偏多"})
    a["orders"] = orders + a["orders"]
    print(f"S4 換股：營收池 {n_pool} 檔 → 新聞偏多 {len(chosen)} 檔")
    return chosen


def step(st, bars, day, sessions):
    a = st["account"]
    f = sim.fees(st["settings"])
    src = {c: [x for x in b if x["time"] <= day] for c, b in bars.items()}
    stamp = f"{day[5:7]}/{day[8:]} 09:00:00"
    due = [o for o in a["orders"] if o["status"] == "open" and o.get("fill_from", o["day"]) <= day]
    for o in sorted(due, key=lambda o: o["side"] != "sell"):
        b = src.get(o["code"]) or []
        if not b or b[-1]["time"] != day:
            continue
        adj = 1 + f["slippage_pct"] / 100 if o["side"] == "buy" else 1 - f["slippage_pct"] / 100
        rec, err = sim._fill(a, o["code"], o["side"], int(o["shares"]), round(b[-1]["open"] * adj, 2), o.get("why"), stamp, f)
        if rec:
            o.update(status="filled", fill_price=rec["price"], fill_time=stamp, fee=rec["fee"], tax=rec["tax"])
        else:
            o.update(status="rejected", reason=err)
    y, m = revenue.latest_complete(date.fromisoformat(day))
    month = f"{y}{m:02d}"
    if (revenue.DIR / f"{month}.csv").exists() and st["last_rebalance"] < month:
        nxt = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        if rebalance(a, src, day, nxt, month, [s for s in sessions if s <= day]):
            st["last_rebalance"] = month
    q = {c: {"last": b[-1]["close"]} for c, b in src.items() if b}
    a["history"] = [h for h in a["history"] if h["day"] != day] + [{"day": day, "equity": round(sim.equity(a, q))}]


def main(dry):
    bars = load_bars()
    sessions = sorted({x["time"] for x in bars.get("0050", [])})
    today = sessions[-1]
    st = load()
    days = [d for d in sessions if st["last_day"] < d <= today][-10:]
    if not st["last_day"]:
        days = days[-1:]                              # a new account starts today
    for d in days:
        step(st, bars, d, sessions)
        st["last_day"] = d
    s = sim.summary(st["account"], {c: {"last": b[-1]["close"]} for c, b in bars.items() if b}, st["settings"])
    print(f"S4 總資產 {s['equity']:,}（{s['ret_pct']:+.2f}%），持股 {len(s['positions'])} 檔，"
          f"待成交 {sum(1 for o in st['account']['orders'] if o['status'] == 'open')} 筆")
    if not dry and days:
        st["updated"] = datetime.now(sim.TPE).strftime("%Y-%m-%d %H:%M")
        save(st)


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
