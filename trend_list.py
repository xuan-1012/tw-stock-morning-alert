"""每日趨勢清單（收盤後）：照固定、公開的規則從全市場篩出「目前在上升趨勢、營收也在成長」的股票，和最強的產業族群。
這是篩選結果，不是投資建議；每天的清單記進 data/trend_log.csv，成績單會追蹤它 5 個交易日後的表現，跟 0050 比。

規則（全部用收盤後已知的資料）：
  * 範圍：4 碼普通股，近 20 日平均成交值 >= 1 億元，至少 60 個交易日資料
  * 趨勢：收盤 > 20 日均線 > 60 日均線，且近 60 日上漲
  * 營收：最新月營收年增 > 0（創 12 個月新高另外標示）
  * 排序：近 20 日漲幅，取前 10 名；近 20 日漲超過 40% 標「短線過熱」
  * 族群：每個產業近 20 日漲幅的中位數（至少 5 檔），取前 5 名
  python trend_list.py            # 產生 data/trend_list.json 並記錄
"""
import csv
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import revenue

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUT, LOG, INFO = DATA / "trend_list.json", DATA / "trend_log.csv", DATA / "stock_info.json"
TPE = timezone(timedelta(hours=8))
MIN_VALUE, TOP, HOT = 1e8, 10, 40.0


def load_market(n=70):
    files = sorted((DATA / "market").glob("*.csv"))[-n:]
    frames = []
    for f in files:
        d = pd.read_csv(f, dtype={"code": str})
        d["date"] = f"{f.stem[:4]}-{f.stem[4:6]}-{f.stem[6:]}"
        frames.append(d[["date", "code", "close", "value"]])
    m = pd.concat(frames)
    return m.pivot(index="date", columns="code", values="close"), m.pivot(index="date", columns="code", values="value")


def stock_info():
    """{code: (name, industry)} from FinMind, cached for 30 days in data/stock_info.json."""
    if INFO.exists():
        j = json.loads(INFO.read_text(encoding="utf-8"))
        if j.get("updated", "") >= (datetime.now(TPE) - timedelta(days=30)).strftime("%Y-%m-%d"):
            return j["info"]
    try:
        import urllib.request
        url = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
            rows = json.loads(r.read().decode("utf-8"))["data"]
        info = {}
        for x in rows:
            info.setdefault(x["stock_id"], [x["stock_name"].rstrip("*"), x.get("industry_category") or ""])
        INFO.write_text(json.dumps({"updated": datetime.now(TPE).strftime("%Y-%m-%d"), "info": info},
                                   ensure_ascii=False), encoding="utf-8")
        return info
    except Exception as e:                              # noqa: BLE001
        print("股票名稱／產業抓取失敗：", e)
        return json.loads(INFO.read_text(encoding="utf-8"))["info"] if INFO.exists() else {}


def build():
    c, v = load_market()
    day = c.index[-1]
    ok = [k for k in c.columns if len(k) == 4 and k.isdigit() and k[0] != "0"]
    c, v = c[ok], v[ok]
    full = c.iloc[-60:].notna().all() & c.iloc[-1].notna()
    liquid = v.iloc[-20:].mean() >= MIN_VALUE
    uni = [k for k in ok if full[k] and liquid[k]]
    last, ma20, ma60 = c.iloc[-1], c.iloc[-20:].mean(), c.iloc[-60:].mean()
    r20 = (c.iloc[-1] / c.iloc[-21] - 1) * 100
    r60 = (c.iloc[-1] / c.iloc[-60] - 1) * 100
    facts = revenue.facts()
    info = stock_info()

    sectors = {}
    for k in uni:
        ind = (info.get(k) or ["", ""])[1]
        if ind and pd.notna(r20[k]):
            sectors.setdefault(ind, []).append(k)
    sec = []
    for ind, ks in sectors.items():
        if len(ks) >= 5:
            s = r20[ks].sort_values(ascending=False)
            sec.append({"name": ind, "r20_median": round(float(r20[ks].median()), 1), "n": len(ks),
                        "leaders": [{"code": k, "name": (info.get(k) or [k])[0], "r20": round(float(s[k]), 1)}
                                    for k in s.index[:3]]})
    sec = sorted(sec, key=lambda x: -x["r20_median"])[:5]

    picks = []
    for k in uni:
        f = facts.get(k) or {}
        if not (last[k] > ma20[k] > ma60[k] and r60[k] > 0 and (f.get("yoy") or 0) > 0):
            continue
        tags = []
        if f.get("hi12"):
            tags.append("營收創 12 個月新高")
        if r20[k] >= HOT:
            tags.append("短線過熱")
        nm, ind = (info.get(k) or [k, ""])
        picks.append({"code": k, "name": nm, "industry": ind, "close": float(last[k]), "r20": round(float(r20[k]), 1),
                      "r60": round(float(r60[k]), 1), "yoy": f.get("yoy"), "rev_month": f.get("month"), "tags": tags})
    picks = sorted(picks, key=lambda x: -x["r20"])[:TOP]
    try:                                               # same keyword tone as S4 / research/news_revenue_check.py
        import news_tone
        sess = list(c.index)
        lo = datetime.fromisoformat(sess[-5]).replace(hour=13, minute=30, tzinfo=TPE) - timedelta(days=1)
        sc, n = news_tone.scores(int(lo.timestamp()), int(datetime.now(TPE).timestamp()))
        for p in picks:
            if sc.get(p["code"], 0) > 0:
                p["tags"].append("近期新聞偏多")
            elif sc.get(p["code"], 0) < 0:
                p["tags"].append("近期新聞偏空")
    except Exception as e:                              # noqa: BLE001
        print("新聞判斷失敗：", e)
    return {"date": day, "updated": datetime.now(TPE).strftime("%Y-%m-%d %H:%M"), "universe": len(uni),
            "rule": "成交值≥1億、收盤>20日線>60日線、近60日上漲、最新月營收年增>0，依近20日漲幅取前10",
            "note": ("照公開規則自動篩選的結果，不是投資建議，也不保證會漲。回測 2022–2026：選出後抱 20 個交易日，"
                     "平均比一般股票多賺約 1.9%，但沒有穩定贏過 0050，回檔也比 0050 深"), "sectors": sec, "picks": picks}


def log(t):
    rows = []
    if LOG.exists():
        with open(LOG, encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != t["date"]]
    rows += [{"date": t["date"], "rank": i + 1, "code": p["code"], "close": p["close"]} for i, p in enumerate(t["picks"])]
    with open(LOG, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "rank", "code", "close"])
        w.writeheader()
        w.writerows(rows)


def main():
    t = build()
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, OUT)
    log(t)
    print(f"趨勢清單 {t['date']}（範圍 {t['universe']} 檔）")
    for s in t["sectors"]:
        print(f"  族群 {s['name']}：20 日中位數 {s['r20_median']:+.1f}%（{s['n']} 檔）")
    for p in t["picks"]:
        print(f"  {p['code']} {p['name']} {p['industry']} 20日 {p['r20']:+.1f}% 年增 {p['yoy']:+.0f}% {'、'.join(p['tags'])}")


if __name__ == "__main__":
    main()
