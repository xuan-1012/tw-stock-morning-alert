"""盤後快訊：週一到週五 17:00～08:45（日本時間）每 15 分鐘由 cron-job.org 觸發一次。

2026-12-16 起：晚上只有「觀察股本身的重大消息」才馬上寄。大盤新聞、美國經濟數據、價格大動
都不在晚上寄，改由早上 6:40 的開盤前提示（morning_alert.py）一次整理。

目標是「少而準、要快」：不是有關鍵字就寄，而是幫每則新聞打分數，夠重要才馬上寄。
  分數 =  主角（輝達、台積電、川普、Fed、比特幣…）            +2
        + 重大動作字眼（宣布、暴跌、關稅、制裁、漲停、回歸…）  +3
        + 牽涉兩個以上主角 +1；有具體數字（31%、3310 點）+1；即時／快訊／驚爆 +1
        + 多家媒體同時報導（每多一家 +1，最多 +3）
        + 同一時間價格也大動                                  +2
        − 理財文、分析文、懶人包、問句標題                     −4
  分數 ≥ 6 才寄；同一件事（相似標題）或同一個主題（同樣的主角＋動作）只寄一次。
價格：台指期夜盤 / 那斯達克期貨 跟上次通知相比又動 1.5%；費半 3%；比特幣 3%；輝達、台積電ADR 5%，也會馬上寄。
只用標準函式庫（不裝 pandas），每次執行只要幾秒。

  python news_watch.py --dry-run         # 只印出來，不寄信、不更新狀態
  python news_watch.py --dry-run --all   # 也印出每件事的分數，方便調整
"""
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from notify import TPE, UA, get_json, send

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "news_state.json")
SYMBOLS = [("TX", "台指期夜盤", 1.5), ("NQ=F", "那斯達克期貨", 1.5), ("^SOX", "費城半導體", 3.0),
           ("NVDA", "輝達", 5.0), ("TSM", "台積電ADR", 5.0), ("BTC-USD", "比特幣", 3.0)]
ENTITY = ["輝達", "nvidia", "黃仁勳", "jensen", "台積電", "tsmc", "川普", "trump", "聯準會", "fed ", "鮑爾", "powell",
          "比特幣", "bitcoin", "以太", "ether", "加密貨幣", "crypto", "美光", "micron", "amd", "蘋果", "apple", "微軟",
          "microsoft", "openai", "習近平", "中國", "china", "關稅", "tariff", "美股", "nasdaq", "s&p", "費半", "台股",
          "央行", "白宮", "white house", "伊朗", "以色列", "俄羅斯", "烏克蘭"]
ACTION = ["宣布", "announce", "暴跌", "plunge", "崩", "crash", "重挫", "tumble", "暴漲", "soar", "surge", "狂飆", "飆漲",
          "噴出", "漲停", "跌停", "禁令", "ban ", "制裁", "sanction", "降息", "rate cut", "升息", "rate hike",
          "跌破", "突破", "創新高", "創新低", "大關", "record high", "加徵", "課徵", "預告", "鬆綁", "撤銷", "急撤",
          "威脅", "threat", "impose", "回歸", "辭職", "resign", "破產", "bankrupt", "駭客", "hack", "開戰", "war ", "停火", "ceasefire",
          "地震", "earthquake", "熔斷", "收購", "acquire", "財報", "earnings", "調查", "probe", "下修", "上修",
          "guidance", "開除", "fired", "急殺", "閃崩", "緊急", "emergency", "簽署", "signs", "行政命令", "executive order",
          # 個股常見的重大消息（觀察名單的股票特別需要）
          "營收", "獲利", "eps", "接單", "訂單", "大單", "減資", "增資", "處置", "注意股", "合併", "下市", "股利",
          "併購", "停牌", "暫停交易", "董事長", "罰"]
NOISE = ["基金", "法說", "專欄", "理財", "盤前分析", "盤後分析", "影音", "直播", "推薦", "飆股", "揭", "如何", "怎麼",
         "？", "?", "懶人包", "一文", "解析", "觀點", "教你", "必看", "存股", "配息", "抽籤", "優惠", "opinion", "analysis",
         "how to", "what to know", "explained", "下一波", "主流股出列", "這檔", "這些", "學堂", "鎖定", "prediction",
         "scandal", "could", "can still", "here's", "掃描",
         # 論壇、網友、八卦文：有提到股票，但不是會影響股價的消息
         "爆料同學會", "熱門話題", "網友", "網笑", "網曝", "朋友", "韭菜", "崩潰", "吵架", "仇人", "心軟", "全砍", "爛死"]
# 美國重要經濟數據（非農、CPI、利率決議…）：一公布就必寄，不靠一般分數
MACRO = ["非農", "nonfarm", "payroll", "就業報告", "jobs report", "失業率", "unemployment rate", "cpi", "消費者物價",
         "通膨數據", "pce", "利率決議", "fomc", "fed decision", "rate decision", "gdp"]
RESULT = ["公布", "出爐", "預期", "不如", "優於", "低於", "高於", "意外", "減少", "增加", "下降", "上升", "維持",
          "降息", "升息", "forecast", "expected", "fell", "rose", "beat", "miss", "unchanged", "decline", "rise",
          "jump", "drop", "rate cut", "rate hike", "holds"]
MACRO_GROUP = {"非農": "非農", "nonfarm": "非農", "payroll": "非農", "就業報告": "非農", "jobs report": "非農",
               "失業率": "非農", "unemployment rate": "非農", "cpi": "CPI", "消費者物價": "CPI", "通膨數據": "CPI",
               "pce": "CPI", "利率決議": "利率", "fomc": "利率", "fed decision": "利率", "rate decision": "利率",
               "gdp": "GDP"}
PREVIEW = ["即將", "料將", "將支撐", "將支持", "預計將", "公布前", "前瞻", "ahead of", "what to expect", "could", "will "]
URGENT = ["即時", "快訊", "突發", "驚爆", "breaking", "just in"]
MAGNITUDE = re.compile(r"\d+(\.\d+)?\s*(%|％|點|萬美元|美元大關|倍)")
STOP = {"the", "and", "for", "with", "from", "that", "this", "after", "over", "into", "its", "are", "was", "has", "will"}
QUERIES = [("輝達 OR 黃仁勳 OR 台積電 OR 美光", "zh"), ("川普 OR 關稅 OR 聯準會 OR 鮑爾", "zh"),
           ("比特幣 OR 加密貨幣 OR 以太幣", "zh"), ("Nvidia OR TSMC OR \"Jensen Huang\"", "en"),
           ("Trump tariff OR Fed OR Powell", "en"), ("bitcoin OR crypto", "en"),
           ("非農 OR CPI OR 失業率 OR 利率決議", "zh"), ("\"jobs report\" OR payrolls OR CPI OR FOMC", "en")]
WINDOW_H = 3               # 只看最近 3 小時發布的新聞
SEND_SCORE = 6
WATCH = [c.strip() for c in os.environ.get("WATCH_CODES", "2327,4909").split(",") if c.strip()]


def watch_names():
    """觀察名單 {代號: 名稱}。用 FinMind 的股票清單（標準函式庫就能讀），失敗就只用代號。"""
    try:
        d = get_json("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo", 60)
        m = {x["stock_id"]: x["stock_name"].rstrip("*") for x in d.get("data", [])}
        return {c: m.get(c, c) for c in WATCH}
    except Exception as e:                             # noqa: BLE001
        print("觀察名單名稱失敗：", e)
        return {c: c for c in WATCH}


MINE = watch_names()       # 你的觀察股：標題提到就 +4，並另外搜尋它們的新聞


# ---------------------------------------------------------------- 價格
def post_json(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={**UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def quote_tx():
    """台指期近月：(現價, 參考價=日盤結算, 是否過時)。期交所盤後行情。"""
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
    # 美股還沒開盤時報價停在上一個交易日：那不是新消息，不拿來觸發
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


# ---------------------------------------------------------------- 新聞
def news(now, hours=WINDOW_H):
    """[(id, 發布時間, 標題, 連結, 來源)]，只留最近 hours 小時，新到舊。"""
    items, since = [], now - timedelta(hours=hours)
    seen_ids = set()
    for cat in ("headline", "tw_stock"):              # 頭條 + 台股新聞（個股消息多在這裡）
        try:
            d = get_json(f"https://api.cnyes.com/media/api/v1/newslist/category/{cat}?limit="
                         + ("40" if hours <= 6 else "100"), 30)
            for x in d["items"]["data"]:
                if x["newsId"] in seen_ids:
                    continue
                seen_ids.add(x["newsId"])
                # 鉅亨網的新聞自帶 3 點重點摘要（summary）和相關股票代號（stock），不用點進去看
                summ = html.unescape(re.sub(r"<[^>]+>", "", x.get("summary") or "")).replace("\r", "")
                stocks = [str(s.get("code", s)) if isinstance(s, dict) else str(s) for s in (x.get("stock") or [])]
                items.append((f"cnyes:{x['newsId']}", datetime.fromtimestamp(x["publishAt"], TPE), x["title"].strip(),
                              f"https://news.cnyes.com/news/id/{x['newsId']}", "鉅亨網",
                              {"summary": [s.strip() for s in summ.split("\n") if s.strip()][:3], "stocks": stocks}))
        except Exception as e:                         # noqa: BLE001
            print(f"鉅亨網（{cat}）失敗：", e)
    days = max(1, -(-hours // 24))
    mine_q = " OR ".join(f'"{n}"' for n in MINE.values() if n and not n.isdigit())
    for i, (q, lang) in enumerate(QUERIES + ([(mine_q, "zh")] if mine_q else [])):
        loc = {"hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"} if lang == "zh" else {"hl": "en-US", "gl": "US", "ceid": "US:en"}
        if i:
            time.sleep(1.5)                            # Google 查太快會回 429（太多請求）
        try:
            url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": f"{q} when:{days}d", **loc})
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                xml = r.read().decode("utf-8")
            for it in re.findall(r"<item>(.*?)</item>", xml, re.S)[:40]:
                title = html.unescape(re.search(r"<title>(.*?)</title>", it, re.S).group(1)).strip()
                src = re.search(r"<source[^>]*>(.*?)</source>", it, re.S)
                src = html.unescape(src.group(1)).strip() if src else ""
                title = re.sub(r"\s+-\s+" + re.escape(src) + r"$", "", title) if src else title
                link = re.search(r"<link>(.*?)</link>", it, re.S).group(1).strip()
                t = email.utils.parsedate_to_datetime(re.search(r"<pubDate>(.*?)</pubDate>", it).group(1)).astimezone(TPE)
                items.append(("g:" + title[:60], t, title, link, src, {"summary": [], "stocks": []}))
        except Exception as e:                         # noqa: BLE001
            print(f"Google 新聞（{q}）失敗：", e)
    return sorted([x for x in items if x[1] >= since], key=lambda x: x[1], reverse=True)


def grams(title):
    """中文：兩個字一組；英文：一個單字一組（英文用字母兩兩一組會把不相干的標題誤判成同一件事）。"""
    t = title.lower()
    if len(re.findall(r"[一-鿿]", t)) >= 4:
        s = re.sub(r"[\W_]+", "", t)
        return {s[i:i + 2] for i in range(len(s) - 1)} or {s}
    return {w for w in re.findall(r"[a-z0-9$]+", t) if len(w) >= 3 and w not in STOP} or {t}


def similar(a, b):
    return len(a & b) / max(1, min(len(a), len(b))) >= 0.5


def has(words, title):
    t = " " + title.lower() + " "
    return [w for w in words if w in t]


def stories(items, price_moved=False):
    """把相似標題合成同一件事，打分數。回傳 [dict]，分數高到低。"""
    clusters = []
    for it in sorted(items, key=lambda x: x[1]):      # 舊到新：第一則就是最早報的
        g = grams(it[2])
        for c in clusters:
            if similar(g, c["g"]):
                c["items"].append(it)
                c["sources"].add(it[4])
                break
        else:
            clusters.append({"g": g, "items": [it], "sources": {it[4]}})
    out = []
    for c in clusters:
        first = c["items"][0]
        text = " ".join(x[2] for x in c["items"])
        ent, act, noise = has(ENTITY, text), has(ACTION, text), has(NOISE, first[2])
        extra = next((x[5] for x in c["items"] if len(x) > 5 and x[5].get("summary")), {"summary": [], "stocks": []})
        tagged = {s for x in c["items"] if len(x) > 5 for s in x[5].get("stocks", [])}   # 鉅亨網標的相關股票
        mine = [f"{c_} {n}" for c_, n in MINE.items()
                if (n and not n.isdigit() and n in text) or re.search(rf"(?<!\d){c_}(?!\d)", text) or c_ in tagged]
        score = ((3 if len(ent) >= 2 else 2) if ent else 0) + (3 if act else 0) \
            + (1 if MAGNITUDE.search(text) else 0) + (1 if has(URGENT, text) else 0) \
            + min(3, len(c["sources"]) - 1) + (2 if price_moved and ent else 0) - (4 if noise else 0) \
            + (4 if mine else 0)
        macro = has(MACRO, first[2]) if has(RESULT, first[2]) and not has(PREVIEW, first[2]) else []
        if macro:                                     # 數據已公布：必寄；同一天同一種數據只寄一次
            score = max(score, SEND_SCORE) + 6
        out.append({"score": score, "time": first[1], "latest": c["items"][-1][1], "title": first[2], "mine": mine,
                    "link": first[3], "source": first[4], "n": len(c["sources"]), "g": c["g"],
                    "kw": (["MACRO", MACRO_GROUP[macro[0].strip()], f"{first[1]:%Y-%m-%d}"] if macro
                           else sorted({w.strip() for w in ent + act})),
                    "why": "、".join(dict.fromkeys(w.strip() for w in ent[:2] + act[:2])),
                    "summary": extra["summary"], "stocks": sorted(tagged)})
    return sorted(out, key=lambda s: (s["score"], s["latest"]), reverse=True)


POS = ["漲停", "大漲", "創新高", "暴增", "倍增", "成長", "接單", "訂單", "大單", "上修", "調升", "利多", "強攻", "噴",
       "亮燈", "買超", "擴產", "轉盈", "獲利", "旺"]
NEG = ["跌停", "重挫", "大跌", "下修", "調降", "虧損", "利空", "賣超", "處置", "注意股", "減資", "衰退", "示警", "砍",
       "出清", "崩", "下殺", "翻黑", "疲弱", "降評"]


def stock_news(now, hours, sts=None):
    """給開盤前提示用：每檔觀察股這段期間的新聞（最多 2 則，一則新聞只算給一檔，避免重複）。
    sts：已經抓好打好分的 stories()，給了就不再重抓（Google 查太多次會被擋）。"""
    out = {c: {"stories": [], "pos": 0, "neg": 0} for c in MINE}
    used = set()
    for s in sts if sts is not None else stories(news(now, hours)):
        if not s["mine"] or s["score"] < 4 or has(NOISE, s["title"]) or id(s) in used:   # 論壇、網友貼文不算消息面
            continue
        for tag in s["mine"]:
            c = tag.split()[0]
            if c in out and len(out[c]["stories"]) < 2 and id(s) not in used:
                used.add(id(s))
                out[c]["stories"].append(s)
                out[c]["pos"] += len(has(POS, s["title"]))
                out[c]["neg"] += len(has(NEG, s["title"]))
    return out


def top_stories(now, hours, n=6):
    """給開盤前提示用：這段期間最重要的幾件事。"""
    return [s for s in stories(news(now, hours)) if s["score"] >= 3][:n]


# ---------------------------------------------------------------- 主流程
def session_key(now):
    return (now if now.hour >= 12 else now - timedelta(days=1)).strftime("%Y-%m-%d")


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=0)


def main(dry, show_all=False):
    now = datetime.now(TPE)
    st = load_state()
    if st.get("session") != session_key(now):          # 新的一晚：價格基準重設為前一收盤
        st = {"session": session_key(now), "ref": {}, "sent": st.get("sent", [])[-300:],
              "themes": st.get("themes", [])[-100:]}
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

    sent = [set(s) for s in st.get("sent", [])]
    all_stories = stories(news(now), price_moved=bool(triggers))
    if show_all:
        for s in all_stories[:40]:
            print(f"{s['score']:>3} {s['n']}家 {s['time']:%H:%M} {s['title'][:70]}")
    themes = [set(k) for k in st.get("themes", [])]   # 已寄過的主題（主角＋動作字）
    hot = []
    for s in all_stories:
        if s["score"] < SEND_SCORE or any(similar(s["g"], g) for g in sent):
            continue
        kw = set(s["kw"])
        if any(len(kw & t) >= 3 or (kw == t and len(kw) >= 2) for t in themes + [set(h["kw"]) for h in hot]):
            continue                                   # 同一個主題換個標題又出現：不重複寄
        hot.append(s)
    hot = [s for s in hot if s.get("mine")]            # 晚上只寄觀察股的重大消息；其他的整理進早上那封
    if triggers:
        print("價格大動（不寄，早上信會整理）：", "；".join(triggers))
    triggers = []
    print(f"{now:%Y-%m-%d %H:%M} 價格觸發 {len(triggers)} 個，重要新聞 {len(hot)} 則（共 {len(all_stories)} 件事）")
    if not triggers and not hot:
        if not dry:
            save(st)
        return

    lines = [f"盤後快訊｜{now:%m/%d %H:%M}（台北時間）", ""]
    ex = {"items": [], "overall": ""}
    if hot:
        from summarize import explain, matters
        ex = explain(hot[:8], MINE)
        keep = [(s, x) for s, x in zip(hot[:8], ex["items"]) if matters(x, s) or "MACRO" in s["kw"]][:5]   # no-effect news is not worth a mail
        hot = [s for s, _ in keep]
        ex = {"items": [x for _, x in keep], "overall": ex["overall"]}
    if not triggers and not hot:
        if not dry:
            save(st)
        return
    if hot:
        from summarize import lines_for
        key = [(s, x) for s, x in zip(hot[:5], ex["items"])
               if "MACRO" in s["kw"] or s.get("mine") or x.get("direction") in ("偏多", "偏空")]
        if key:                                        # 真的重要才用粗體放最上面；不重要的就不加粗
            lines.append("**【先看重點】**")
            if ex["overall"]:
                lines.append(f"**{ex['overall']}**")
            for s, x in key:
                tag = "、".join(s.get("mine") or []) or "大盤"
                lines.append(f"**● {s['title'][:40]}｜{x.get('direction') or '中性'}（{tag}）**")
            lines += ["", "──────── 以下是完整內容 ────────", ""]
        elif ex["overall"]:
            lines += ["【一句話重點】", f"  {ex['overall']}", ""]
        lines.append("【重要新聞】（重點與可能影響）")
        lines += lines_for(hot[:5], ex)
        lines.append("")
    if triggers:
        if not hot:
            lines = lines[:2] + ["**【先看重點】** **" + "；".join(triggers) + "**", ""] + lines[2:]
        lines.append("【價格大動】")
        lines += [f"  ● {t}" for t in triggers]
        lines.append("")
    lines.append("【目前行情】")
    lines += table
    lines += ["", "晚上只在觀察股有重大消息時才寄；其他新聞早上 6:40 那封一起整理。這是通知，不是預測，也不是投資建議。"]
    subject = "【快訊】" + (hot[0]["title"] if hot else triggers[0])[:45]
    print(subject + "\n\n" + "\n".join(lines))
    if dry:
        return
    send(subject, "\n".join(lines))
    st["sent"] = (st.get("sent", []) + [sorted(s["g"]) for s in hot])[-300:]
    st["themes"] = (st.get("themes", []) + [s["kw"] for s in hot])[-100:]
    save(st)
    print("\n已寄出")


if __name__ == "__main__":
    main("--dry-run" in sys.argv, "--all" in sys.argv)
