"""新聞 → 重點摘要 + 可能影響（大盤、你的觀察股）。

有 GitHub Secret GEMINI_API_KEY（免費）或 ANTHROPIC_API_KEY 時，由 AI 讀新聞寫重點與影響判讀；都沒有就用規則版：
鉅亨網自帶的 3 點重點 + 依關鍵字對應的產業／大盤影響。兩種輸出格式一樣，寄信程式不用分辨。

  explain(stories, watch) -> {"items": [{"points": [...], "impact": "...", "direction": "偏多|偏空|中性"}, ...],
                              "overall": "整體判讀（一兩句），規則版是空字串"}
  stories: news_watch.stories() 的結果（要有 title / summary / mine / source）
  watch:   {代號: 名稱}
"""
import json
import os
import re

MODEL = os.environ.get("NEWS_MODEL", "claude-opus-5-5")

SECTORS = {
    "AI／半導體": ["輝達", "nvidia", "黃仁勳", "ai", "伺服器", "台積電", "tsmc", "半導體", "晶片", "費半", "美光",
                "micron", "記憶體", "hbm", "先進封裝", "cowos"],
    "被動元件": ["被動元件", "mlcc", "國巨", "華新科", "電容", "電阻"],
    "總經／資金": ["聯準會", "fed", "鮑爾", "powell", "降息", "升息", "通膨", "cpi", "非農", "央行", "利率", "美債"],
    "貿易／政策": ["關稅", "tariff", "川普", "trump", "制裁", "禁令", "出口管制", "白宮", "行政命令"],
    "加密貨幣": ["比特幣", "bitcoin", "以太", "加密貨幣", "crypto"],
    "地緣政治": ["戰爭", "開戰", "伊朗", "以色列", "俄羅斯", "烏克蘭", "習近平", "地震", "停火"],
}
MARKET_WIDE = {"AI／半導體", "總經／資金", "貿易／政策", "地緣政治"}   # 這些題材通常會牽動整個台股
ELECTRONIC = {"AI／半導體", "被動元件"}
POS = ["漲停", "大漲", "創新高", "暴增", "成長", "接單", "訂單", "上修", "調升", "利多", "強攻", "噴", "亮燈", "買超",
       "擴產", "轉盈", "降息", "鬆綁", "回歸", "停火", "soar", "surge", "record", "beat", "cut rates"]
NEG = ["跌停", "重挫", "大跌", "下修", "調降", "虧損", "利空", "賣超", "處置", "減資", "衰退", "示警", "崩", "下殺",
       "升息", "關稅", "制裁", "禁令", "開戰", "plunge", "crash", "tumble", "miss", "hike", "ban"]


def _has(words, text):
    t = text.lower()
    return [w for w in words if w in t]


def _rules(stories, watch):
    items = []
    for s in stories:
        text = s["title"] + " " + " ".join(s.get("summary") or [])
        secs = [k for k, ws in SECTORS.items() if _has(ws, text)]
        pos, neg = len(_has(POS, text)), len(_has(NEG, text))
        direction = "偏多" if pos > neg else "偏空" if neg > pos else "中性"
        parts = []
        if MARKET_WIDE & set(secs):
            parts.append(f"大盤{direction if direction != '中性' else '方向不明'}（{'、'.join(s_ for s_ in secs if s_ in MARKET_WIDE)}題材）")
        direct = [m.split()[1] if len(m.split()) > 1 else m for m in s.get("mine") or []]
        if direct:
            parts.append(f"直接提到你的觀察股：{'、'.join(direct)}")
        elif ELECTRONIC & set(secs) and watch:
            parts.append("電子類股可能跟著動，你的觀察股多屬電子供應鏈")
        if not parts:
            parts.append("對大盤和你的觀察股沒有明顯直接影響")
        points = list(s.get("summary") or [])
        items.append({"points": points, "impact": "；".join(parts), "direction": direction})
    return {"items": items, "overall": ""}


SYSTEM = """你是台股新聞分析助理，讀者是一位台灣散戶，用繁體中文、口語、精簡。
每則新聞請給：
- points：2～3 點重點，每點一句話，講事實與數字，不要重複標題
- impact：對「台股大盤」和「讀者的觀察股」可能的影響，一到兩句；只講有根據的連結（同產業、供應鏈、資金面），
  沒有明顯關聯就直接說「對大盤和你的觀察股影響不大」，不要硬湊
- direction：對台股的短線方向判讀 偏多／偏空／中性
最後 overall：把所有新聞合起來，用一兩句話說今天台股最需要注意的事。
不要給買賣建議，不要寫目標價，不確定就說不確定。
如果有提供「市場已經反應」（例如台指期夜盤、美股收盤漲跌），昨晚的新聞多半已經反映在這些價格裡：
overall 和 direction 要跟這些實際價格一致，不要只憑新聞標題就說大盤會大跌或大漲。"""
CONTEXT = ""   # set by the morning alert: what prices already did overnight, so the notes don't contradict them

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "integer"},
                           "points": {"type": "array", "items": {"type": "string"}},
                           "impact": {"type": "string"},
                           "direction": {"type": "string", "enum": ["偏多", "偏空", "中性"]}},
            "required": ["id", "points", "impact", "direction"], "additionalProperties": False}},
        "overall": {"type": "string"},
    },
    "required": ["items", "overall"],
    "additionalProperties": False,
}


def _claude(stories, watch):
    import anthropic                                   # only needed when the key is set
    client = anthropic.Anthropic()
    payload = {"市場已經反應": CONTEXT, "觀察股": [f"{c} {n}" for c, n in watch.items()],
               "新聞": [{"id": i, "標題": s["title"], "來源": s.get("source", ""), "時間": s["time"].strftime("%m/%d %H:%M"),
                        "內文重點": s.get("summary") or []} for i, s in enumerate(stories)]}
    resp = client.messages.create(
        model=MODEL, max_tokens=8000, system=SYSTEM,
        messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
    )
    data = json.loads(next(b.text for b in resp.content if b.type == "text"))
    by_id = {x["id"]: x for x in data["items"]}
    base = _rules(stories, watch)["items"]               # fill any story the model skipped
    items = [by_id.get(i, base[i]) for i in range(len(stories))]
    return {"items": items, "overall": data.get("overall", "")}


GEMINI_MODELS = [m for m in (os.environ.get("GEMINI_MODEL"), "gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash") if m]


def _gemini_available():
    """Model names this key can use right now (Google renames models over time): flash models first, then others."""
    import urllib.request
    try:
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                     headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
        with urllib.request.urlopen(req, timeout=30) as r:
            models = json.loads(r.read().decode("utf-8")).get("models", [])
    except Exception as e:                              # noqa: BLE001
        print("Gemini 模型清單讀取失敗：", e)
        return []
    names = [m["name"].split("/", 1)[-1] for m in models
             if "generateContent" in m.get("supportedGenerationMethods", [])
             and not any(w in m["name"] for w in ("embedding", "image", "tts", "audio", "live", "vision"))]
    flash = [n for n in names if "flash" in n and "lite" not in n]
    return list(dict.fromkeys(flash + [n for n in names if "flash" in n] + names))[:8]


def _gemini(stories, watch):
    """Free: Google Gemini API (key from aistudio.google.com, no card). The free daily quota is far above our
    ~10-20 calls a day. Tries a few model names in case one is retired."""
    import urllib.error
    import urllib.request
    payload = {"市場已經反應": CONTEXT, "觀察股": [f"{c} {n}" for c, n in watch.items()],
               "新聞": [{"id": i, "標題": s["title"], "來源": s.get("source", ""), "時間": s["time"].strftime("%m/%d %H:%M"),
                        "內文重點": s.get("summary") or []} for i, s in enumerate(stories)]}
    body = {"systemInstruction": {"parts": [{"text": SYSTEM + "\n只回傳 JSON，格式：" + json.dumps(
                {"items": [{"id": 0, "points": ["…"], "impact": "…", "direction": "偏多|偏空|中性"}], "overall": "…"},
                ensure_ascii=False)}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    last = []
    avail = _gemini_available()                          # what this key can use today, flash models first
    order = ([os.environ["GEMINI_MODEL"]] if os.environ.get("GEMINI_MODEL") else []) + avail + \
        [m for m in GEMINI_MODELS if m not in avail]
    for model in dict.fromkeys(order):
        b = dict(body)
        if "2.5" in model or "latest" in model:         # skip the slow "thinking" step: short news notes don't need it
            b["generationConfig"] = {**body["generationConfig"], "thinkingConfig": {"thinkingBudget": 0}}
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=json.dumps(b, ensure_ascii=False).encode("utf-8"),
            headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                out = json.loads(r.read().decode("utf-8"))
            data = json.loads(out["candidates"][0]["content"]["parts"][0]["text"])
            break
        except urllib.error.HTTPError as e:
            last.append(f"{model}: HTTP {e.code}")
            if e.code in (401, 403):                      # bad key: other model names will not help
                raise RuntimeError("; ".join(last)) from e
        except Exception as e:                          # noqa: BLE001 — timeout / odd reply: try the next model
            last.append(f"{model}: {type(e).__name__}")
    else:
        raise RuntimeError(f"Gemini 都失敗（{'; '.join(last)}）")
    print(f"Gemini 判讀：{model}")
    base = _rules(stories, watch)["items"]
    by_id = {}
    for x in data.get("items", []):
        try:
            d = x.get("direction") if x.get("direction") in ("偏多", "偏空", "中性") else "中性"
            by_id[int(x["id"])] = {"points": [str(p) for p in x.get("points", [])][:3], "impact": str(x.get("impact", "")),
                                   "direction": d}
        except (KeyError, ValueError, TypeError):
            continue
    return {"items": [by_id.get(i, base[i]) for i in range(len(stories))], "overall": str(data.get("overall", ""))}


def explain(stories, watch):
    """Claude if ANTHROPIC_API_KEY is set; otherwise free Gemini if GEMINI_API_KEY is set; otherwise rules."""
    if not stories:
        return {"items": [], "overall": ""}
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return _claude(stories, watch)
        except Exception as e:                          # noqa: BLE001 — never block the mail
            print("Claude 摘要失敗：", e)
    if os.environ.get("GEMINI_API_KEY"):
        try:
            return _gemini(stories, watch)
        except Exception as e:                          # noqa: BLE001
            print("Gemini 摘要失敗，改用規則版：", e)
    return _rules(stories, watch)


def matters(x, s=None):
    """False for news the explanation itself says has no clear effect on the market or the watch stocks."""
    if s is not None and s.get("mine"):
        return True
    if re.search(r"對大盤和你的觀察股(都)?(影響不大|沒有明顯|無明顯|無直接)", x["impact"]):
        return False                                    # the note itself says: affects neither
    if x.get("direction") in ("偏多", "偏空"):           # moves the market even if not your stocks: keep
        return True
    return not any(w in x["impact"] for w in ("影響不大", "沒有明顯", "無明顯", "方向不明", "無直接"))


def lines_for(stories, ex, link=True):
    """Mail lines: title, then 重點 bullets, then 可能影響."""
    out = []
    for s, x in zip(stories, ex["items"]):
        out.append(f"  ● {s['time']:%m/%d %H:%M} {s['title']}（{s.get('source', '')}）")
        for p in x["points"][:3]:
            out.append(f"     ・{p}")
        out.append(f"     → 可能影響（{x['direction']}）：{x['impact']}")
        if link and str(s.get("link", "")).startswith("https://news.cnyes.com"):
            out.append(f"     {s['link']}")
    return out


if __name__ == "__main__":                              # cloud self-test: explain the current top stories, print only
    from datetime import datetime
    from news_watch import MINE, news, stories
    from notify import TPE
    sts = [s for s in stories(news(datetime.now(TPE), 12)) if s["score"] >= 6][:5]
    ex = explain(sts, MINE)
    print("整體：", ex["overall"])
    print("\n".join(lines_for(sts, ex)))
