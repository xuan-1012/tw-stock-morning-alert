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
            for k in ("prev", "open_est", "prob", "open", "high", "low", "close"):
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
        "news": {"all": rate([news_hit(r) for r in rs]),
                 "by_code": {c: rate([news_hit(r) for r in rs if r["code"] == c]) for c in sorted({r["code"] for r in rs})}},
        "accounts": [x for x in (account("S2 夜盤＋技術面（Claude 模擬）", os.path.join(DATA, "claude_account.json")),
                                 account("S3 月營收動能（Claude 模擬）", os.path.join(DATA, "s3_account.json"))) if x],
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
    n = sb["news"]["all"]
    if n["n"]:
        L.append(f"  新聞偏多／偏空：{n['hit']}/{n['n']} 照方向走（{n['pct']}%）")
    for a in sb["accounts"]:
        b = f"，同期抱 0050 {a['etf0050_pct']:+.2f}%" if a["etf0050_pct"] is not None else ""
        L.append(f"  {a['name']}：{a['start']} 起 {a['ret_pct']:+.2f}%{b}")
    return L


def main():
    sb = build()
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sb, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    print("\n".join(text(sb)))


if __name__ == "__main__":
    main()
