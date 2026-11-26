"""開盤前提示 — runs in GitHub Actions every weekday ~05:40 Taipei (after the TAIEX futures night session closes
at 05:00 and US markets have closed). Estimates TODAY's opening range only (no close forecast: history shows
close direction is barely better than a coin flip). Sends one e-mail. No AI, no tokens.

Model (refit every run on the last ~2 years, so it never goes stale):
    open gap % of X  =  a + b x (night-session change % of TX futures)
    80% range = 10th..90th percentile of the past residuals
Secrets (GitHub repository settings -> Secrets): GMAIL_USER, GMAIL_APP_PASSWORD, MAIL_TO
Local test: python morning_alert.py --dry-run
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from notify import TPE, UA, get_json, send  # send/get_json are also imported from here by evening_report

WATCH = [c for c in os.environ.get("WATCH_CODES", "2327,4909").split(",") if c]


def finmind(dataset, data_id, start):
    d = get_json(f"https://api.finmindtrade.com/api/v4/data?dataset={dataset}&data_id={data_id}&start_date={start}")
    return pd.DataFrame(d.get("data") or [])


def twse_closed(day):
    """True when TWSE does not trade on `day` (YYYY-MM-DD)."""
    d = datetime.strptime(day, "%Y-%m-%d")
    if d.weekday() >= 5:
        return True
    try:
        h = get_json(f"https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?date={d.year}0101&response=json")
        closed = {x[0] for x in h.get("data") or [] if "開始交易" not in x[1] and "最後交易" not in x[1]}
        return day in closed
    except Exception:
        return False


def night_series(start):
    """Night-session change % per trading day D (the session that ends on the morning of D) for the front month."""
    f = finmind("TaiwanFuturesDaily", "TX", start)
    f = f[(f.close > 0) & (f.contract_date.str.len() == 6)]
    front = f.groupby(["date", "trading_session"]).contract_date.transform("min")
    f = f[f.contract_date == front]
    day = f[f.trading_session == "position"].set_index("date").close
    night = f[f.trading_session == "after_market"].set_index("date")
    rows = []
    for d, r in night.iterrows():
        prev = day[day.index < d]
        if len(prev):
            rows.append((d, (r.close / prev.iloc[-1] - 1) * 100, r.close, prev.iloc[-1]))
    return pd.DataFrame(rows, columns=["date", "night_pct", "night_close", "day_close"]).set_index("date")


def gaps(code, start):
    d = finmind("TaiwanStockPrice", code, start)
    d = d[d.close > 0].set_index("date")
    g = (d.open / d.close.shift(1) - 1) * 100
    return pd.DataFrame({"gap": g, "open": d.open, "prev": d.close.shift(1)}).dropna()


def fit(night, g):
    j = night.join(g, how="inner").dropna()
    j = j[j.index >= (datetime.now(TPE) - timedelta(days=730)).strftime("%Y-%m-%d")]
    b, a = np.polyfit(j.night_pct, j.gap, 1)
    res = j.gap - (a + b * j.night_pct)
    hit = (np.sign(a + b * j.night_pct) == np.sign(j.gap))[j.gap.abs() > 0.05].mean()
    return {"a": a, "b": b, "lo": np.percentile(res, 10), "hi": np.percentile(res, 90), "hit": hit, "n": len(j)}


def intraday(code, start, gap_est):
    """How the day usually unfolds after an opening gap like today's estimate, from this stock's own last 2 years.

    Takes the 80 past days whose opening gap was closest to `gap_est`, measures high/low/close relative to the open,
    and scales the high/low moves by recent volatility (20-day average range vs the 2-year average). Returns
    percentiles in % (high/low relative to the open; close relative to the previous close) and a few probabilities.
    """
    d = finmind("TaiwanStockPrice", code, start)
    d = d[(d.close > 0) & (d.open > 0)].set_index("date").sort_index()
    d["prev"] = d.close.shift(1)
    d = d.dropna()
    d = d[d.index >= (datetime.now(TPE) - timedelta(days=730)).strftime("%Y-%m-%d")]
    gap = (d.open / d.prev - 1) * 100
    hi = (d["max"] / d.open - 1) * 100
    lo = (d["min"] / d.open - 1) * 100
    cp = (d.close / d.prev - 1) * 100
    co = (d.close / d.open - 1) * 100
    rng =(d["max"] - d["min"]).replace(0, np.nan)
    clv = ((d.close - d["min"]) / rng).fillna(0.5)                  # 0 = closed at the day's low, 1 = at the high
    near = (gap - gap_est).abs().sort_values().index[:80]
    day_rng = (d["max"] - d["min"]) / d.prev * 100
    vol = float(np.clip(day_rng.tail(20).mean() / day_rng.mean(), 0.7, 2.0))
    return {"n": len(near), "vol": vol,
            "hi50": float(np.percentile(hi[near], 50)) * vol, "hi80": float(np.percentile(hi[near], 80)) * vol,
            "lo50": float(np.percentile(lo[near], 50)) * vol, "lo20": float(np.percentile(lo[near], 20)) * vol,
            # close measured from the OPEN (not the previous close): the neighbours' own gaps differ from today's,
            # and measuring from the previous close mixed that spread in and made the range far too wide
            # recent volatility widens the band around the middle but must not move the middle itself
            **{f"co{q}": float(np.percentile(co[near], 50) + (np.percentile(co[near], q) - np.percentile(co[near], 50)) * vol)
               for q in (10, 25, 50, 75, 90)},
            "up_vs_prev": float((cp[near] > 0).mean()), "up_vs_open": float((d.close[near] > d.open[near]).mean()),
            "close_high": float((clv[near] >= 0.8).mean()), "close_low": float((clv[near] <= 0.2).mean())}


def live_night():
    """Last night's TX front-month session from TAIFEX's quote page: (night close, day-session reference price).
    After 05:00 Taipei the after-hours session has ended, so the last price is the night close."""
    req = urllib.request.Request("https://mis.taifex.com.tw/futures/api/getQuoteList", headers={**UA, "Content-Type": "application/json"},
                                 data=json.dumps({"MarketType": "1", "SymbolType": "F", "KindID": "1", "CID": "TXF",
                                                  "ExpireMonth": "", "RowSize": "全部", "PageNo": "", "SortColumn": "",
                                                  "AscDesc": "A"}).encode())
    with urllib.request.urlopen(req, timeout=30) as r:
        q = json.loads(r.read().decode("utf-8"))["RtData"]["QuoteList"]
    for x in q:
        if x.get("DispCName", "").startswith("臺指期") and x.get("CLastPrice") and x.get("CRefPrice"):
            return float(x["CLastPrice"]), float(x["CRefPrice"])
    raise ValueError("期交所沒有台指期報價")


def us_closes():
    """Last two daily closes with the session date (US Eastern). Yahoo first: it has last night's close right after
    the US market shuts; FinMind often still shows the session before at 06:40 Taipei."""
    out = {}
    for sym, name in (("^GSPC", "標普500"), ("^IXIC", "那斯達克"), ("^SOX", "費城半導體"), ("TSM", "台積電ADR"),
                      ("NVDA", "輝達"), ("MU", "美光")):
        out[name] = None
        try:
            c = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(sym)}?range=5d&interval=1d")
            r = c["chart"]["result"][0]
            pts = [(t, v) for t, v in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if v]
            (_, p0), (t1, p1) = pts[-2], pts[-1]
            day = (datetime.utcfromtimestamp(t1) - timedelta(hours=5)).strftime("%Y-%m-%d")
            out[name] = (day, p1, (p1 / p0 - 1) * 100)
        except Exception:
            pass
    return out


def names(codes):
    try:
        d = finmind("TaiwanStockInfo", "", "2000-01-01")
        m = dict(zip(d.stock_id, d.stock_name))
        return {c: m.get(c, c).rstrip("*") for c in codes}
    except Exception:
        return {c: c for c in codes}


PRED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "morning_pred.json")   # read by the evening report


def tick(price, code=""):
    """TWSE/TPEx tick size (ETFs 00xx: 0.01 below 50, else 0.05)."""
    if code.startswith("00"):
        return 0.01 if price < 50 else 0.05
    for lim, t in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < lim:
            return t
    return 5.0


def limits(prev, code=""):
    """(limit-up, limit-down): ±10% rounded inward to the tick, the way the exchange sets them."""
    up, dn = prev * 1.1, prev * 0.9
    tu, td = tick(up, code), tick(dn, code)
    return round(np.floor(up / tu + 1e-9) * tu, 2), round(np.ceil(dn / td - 1e-9) * td, 2)


LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "pred_log.csv")
LOG_COLS = ["date", "code", "prev", "open_est", "call", "prob", "news", "open", "high", "low", "close"]
CALL_MIN_PROB = 0.70     # only say a direction when 70%+ of similar past days went that way ...
CALL_MIN_DAYS = 30       # ... and there were at least this many similar days
TRACK_MIN_CALLS = 10     # after this many judged calls, a stock whose calls hit < 55% gets its calls suspended


def read_log():
    """The prediction database: one row per stock per morning; the evening report fills open/high/low/close."""
    import csv
    try:
        with open(LOG, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def write_log(rows):
    import csv
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LOG_COLS)
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["date"], r["code"])):
            w.writerow({k: r.get(k, "") for k in LOG_COLS})


def call_hit(r):
    """Did a logged direction call come true? None when there was no call or no result yet."""
    if not r.get("call") or not r.get("close"):
        return None
    o, c, p = float(r["open"]), float(r["close"]), float(r["prev"])
    return {"高於開盤": c > o, "低於開盤": c < o, "收紅": c > p, "收黑": c < p}.get(r["call"])


def track(code, today):
    """This stock's record of direction calls before today: (judged calls, hits)."""
    hits = [call_hit(r) for r in read_log() if r["code"] == code and r["date"] < today]
    hits = [h for h in hits if h is not None]
    return len(hits), sum(hits)


def direction_call(s):
    """The one call worth making today, or None. s = intraday() stats from the nearest-gap days."""
    if s["n"] < CALL_MIN_DAYS:
        return None
    # only open→close: "a -5% open will close below yesterday" is obvious and worthless; whether the day recovers
    # from the open or keeps falling is the part nobody can see from the open alone
    cands = [("高於開盤", s["up_vs_open"]), ("低於開盤", 1 - s["up_vs_open"])]
    name, p = max(cands, key=lambda x: x[1])
    return (name, p) if p >= CALL_MIN_PROB else None


def day_lines(code, start, prev, gap_mid, preds, story_lines):
    """For one stock: a direction only when history is clear (and this stock's past calls have held up), then its news."""
    out = []
    today = preds["date"]
    cap_hi, cap_lo = limits(prev, code)
    op = min(cap_hi, max(cap_lo, prev * (1 + gap_mid / 100)))
    call = None
    try:
        s = intraday(code, start, gap_mid)
        call = direction_call(s)
        n, h = track(code, today)
        if call and n >= TRACK_MIN_CALLS and h / n < 0.55:
            out.append(f"     方向：暫停（這檔過去 {n} 次方向判斷只對 {h} 次，不夠準）")
            call = None
        elif call:
            word = {"收紅": "收盤高於昨收", "收黑": "收盤低於昨收", "高於開盤": "收盤高於開盤", "低於開盤": "收盤低於開盤"}[call[0]]
            rec = f"；這檔的方向判斷目前 {h}/{n} 次正確" if n else ""
            out.append(f"     方向：{word}（過去 {s['n']} 個開盤情況相似的日子，{call[1] * 100:.0f}% 是這樣{rec}）")
        else:
            out.append("     方向：沒有明確方向（相似的日子漲跌各半，不硬猜）")
    except Exception as e:                                # noqa: BLE001
        out.append(f"     方向：無法判斷（{e}）")
    out += story_lines or ["     消息面：昨晚到今早沒有這檔的重要新聞"]
    preds["stocks"][code] = {"prev": prev, "open": round(op, 2), "call": call[0] if call else "",
                             "prob": round(call[1], 3) if call else ""}
    return out


def log_predictions(preds):
    """Store this morning's predictions in the database (replacing any earlier run of the same day)."""
    rows = [r for r in read_log() if r["date"] != preds["date"]]
    for code, p in preds["stocks"].items():
        rows.append({"date": preds["date"], "code": code, "prev": p["prev"], "open_est": p["open"],
                     "call": p["call"], "prob": p["prob"], "news": p.get("news", "")})
    write_log(rows)


def build():
    now = datetime.now(TPE)
    today = now.strftime("%Y-%m-%d")
    if twse_closed(today):
        return None, f"{today} 台股休市，不寄信"
    start = (now - timedelta(days=800)).strftime("%Y-%m-%d")
    night = night_series(start)
    if not night.empty and night.index[-1] == today:
        last, src = night.iloc[-1], "FinMind"
    else:
        # FinMind usually posts last night's session only after 07:00-08:00. Never fall back to an older night
        # (2026-11-25: the alert used the previous night's +8.89% and forecast limit-ups on a down morning).
        try:
            px, ref = live_night()
            last, src = pd.Series({"night_pct": (px / ref - 1) * 100, "night_close": px, "day_close": ref}), "期交所即時行情"
        except Exception as e:                            # noqa: BLE001
            return None, f"昨晚的夜盤資料還拿不到（{e}），不寄信；下一個備援時間會再試"
    lines = [f"開盤前提示｜{today}（{'一二三四五'[now.weekday()]}）", ""]
    lines.append(f"【台指期夜盤】昨晚收 {last.night_close:,.0f}，相對日盤 {last.day_close:,.0f}：{last.night_pct:+.2f}%（{src}）")
    us = us_closes()
    lines.append("【美股收盤】" + "；".join(f"{k} {v[2]:+.2f}%" for k, v in us.items() if v) if any(us.values()) else "【美股收盤】資料暫缺")
    us_dates = sorted({v[0] for v in us.values() if v and v[0]})
    if us_dates:
        lines.append(f"     （美股收盤日：美東 {us_dates[-1]}）")
    lines.append("")
    nm = names(WATCH)
    # news: fetched once, scored, then explained (key points + likely impact) in one pass
    per_stock, top, ex_by_id = {}, [], {}
    try:
        from news_watch import news, stories, stock_news
        from summarize import explain, lines_for, matters
        sts = stories(news(now, 66 if now.weekday() == 0 else 18))      # Monday: the whole weekend
        per_stock = {c: v["stories"] for c, v in stock_news(now, 0, sts).items()}
        mine_ids = {id(x) for v in per_stock.values() for x in v}
        top = [x for x in sts if x["score"] >= 6 and id(x) not in mine_ids][:8]
        allst = top + [x for v in per_stock.values() for x in v]
        import summarize
        summarize.CONTEXT = (f"台指期夜盤 {last.night_pct:+.2f}%；美股：" +
                             "、".join(f"{k} {v[2]:+.2f}%" for k, v in us.items() if v))
        ex = explain(allst, {c: nm.get(c, c) for c in WATCH})
        ex_by_id = {id(x): e for x, e in zip(allst, ex["items"])}
        top = [x for x in top if matters(ex_by_id[id(x)], x)][:5]   # drop news with no clear effect on you
        if ex["overall"]:
            lines += ["【一句話重點】", f"  {ex['overall']}", ""]
        if top:
            lines.append("【昨晚重點新聞】（重點與可能影響）")
            lines += lines_for(top, {"items": [ex_by_id[id(x)] for x in top]}, link=False)
            lines.append("")
    except Exception as e:                                # noqa: BLE001 — news is a bonus, never block the alert
        print("新聞處理失敗：", e)
    lines.append("【今天開盤估計】")
    preds = {"date": today, "stocks": {}}
    for code, name in [("TAIEX", "加權指數")] + [(c, f"{c} {nm[c]}") for c in WATCH]:
        try:
            g = gaps(code, start)
            m = fit(night, g)
            prev_close = finmind("TaiwanStockPrice", code, (now - timedelta(days=10)).strftime("%Y-%m-%d"))
            prev_close = float(prev_close[prev_close.close > 0].close.iloc[-1])
            mid = m["a"] + m["b"] * last.night_pct
            lo, hi = mid + m["lo"], mid + m["hi"]
            if code != "TAIEX":                           # a stock cannot open beyond its ±10% price limit
                mid, lo, hi = (max(-10.0, min(10.0, v)) for v in (mid, lo, hi))
            fmt = (lambda v: f"{v:,.0f}") if code == "TAIEX" else (lambda v: f"{v:,.2f}")
            lu, ld = limits(prev_close, code) if code != "TAIEX" else (float("inf"), 0.0)
            at = lambda pct: min(lu, max(ld, prev_close * (1 + pct / 100)))
            tag = "（漲停價）" if at(mid) >= lu else "（跌停價）" if at(mid) <= ld else ""
            lines.append(f"  {name}：昨收 {fmt(prev_close)} → 開盤約 {fmt(at(mid))}{tag}（{mid:+.2f}%），"
                         f"8 成機率在 {fmt(at(lo))}～{fmt(at(hi))}；過去 2 年猜開盤方向 {m['hit'] * 100:.0f}% 正確")
            if code != "TAIEX":
                st = per_stock.get(code) or []
                story_lines = []
                if st:
                    story_lines.append("     消息面：")
                    story_lines += ["  " + ln for ln in lines_for(st, {"items": [ex_by_id[id(x)] for x in st]}, link=False)]
                lines += day_lines(code, start, prev_close, mid, preds, story_lines)
                dirs = [ex_by_id[id(x)]["direction"] for x in st if id(x) in ex_by_id]
                preds["stocks"][code]["news"] = ("偏多" if dirs.count("偏多") > dirs.count("偏空") else
                                                 "偏空" if dirs.count("偏空") > dirs.count("偏多") else "中性") if dirs else "無"
        except Exception as e:
            lines.append(f"  {name}：無法估計（{e}）")
    # how did yesterday's estimate do?
    try:
        g = gaps("TAIEX", start)
        m = fit(night.iloc[:-1], g.iloc[:-1])
        d = g.index[-1]
        if d in night.index:
            est = m["a"] + m["b"] * night.loc[d, "night_pct"]
            lines.append("")
            lines.append(f"【上一個交易日對答案】{d} 加權指數：估開盤 {est:+.2f}%，實際 {g.gap.iloc[-1]:+.2f}%"
                         f"（方向{'正確' if np.sign(est) == np.sign(g.gap.iloc[-1]) else '錯誤'}）")
    except Exception:
        pass
    lines += ["", "說明：開盤估計根據昨晚台指期夜盤。個股「方向」只在過去相似的日子有 7 成以上走同一邊（至少 30 次）才寫，",
              "   每次判斷都記進資料庫、收盤後對答案；某檔判斷 10 次以上命中不到 55%，就自動停用那檔的方向判斷。",
              "   不是投資建議。（由 GitHub Actions 在雲端自動產生，電腦關機也會寄出）"]
    try:
        with open(PRED, "w", encoding="utf-8") as f:
            json.dump(preds, f, ensure_ascii=False, indent=1)
    except OSError as e:
        print("預測沒存到：", e)
    LAST_PREDS.clear()
    LAST_PREDS.update(preds)
    return f"【開盤前提示】{today} 加權指數夜盤 {last.night_pct:+.2f}%", "\n".join(lines)


LAST_PREDS = {}          # filled by build(); written to the prediction database only when the mail really goes out






SENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "morning_sent.txt")
# committed by the workflow; the schedule fires several times a morning (GitHub delays or skips some),
# so every run after the first successful one stops here


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    today = datetime.now(TPE).strftime("%Y-%m-%d")
    if not dry and "--force" not in sys.argv and os.path.exists(SENT):
        with open(SENT, encoding="utf-8") as f:
            if f.read().strip() == today:
                print(f"{today} 的開盤前提示已經寄過，不重複寄")
                sys.exit(0)
    subject, body = build()
    if subject is None:
        print(body)
        sys.exit(0)
    if "--force" in sys.argv:                             # a manual resend: say so, so the reader knows which one counts
        subject = "【更正重寄】" + subject
        body = "（這封取代今天稍早的開盤前提示，以這封為準）\n\n" + body
    print(subject + "\n\n" + body)
    if not dry:
        send(subject, body)
        with open(SENT, "w", encoding="utf-8") as f:
            f.write(today)
        if LAST_PREDS.get("stocks"):
            log_predictions(LAST_PREDS)
        print("\n已寄出")
