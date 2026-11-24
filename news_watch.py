"""盤後即時快訊：17:00～08:30（日本時間）每 30 分鐘由 cron-job.org 觸發一次。

有下列情況就馬上寄信，不等 06:40 的開盤前提示：
  * 價格：台指期夜盤 / 那斯達克期貨 跟上次通知相比又動了 1.5% 以上；費半 3%；輝達、台積電ADR、比特幣 5%
  * 新聞：鉅亨網頭條或 Google 新聞出現重大關鍵字（輝達、黃仁勳、台積電、Fed、關稅…）
    只有新聞（價格沒大動）時，最多每 90 分鐘寄一封，避免新聞多的晚上一直寄
狀態存在 data/news_state.json（由 workflow commit），同一則新聞只寄一次。

  python news_watch.py --dry-run     # 只印出來，不寄信、不更新狀態
"""
import email.utils
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from morning_alert import TPE, UA, get_json, send

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "news_state.json")
# (key, 顯示名稱, 門檻 %)
SYMBOLS = [("TX", "台指期夜盤", 1.5), ("NQ=F", "那斯達克期貨", 1.5), ("^SOX", "費城半導體", 3.0),
           ("NVDA", "輝達", 5.0), ("TSM", "台積電ADR", 5.0), ("BTC-USD", "比特幣", 5.0)]
KEYWORDS = ["輝達", "NVIDIA", "Nvidia", "黃仁勳", "台積電", "TSMC", "聯準會", "Fed", "鮑爾", "降息", "升息", "關稅",
            "川普", "戰爭", "開戰", "制裁", "地震", "熔斷", "崩跌", "暴跌", "重挫", "大漲", "噴出", "漲停", "跌停",
            "非農", "CPI", "通膨", "衰退"]
GNEWS_QUERIES = ["輝達 OR 黃仁勳 OR 台積電", "美股 OR 聯準會 OR 關稅 OR 費半"]
NEWS_WINDOW_H = 3          # 只看最近 3 小時內發布的新聞
NEWS_COOLDOWN_MIN = 90     # 只有新聞時，兩封信至少隔 90 分鐘


def post_json(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={**UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def quote_tx():
    """台指期近月：(現價, 參考價=日盤結算)。期交所盤後行情，連不上就回 None。"""
    d = post_json("https://mis.taifex.com.tw/futures/api/getQuoteList",
                  {"MarketType": "1", "SymbolType": "F", "KindID": "1", "CID": "TXF", "ExpireMonth": "",
                   "RowSize": "全部", "PageNo": "", "SortColumn": "", "AscDesc": "A"})
    for q in d["RtData"]["QuoteList"]:
        if q.get("DispCName", "").startswith("臺指期") and q.get("CLastPrice") and q.get("CRefPrice"):
            return float(q["CLastPrice"]), float(q["CRefPrice"]), False
    return None


def quote_yahoo(sym):
    c = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=1d&interval=5m", 30)
    m = c["chart"]["result"][0]["meta"]
    # 美股還沒開盤時，報價還停在上一個交易日：那不是新消息，不拿來觸發通知
    stale = datetime.now(TPE).timestamp() - float(m.get("regularMarketTime") or 0) > 3 * 3600
    return float(m["regularMarketPrice"]), float(m["chartPreviousClose"]), stale


def quotes():
    out = {}
    for key, _, _ in SYMBOLS:
        try:
            out[key] = quote_tx() if key == "TX" else quote_yahoo(key)
        except Exception as e:                         # noqa: BLE001 — 一個來源壞掉不影響其他
            print(f"{key} 報價失敗：{e}")
            out[key] = None
    return out


def news(now, hours=NEWS_WINDOW_H):
    """回傳 [(id, 發布時間, 標題, 連結)]，只留最近 hours 小時（新到舊）。"""
    items, since = [], now - timedelta(hours=hours)
    try:
        d = get_json("https://api.cnyes.com/media/api/v1/newslist/category/headline?limit=" + ("40" if hours <= 6 else "100"), 30)
        for x in d["items"]["data"]:
            t = datetime.fromtimestamp(x["publishAt"], TPE)
            items.append((f"cnyes:{x['newsId']}", t, x["title"].strip(), f"https://news.cnyes.com/news/id/{x['newsId']}"))
    except Exception as e:                             # noqa: BLE001
        print("鉅亨網失敗：", e)
    for q in GNEWS_QUERIES:
        try:
            url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
                {"q": q + f" when:{max(1, -(-hours // 24))}d", "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"})
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                xml = r.read().decode("utf-8")
            for it in re.findall(r"<item>(.*?)</item>", xml, re.S)[:30]:
                title = html.unescape(re.search(r"<title>(.*?)</title>", it, re.S).group(1)).strip()
                link = re.search(r"<link>(.*?)</link>", it, re.S).group(1).strip()
                t = email.utils.parsedate_to_datetime(re.search(r"<pubDate>(.*?)</pubDate>", it).group(1)).astimezone(TPE)
                items.append(("g:" + re.sub(r"\s+-\s+[^-]+$", "", title), t, title, link))
        except Exception as e:                         # noqa: BLE001
            print("Google 新聞失敗：", e)
    seen, out = set(), []
    for it in sorted(items, key=lambda x: x[1], reverse=True):
        norm = re.sub(r"\W", "", it[2])[:18]           # 不同來源的同一則新聞只留一個
        if it[1] >= since and norm not in seen:
            seen.add(norm)
            out.append(it)
    return out


def important(title):
    return [k for k in KEYWORDS if k.lower() in title.lower()]


def session_key(now):
    """晚上 12:00 以後算當天，凌晨算前一天：同一個夜盤用同一組基準。"""
    return (now if now.hour >= 12 else now - timedelta(days=1)).strftime("%Y-%m-%d")


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def main(dry):
    now = datetime.now(TPE)
    st = load_state()
    if st.get("session") != session_key(now):          # 新的一晚：基準重設為前一收盤
        st = {"session": session_key(now), "ref": {}, "seen": st.get("seen", [])[-500:], "last_news_mail": ""}
    q = quotes()
    triggers, table = [], []
    for key, name, thr in SYMBOLS:
        if not q.get(key):
            table.append(f"  {name}：暫無報價")
            continue
        px, prev, stale = q[key]
        ref = st["ref"].get(key, prev)
        move, day = (px / ref - 1) * 100, (px / prev - 1) * 100
        table.append(f"  {name}：{px:,.2f}（{'上一交易日' if stale else '今日'} {day:+.2f}%）")
        if abs(move) >= thr and not stale:
            since = "前一收盤" if ref == prev else "上次通知"
            triggers.append(f"{name} 比{since}{'上漲' if move > 0 else '下跌'} {abs(move):.2f}%（現在 {px:,.2f}，今日 {day:+.2f}%）")
            st["ref"][key] = px

    fresh = [n for n in news(now) if n[0] not in set(st["seen"]) and important(n[2])]
    last_news = st.get("last_news_mail")
    cooled = not last_news or now - datetime.fromisoformat(last_news) >= timedelta(minutes=NEWS_COOLDOWN_MIN)
    send_news = bool(fresh) and (bool(triggers) or cooled)

    print(f"{now:%Y-%m-%d %H:%M} 價格觸發 {len(triggers)} 個，新的重要新聞 {len(fresh)} 則，"
          f"{'可寄新聞' if cooled else '新聞冷卻中'}")
    if not triggers and not send_news:
        if not dry:
            save(st)
        return

    lines = [f"盤後快訊｜{now:%m/%d %H:%M}（台北時間）", ""]
    if triggers:
        lines.append("【價格大動】")
        lines += [f"  ● {t}" for t in triggers]
        lines.append("")
    if send_news:
        lines.append("【重要新聞】")
        for nid, t, title, link in fresh[:8]:
            lines.append(f"  ● {t:%H:%M} {title}")
            if nid.startswith("cnyes:"):                # Google 新聞的連結太長，標題後面已經有來源
                lines.append(f"    {link}")
        lines.append("")
    lines.append("【目前行情】")
    lines += table
    lines += ["", "這封是有新消息才寄的即時通知，不是預測，也不是投資建議。",
              "（每 30 分鐘檢查一次；同一則新聞只寄一次；只有新聞時最多每 90 分鐘一封）"]
    head = triggers[0] if triggers else fresh[0][2]
    subject = f"【盤後快訊】{head[:40]}"
    print(subject + "\n\n" + "\n".join(lines))
    if dry:
        return
    send(subject, "\n".join(lines))
    if send_news:
        st["seen"] = (st["seen"] + [n[0] for n in fresh])[-500:]
        st["last_news_mail"] = now.isoformat()
    save(st)
    print("\n已寄出")


def save(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=0)


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
