"""News tone per stock from cnyes.com Taiwan-stock news, with the SAME fixed keyword lists as the backtest
(research/news_revenue_check.py). Article tone: +1 has a positive word and no negative word, -1 the reverse, else 0.
scores(since_ts, until_ts) -> {code: sum of tones}; counts() -> {code: number of toned articles}.
Standard library only.
"""
import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone

TPE = timezone(timedelta(hours=8))
URL = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?startAt={s}&endAt={e}&limit=30&page={p}"
POS = ["創新高", "新高", "大增", "成長", "上修", "調升", "接單", "訂單", "獲利", "轉盈", "漲停", "擴產", "利多", "突破",
       "強勁", "優於預期", "年增", "月增", "買超", "看好", "暢旺", "滿載", "增溫", "回溫", "大漲", "噴出", "攻頂"]
NEG = ["衰退", "下滑", "減少", "下修", "調降", "虧損", "轉虧", "跌停", "利空", "賣超", "處置", "示警", "不如預期",
       "年減", "月減", "砍單", "看淡", "疲弱", "放緩", "大跌", "重挫", "崩", "下殺", "警示", "注意股", "違約", "裁員"]


def tone(text):
    p, n = any(w in text for w in POS), any(w in text for w in NEG)
    return 1 if p and not n else -1 if n and not p else 0


def articles(since_ts, until_ts):
    """cnyes tw_stock articles published in (since_ts, until_ts], fetched one day at a time."""
    out, day = [], datetime.fromtimestamp(since_ts, TPE).replace(hour=0, minute=0, second=0, microsecond=0)
    end = datetime.fromtimestamp(until_ts, TPE)
    while day <= end:
        s, p = int(day.timestamp()), 1
        while True:
            try:
                req = urllib.request.Request(URL.format(s=s, e=s + 86399, p=p), headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    it = json.loads(r.read().decode("utf-8"))["items"]
            except Exception as e:                      # noqa: BLE001
                print("鉅亨網新聞抓取失敗：", e)
                break
            for x in it.get("data", []):
                if since_ts < x["publishAt"] <= until_ts:
                    stocks = [str(z.get("code", z)) if isinstance(z, dict) else str(z) for z in (x.get("stock") or [])]
                    out.append((x["publishAt"], x.get("title", "") + " " + (x.get("summary") or ""), stocks))
            if p >= (it.get("last_page") or 1):
                break
            p += 1
            time.sleep(0.5)
        day += timedelta(days=1)
    return out


def scores(since_ts, until_ts):
    sc, n = {}, {}
    for _, text, stocks in articles(since_ts, until_ts):
        t = tone(text)
        if not t:
            continue
        for c in set(stocks):
            if len(c) == 4 and c.isdigit():
                sc[c] = sc.get(c, 0) + t
                n[c] = n.get(c, 0) + 1
    return sc, n
