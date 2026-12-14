"""預測成績單：每天收盤後把所有預測對答案，寫進 data/scoreboard.json（手機版、專題報告都讀這份）。

對的答案只用實際成交價（data/pred_log.csv 的 open/close 由收盤分析填入，data/market 是全市場收盤）：
  * 開盤價估計：誤差幾 %，跟「直接猜平盤」比，哪個比較準
  * 收盤方向（收紅／收黑）：猜對幾次，依信心分組
  * 新聞判斷（偏多／偏空）：當天收盤是不是照新聞方向走
  * 模擬帳戶（S2、S3）：從開始到現在的報酬，跟同期間抱 0050 比
只用標準函式庫，幾秒跑完。  python scoreboard.py   # 印出成績單並更新 json
"""
import csv
import json
import os
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(DATA, "scoreboard.json")
TPE = timezone(timedelta(hours=8))


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rows():
    with open(os.path.join(DATA, "pred_log.csv"), encoding="utf-8") as f:
        out = []
        for r in csv.DictReader(f):
            for k in ("prev", "open_est", "prob", "open", "high", "low", "close", "z0", "gw"):
                r[k] = num(r.get(k))
            out.append(r)
    return sorted(out, key=lambda r: (r["date"], r["code"]))


def rate(hits):
    hits = [h for h in hits if h is not None]
    return {"n": len(hits), "hit": sum(hits), "pct": round(sum(hits) / len(hits) * 100, 1) if hits else None}


def direction_hit(r):
    if not r.get("call") or r["close"] is None or r["prev"] is None or r["close"] == r["prev"]:
        return None
    return (r["call"] == "收紅") == (r["close"] > r["prev"])


def after_open_hit(r):
    """The phone's after-09:00 call: the morning model re-scored with today's opening gap (needs z0/gw in the log)."""
    if r.get("z0") is None or r.get("gw") is None or not r["open"] or not r["prev"] or r["close"] is None             or r["close"] == r["prev"]:
        return None
    up = r["z0"] + r["gw"] * (r["open"] / r["prev"] - 1) * 100 >= 0
    return up == (r["close"] > r["prev"])


def gap_rule_hit(r):
    """Simplest baseline: opened above yesterday's close -> guess 收紅, below -> 收黑 (flat opens skipped)."""
    if not r["open"] or not r["prev"] or r["close"] is None or r["close"] == r["prev"] or r["open"] == r["prev"]:
        return None
    return (r["open"] > r["prev"]) == (r["close"] > r["prev"])


def news_hit(r):
    if r.get("news") not in ("偏多", "偏空") or r["close"] is None or r["prev"] is None or r["close"] == r["prev"]:
        return None
    return (r["news"] == "偏多") == (r["close"] > r["prev"])


def open_block(rs):
    ok = [r for r in rs if r["open"] and r["open_est"] and r["prev"]]
    if not ok:
        return None
    em = [abs(r["open"] - r["open_est"]) / r["prev"] * 100 for r in ok]
    ef = [abs(r["open"] - r["prev"]) / r["prev"] * 100 for r in ok]
    better = [a < b for a, b in zip(em, ef) if a != b]
    return {"n": len(ok), "mae_model": round(sum(em) / len(em), 2), "mae_flat": round(sum(ef) / len(ef), 2),
            "better_pct": round(sum(better) / len(better) * 100, 1) if better else None}


def close_of(code, day):
    """0050 (or any code) close on `day` (YYYY-MM-DD) from the whole-market file, else None."""
    f = os.path.join(DATA, "market", day.replace("-", "") + ".csv")
    if not os.path.exists(f):
        return None
    with open(f, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["code"] == code:
                return num(r["close"])
    return None


def account(name, path):
    if not os.path.exists(path):
        return None
    a = json.load(open(path, encoding="utf-8"))["account"]
    h = a.get("history") or []
    if len(h) < 1:
        return None
    start_eq, start_day = a.get("capital") or h[0]["equity"], h[0]["day"]
    last = h[-1]
    base = None
    days = sorted(x[:8] for x in os.listdir(os.path.join(DATA, "market")) if x.endswith(".csv"))
    before = [d for d in days if d < start_day.replace("-", "")]
    if before:                                         # 0050 from the close before the account started
        d = before[-1]
        base = close_of("0050", f"{d[:4]}-{d[4:6]}-{d[6:]}")
    now = close_of("0050", last["day"])
    ret = (last["equity"] / start_eq - 1) * 100
    b = (now / base - 1) * 100 if base and now else None
    return {"name": name, "start": start_day, "day": last["day"], "equity": last["equity"], "start_equity": start_eq,
            "ret_pct": round(ret, 2), "etf0050_pct": round(b, 2) if b is not None else None,
            "curve": [{"day": x["day"], "equity": x["equity"]} for x in h]}


def trend_block(hold=5):
    """The daily trend list (trend_list.py): average return `hold` sessions later vs 0050 over the same days."""
    f = os.path.join(DATA, "trend_log.csv")
    if not os.path.exists(f):
        return None
    with open(f, encoding="utf-8") as fh:
        log = list(csv.DictReader(fh))
    days = sorted(x[:8] for x in os.listdir(os.path.join(DATA, "market")) if x.endswith(".csv"))
    days = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in days]
    rets, base, n_days = [], [], 0
    for d in sorted({r["date"] for r in log}):
        if d not in days or days.index(d) + hold >= len(days):
            continue
        later = days[days.index(d) + hold]
        e0, e1 = close_of("0050", d), close_of("0050", later)
        got = []
        for r in (x for x in log if x["date"] == d):
            c1 = close_of(r["code"], later)
            if c1 and num(r["close"]):
                got.append((c1 / num(r["close"]) - 1) * 100)
        if got and e0 and e1:
            n_days += 1
            rets.append(sum(got) / len(got))
            base.append((e1 / e0 - 1) * 100)
    if not rets:
        return {"days": 0, "hold": hold}
    avg, b = sum(rets) / len(rets), sum(base) / len(base)
    return {"days": n_days, "hold": hold, "avg_pct": round(avg, 2), "etf0050_pct": round(b, 2),
            "beat_days": sum(1 for x, y in zip(rets, base) if x > y)}


def kronos_block():
    """Kronos forecasts (data/kronos_log.csv, written by the PC): next-day direction of the watch stocks, and the
    sign of the 20-session forecast once 20 sessions have passed (watch + trend-list stocks)."""
    f = os.path.join(DATA, "kronos_log.csv")
    if not os.path.exists(f):
        return None
    with open(f, encoding="utf-8") as fh:
        log = list(csv.DictReader(fh))
    days = sorted(x[:8] for x in os.listdir(os.path.join(DATA, "market")) if x.endswith(".csv"))
    days = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in days]
    d1, d20, c20s = [], [], []
    for r in sorted(log, key=lambda r: r["date"]):
        last = num(r["last"])
        if not last or r["date"] not in days:
            continue
        if r["kind"] == "watch" and r["call"] in ("收紅", "收黑"):
            c1 = close_of(r["code"], r["date"])
            if c1 and c1 != last:
                d1.append((r["call"] == "收紅") == (c1 > last))
        i = days.index(r["date"]) + 19                  # the forecast day is the 1st of the 20
        if num(r["r20"]) is not None and i < len(days):
            c20 = close_of(r["code"], days[i])
            if c20 and c20 != last and num(r["r20"]) != 0:
                (c20s if r["kind"] == "claude" else d20).append((num(r["r20"]) > 0) == (c20 > last))
    return {"all": rate(d1), "last40": rate(d1[-40:]), "r20_sign": rate(d20), "claude_r20_sign": rate(c20s)}


def build():
    rs = [r for r in rows() if r["close"] is not None]
    dates = sorted({r["date"] for r in rs})
    by_day = []
    for d in dates:
        day = [r for r in rs if r["date"] == d]
        ob = open_block(day)
        by_day.append({"date": d, "dir": rate([direction_hit(r) for r in day]), "news": rate([news_hit(r) for r in day]),
                       "open_mae": ob["mae_model"] if ob else None, "flat_mae": ob["mae_flat"] if ob else None})
    calls = [r for r in rs if direction_hit(r) is not None]
    sb = {
        "updated": datetime.now(TPE).strftime("%Y-%m-%d %H:%M"),
        "since": dates[0] if dates else None,
        "open": {"all": open_block(rs), "last10": open_block([r for r in rs if r["date"] in dates[-10:]])},
        "direction": {
            "all": rate([direction_hit(r) for r in calls]),
            "last20": rate([direction_hit(r) for r in calls[-20:]]),
            "conf_mid_high": rate([direction_hit(r) for r in calls if (r["prob"] or 0) >= 0.6]),
            "conf_low": rate([direction_hit(r) for r in calls if (r["prob"] or 0) < 0.6]),
            "by_call": {c: rate([direction_hit(r) for r in calls if r["call"] == c]) for c in ("收紅", "收黑")},
        },
        "after_open": {"model": rate([after_open_hit(r) for r in rs]), "gap_rule": rate([gap_rule_hit(r) for r in rs])},
        "news": {"all": rate([news_hit(r) for r in rs]),
                 "by_code": {c: rate([news_hit(r) for r in rs if r["code"] == c]) for c in sorted({r["code"] for r in rs})}},
        "accounts": [x for x in (account("S2 大盤過濾突破（Claude 模擬）", os.path.join(DATA, "claude_account.json")),
                                 account("S3 月營收動能（Claude 模擬）", os.path.join(DATA, "s3_account.json")),
                                 account("S4 營收＋新聞（Claude 模擬）", os.path.join(DATA, "s4_account.json")),
                                 account("你的條件單（模擬）", os.path.join(DATA, "user_paper.json"))) if x],
        "trend_list": trend_block(),
        "kronos": kronos_block(),
        "by_day": by_day,
    }
    return sb


def text(sb):
    """Plain lines for mails / the console."""
    L = [f"【預測成績單】（{sb['since']} 起，實際成交價對答案）"]
    o = sb["open"]["all"]
    if o:
        L.append(f"  開盤價估計：平均誤差 {o['mae_model']}%，直接猜平盤 {o['mae_flat']}%；"
                 f"{o['better_pct']}% 的時候比猜平盤準（{o['n']} 次）")
    d = sb["direction"]
    if d["all"]["n"]:
        L.append(f"  收盤方向：{d['all']['hit']}/{d['all']['n']} 猜對（{d['all']['pct']}%），最近 20 次 {d['last20']['pct']}%；"
                 f"標信心中／高的 {d['conf_mid_high']['hit']}/{d['conf_mid_high']['n']}")
    ao = sb.get("after_open") or {}
    if ao.get("model", {}).get("n"):
        L.append(f"  開盤後重算方向（手機版）：{ao['model']['hit']}/{ao['model']['n']}（{ao['model']['pct']}%）")
    if ao.get("gap_rule", {}).get("n"):
        L.append(f"  對照：「開高猜收紅、開低猜收黑」{ao['gap_rule']['hit']}/{ao['gap_rule']['n']}（{ao['gap_rule']['pct']}%）")
    n = sb["news"]["all"]
    if n["n"]:
        L.append(f"  新聞偏多／偏空：{n['hit']}/{n['n']} 照方向走（{n['pct']}%）")
    kr = sb.get("kronos") or {}
    if (kr.get("all") or {}).get("n"):
        L.append(f"  Kronos 明天方向：{kr['all']['hit']}/{kr['all']['n']}（{kr['all']['pct']}%）"
                 + (f"；20 天方向 {kr['r20_sign']['hit']}/{kr['r20_sign']['n']}（{kr['r20_sign']['pct']}%）"
                    if (kr.get("r20_sign") or {}).get("n") else ""))
    if (kr.get("claude_r20_sign") or {}).get("n"):
        c = kr["claude_r20_sign"]
        L.append(f"  Claude 20 天走勢方向：{c['hit']}/{c['n']}（{c['pct']}%）")
    tl = sb.get("trend_list") or {}
    if tl.get("days"):
        L.append(f"  趨勢清單：選出後 {tl['hold']} 個交易日平均 {tl['avg_pct']:+.2f}%，同期 0050 {tl['etf0050_pct']:+.2f}%；"
                 f"{tl['beat_days']}/{tl['days']} 天贏 0050")
    for a in sb["accounts"]:
        b = f"，同期抱 0050 {a['etf0050_pct']:+.2f}%" if a["etf0050_pct"] is not None else ""
        L.append(f"  {a['name']}：{a['start']} 起 {a['ret_pct']:+.2f}%{b}")
    return L


def mail(sb, dry=False):
    """Weekly mail (Fridays): bold summary first, then the full lines."""
    L = text(sb)
    d, ao = sb["direction"], sb.get("after_open") or {}
    key = []
    if d["all"]["n"] and d["all"]["pct"] is not None and d["all"]["pct"] < 55:
        key.append(f"**● 盤前收盤方向 {d['all']['pct']}%，跟丟銅板差不多 → 維持暫停**")
    g = ao.get("gap_rule") or {}
    if g.get("n"):
        key.append(f"**● 開盤後再判斷比較準：開高猜紅、開低猜黑 {g['pct']}%**")
    for a in sb["accounts"]:
        if a["etf0050_pct"] is not None:
            diff = a["ret_pct"] - a["etf0050_pct"]
            key.append(f"**● {a['name'].split('（')[0]}：{a['ret_pct']:+.2f}%，"
                       f"{'贏' if diff >= 0 else '輸'} 0050 {abs(diff):.2f} 個百分點**")
    body = ["**【本週重點】**"] + key + ["", "──────── 以下是完整成績單 ────────", ""] + L + \
        ["", "成績單每天收盤後自動更新，手機版也看得到。這是模擬與統計，不是投資建議。"]
    if dry:
        print("\n".join(body))
        return
    from notify import send
    send(f"【每週成績單】{sb['updated'][:10]}", "\n".join(body))
    print("已寄出")


def main():
    import sys
    sb = build()
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sb, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    print("\n".join(text(sb)))
    if "--mail" in sys.argv:
        mail(sb, dry="--dry-run" in sys.argv)


if __name__ == "__main__":
    main()
