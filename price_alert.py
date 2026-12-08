"""盤中到價提醒＋模擬條件單：台股盤中每 10 分鐘（cron-job.org 準時觸發）檢查一次，碰到你設定的價位就寄信；
設定成「模擬買進／模擬賣出」的，同時在你的條件單模擬帳戶（data/user_paper.json）成交。沒有接券商，不是真的下單。

清單在 data/price_alerts.json（手機版可以新增、刪除），每一筆：
  {"id": "a1733...", "code": "1802", "below": 63,          # 跌到 63（含）以下；漲到用 "above"
   "action": "buy", "shares": 100,                          # notify＝只通知（預設）、buy＝模擬買進、sell＝模擬賣出
   "done": ""}                                              # 觸發後寫上時間，不再重複
用「今天的最低／最高價」判斷，兩次檢查之間碰到又彈回去也算。
成交價：碰到價位就用那個價位成交（像券商的觸價單）；如果一開盤就已經越過（跳空），用開盤價成交。
手續費、證交稅照收盤分析同一套規則算。

  python price_alert.py --dry-run     # 只印出來，不寄信、不更新檔案
"""
import json
import os
import sys
from datetime import datetime

import sim_rules as sim
from notify import TPE, get_json, send

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
FILE = os.path.join(DATA, "price_alerts.json")
PAPER = os.path.join(DATA, "user_paper.json")
CAPITAL = 200000.0
ACTION_WORD = {"notify": "通知", "buy": "模擬買進", "sell": "模擬賣出"}


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def quotes(codes):
    out = {}
    today = datetime.now(TPE).strftime("%Y%m%d")
    for ex in ("tse", "otc"):                          # 上市、上櫃都問，哪邊有回就用哪邊
        q = "|".join(f"{ex}_{c}.tw" for c in codes if c not in out)
        if not q:
            break
        try:
            for x in get_json(f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={q}&json=1&delay=0", 30).get("msgArray", []):
                if num(x.get("y")) and x.get("d") == today:                       # 只用今天的行情
                    out[x["c"]] = {"name": x.get("n", ""), "last": num(x.get("z")), "low": num(x.get("l")),
                                   "high": num(x.get("h")), "open": num(x.get("o")), "prev": num(x.get("y"))}
        except Exception as e:                         # noqa: BLE001
            print(f"報價失敗（{ex}）：", e)
    for c in [c for c in codes if c not in out]:       # backup: Yahoo (TWSE MIS sometimes blocks cloud servers)
        for suf in (".TW", ".TWO"):
            try:
                m = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{c}{suf}?range=1d&interval=5m", 20)
                r = m["chart"]["result"][0]
                meta, q = r["meta"], r["indicators"]["quote"][0]
                if datetime.fromtimestamp(meta["regularMarketTime"], TPE).strftime("%Y%m%d") != today:
                    break                              # no session today (holiday) or stale
                lows = [x for x in q.get("low") or [] if x]
                highs = [x for x in q.get("high") or [] if x]
                opens = [x for x in q.get("open") or [] if x]
                rd = lambda x: round(x, 2) if x is not None else None
                out[c] = {"name": "", "last": rd(meta.get("regularMarketPrice")), "low": rd(min(lows)) if lows else None,
                          "high": rd(max(highs)) if highs else None, "open": rd(opens[0]) if opens else None,
                          "prev": rd(meta.get("chartPreviousClose") or meta.get("previousClose"))}
                print(f"{c} 用 Yahoo 備援報價")
                break
            except Exception:                          # noqa: BLE001
                continue
    return out


def load_paper():
    if os.path.exists(PAPER):
        return json.load(open(PAPER, encoding="utf-8"))
    return {"settings": {}, "account": sim.blank(CAPITAL)}


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def fill_price(a, x):
    """Touch price: the level itself, or the open when the stock gapped through it at 09:00."""
    lvl, o = (a.get("below") if "below" in a else a.get("above")), x.get("open")
    if o:
        if "below" in a and o <= lvl:
            return o
        if "above" in a and o >= lvl:
            return o
    return lvl


def main(dry):
    now = datetime.now(TPE)
    alerts = json.load(open(FILE, encoding="utf-8")) if os.path.exists(FILE) else []
    todo = [a for a in alerts if not a.get("done")]
    paper = load_paper()
    acct = paper["account"]
    codes = sorted({a["code"] for a in todo} | set(acct["positions"]))
    if not codes:
        print("沒有待提醒的價位")
        return
    q = quotes(codes)
    hits = []
    for a in todo:
        x = q.get(a["code"])
        if not x:
            print(f"{a['code']} 暫無報價")
            continue
        last = x["last"] or x["prev"]
        if "below" in a and x["low"] is not None and x["low"] <= a["below"]:
            hits.append((a, x, f"跌到 {a['below']:g}（今天最低 {x['low']:g}）"))
        elif "above" in a and x["high"] is not None and x["high"] >= a["above"]:
            hits.append((a, x, f"漲到 {a['above']:g}（今天最高 {x['high']:g}）"))
        else:
            lvl = a.get("below", a.get("above"))
            print(f"{a['code']} {x['name']} 現價 {last:g}，設定價 {lvl:g}，還沒到")

    f = sim.fees(paper.get("settings") or {})
    stamp = f"{now:%m/%d %H:%M:%S}"
    key, body = [], []
    for a, x, what in hits:
        last = x["last"] or x["prev"]
        act, sh = a.get("action") or "notify", int(a.get("shares") or 0)
        line = f"● {a['code']} {x['name']} {what}"
        if act in ("buy", "sell") and sh > 0:
            px = fill_price(a, x)
            rec, err = sim._fill(acct, a["code"], act, sh, px, f"條件單：{what.split('（')[0]}", stamp, f)
            if rec:
                a["filled"] = {"price": px, "shares": sh, "time": f"{now:%Y-%m-%d %H:%M}"}
                result = f"{ACTION_WORD[act]} {sh:,} 股 @ {px:g}，手續費 {rec['fee']:,}" + (f"、稅 {rec['tax']:,}" if rec.get("tax") else "")
            else:
                a["rejected"] = err
                result = f"{ACTION_WORD[act]}沒有成交：{err}"
            key.append(f"**● {a['code']} {x['name']} {what.split('（')[0]} → {result}**")
            line += f"\n   {result}"
        else:
            key.append(f"**● {a['code']} {x['name']} {what.split('（')[0]}**")
        body.append(line)
        body.append(f"   現在 {last:g}（昨收 {x['prev']:g}，今日 {(last / x['prev'] - 1) * 100:+.2f}%）")
        a["done"] = f"{now:%Y-%m-%d %H:%M}"

    # the paper account's value today (once a stock is held, its price is checked every run)
    if acct["positions"] or acct["fills"]:
        pq = {c: {"last": (q.get(c) or {}).get("last") or (q.get(c) or {}).get("prev")} for c in acct["positions"]}
        day = f"{now:%Y-%m-%d}"
        acct["history"] = [h for h in acct["history"] if h["day"] != day] + [{"day": day, "equity": round(sim.equity(acct, pq))}]

    if not hits:
        if not dry and (acct["positions"] or acct["fills"]):
            save_json(PAPER, paper)
        return
    s = sim.summary(acct, {c: {"last": (q.get(c) or {}).get("last")} for c in acct["positions"]}, paper.get("settings") or {})
    text = [f"到價提醒｜{now:%m/%d %H:%M}（台北時間）", "", "**【先看重點】**"] + key + \
        ["", "──────── 以下是完整內容 ────────", ""] + body + \
        ["", f"條件單模擬帳戶：總資產 {s['equity']:,}（起始 {s['start']:,}，{s['ret_pct']:+.2f}%），現金 {s['cash']:,}",
         "", "價位和動作都是你自己在手機版設定的。模擬成交，沒有接券商，不是真的下單，也不是買賣建議。每個設定只觸發一次。"]
    subject = "【到價】" + "、".join(f"{a['code']} {x['name']} {w.split('（')[0]}" for a, x, w in hits)
    print(subject)
    print("\n".join(text))
    if dry:
        return
    send(subject, "\n".join(text))
    print("已寄出")
    save_json(FILE, alerts)
    save_json(PAPER, paper)


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
