"""盤中到價提醒：台股盤中（台北 09:00～13:30）每 10 分鐘檢查一次，股價碰到設定的價位就寄信，每個提醒只寄一次。

提醒清單在 data/price_alerts.json，例如：
  [{"code": "1802", "below": 63, "done": ""},      # 跌到 63（含）以下
   {"code": "1815", "above": 140, "done": ""}]     # 漲到 140（含）以上
用「今天的最低／最高價」判斷，所以兩次檢查之間碰到又彈回去也算。寄出後 done 會寫上日期，不再重寄。

  python price_alert.py --dry-run     # 只印出來，不寄信、不更新清單
"""
import json
import os
import sys
from datetime import datetime

from notify import TPE, get_json, send

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "price_alerts.json")


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def quotes(codes):
    out = {}
    for ex in ("tse", "otc"):                          # 上市、上櫃都問，哪邊有回就用哪邊
        q = "|".join(f"{ex}_{c}.tw" for c in codes if c not in out)
        if not q:
            break
        try:
            for x in get_json(f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={q}&json=1&delay=0", 30).get("msgArray", []):
                if num(x.get("y")) and x.get("d") == datetime.now(TPE).strftime("%Y%m%d"):   # 只用今天的行情
                    out[x["c"]] = {"name": x.get("n", ""), "last": num(x.get("z")), "low": num(x.get("l")),
                                   "high": num(x.get("h")), "prev": num(x.get("y"))}
        except Exception as e:                         # noqa: BLE001
            print(f"報價失敗（{ex}）：", e)
    return out


def main(dry):
    now = datetime.now(TPE)
    alerts = json.load(open(FILE, encoding="utf-8")) if os.path.exists(FILE) else []
    todo = [a for a in alerts if not a.get("done")]
    if not todo:
        print("沒有待提醒的價位")
        return
    q = quotes(sorted({a["code"] for a in todo}))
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
            print(f"{a['code']} {x['name']} 現價 {last:g}，提醒價 {lvl:g}，還沒到")
    if not hits:
        return
    body = [f"到價提醒｜{now:%m/%d %H:%M}（台北時間）", ""]
    for a, x, what in hits:
        last = x["last"] or x["prev"]
        body.append(f"● {a['code']} {x['name']} {what}")
        body.append(f"   現在 {last:g}（昨收 {x['prev']:g}，今日 {(last / x['prev'] - 1) * 100:+.2f}%）")
        a["done"] = f"{now:%Y-%m-%d %H:%M}"
    body += ["", "這是你自己設定的價位提醒，不是買賣建議。每個提醒只寄一次。"]
    subject = "【到價】" + "、".join(f"{a['code']} {x['name']} {w.split('（')[0]}" for a, x, w in hits)
    print(subject)
    print("\n".join(body))
    if dry:
        return
    send(subject, "\n".join(body))
    print("已寄出")
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(alerts, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FILE)


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
