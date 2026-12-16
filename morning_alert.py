"""開盤前提示 — triggered by cron-job.org at 06:40 Taipei (backup 07:10). One e-mail. Local test: --dry-run

Open estimate (refit every run on the last ~2 years):  open gap % = a + b x (TX futures night-session change %),
shown as a point estimate with the typical (median absolute) error.
Close direction vs yesterday's close: logistic model in data/close_model.json, fitted on 5 years of every liquid
TW stock (research/close_dir_model.py, train_close_model.py); always gives 收紅/收黑 with an honest probability.
Secrets: GMAIL_USER, GMAIL_APP_PASSWORD, MAIL_TO (+ optional GEMINI_API_KEY for news summaries).
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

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
    return {"a": a, "b": b, "lo": np.percentile(res, 10), "hi": np.percentile(res, 90), "hit": hit, "n": len(j),
            "mae": float(np.median(np.abs(res)))}             # typical miss: half the days land closer than this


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


def to_tick(price, code=""):
    """Round an estimate to a price the stock can actually trade at (36.72 -> 36.70, 403.27 -> 403.50)."""
    t = tick(price, code)
    return round(round(price / t) * t, 2)


def limits(prev, code=""):
    """(limit-up, limit-down): ±10% rounded inward to the tick, the way the exchange sets them."""
    up, dn = prev * 1.1, prev * 0.9
    tu, td = tick(up, code), tick(dn, code)
    return round(np.floor(up / tu + 1e-9) * tu, 2), round(np.ceil(dn / td - 1e-9) * td, 2)


LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "pred_log.csv")
LOG_COLS = ["date", "code", "prev", "open_est", "call", "prob", "news", "open", "high", "low", "close", "z0", "gw"]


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


def live_record(today, last=40):
    """The last `last` judged direction calls across all stocks: (judged, hits)."""
    rows = sorted((r for r in read_log() if r["date"] < today), key=lambda r: r["date"])
    hits = [h for h in (call_hit(r) for r in rows) if h is not None][-last:]
    return len(hits), sum(hits)


PAUSE_BELOW = 0.55         # live hit rate under this over the last 40 calls -> stop showing direction calls


def track(code, today):
    """This stock's record of direction calls before today: (judged calls, hits)."""
    hits = [call_hit(r) for r in read_log() if r["code"] == code and r["date"] < today]
    hits = [h for h in hits if h is not None]
    return len(hits), sum(hits)


MODEL = json.loads((Path(__file__).resolve().parent / "data" / "close_model.json").read_text(encoding="utf-8"))


def honest(kind, prob, hot):
    """How often this kind of call was actually right out of sample (2025-02..2026-11), by confidence bucket and by
    hot / normal stock. The raw model probability overstates it on hot names (watchlist 2026-11-27..12-02: 5/16)."""
    m = MODEL.get(kind) or {}
    rows = (m.get("calib") or {}).get("hot" if hot else "normal")
    if not rows:
        return prob
    for lo, hi, hit in zip(MODEL["edges"][:-1], MODEL["edges"][1:], rows):
        if lo <= prob < hi:
            return hit if hit is not None else prob
    return prob


def direction_call(code, night_pct):
    """Close direction vs yesterday's close from a logistic model fitted on 5 years of every liquid TW stock
    (research/train_close_model.py). Before the open it uses only what is known at 06:40; the page re-scores it after
    09:00 with today's opening gap ("open" model: 65% out of sample vs 57-59% before the open).
    Returns ((call, honest hit rate), why, extra) where extra carries what the page needs for the after-open update."""
    d = finmind("TaiwanStockPrice", code, (datetime.now(TPE) - timedelta(days=60)).strftime("%Y-%m-%d"))
    d = d[d.close > 0].sort_values("date")
    c, v = d.close.astype(float).reset_index(drop=True), d.Trading_Volume.astype(float).reset_index(drop=True)
    r = c.pct_change() * 100
    f = {"night": night_pct, "r1": r.iloc[-1], "r5": (c.iloc[-1] / c.iloc[-6] - 1) * 100,
         "r20": (c.iloc[-1] / c.iloc[-21] - 1) * 100, "vol20": r.tail(20).std(),
         "ma20": (c.iloc[-1] / c.tail(20).mean() - 1) * 100, "vr": v.iloc[-1] / v.tail(20).mean()}
    f["limup"], f["limdn"] = float(f["r1"] >= 9.5), float(f["r1"] <= -9.5)
    hot = f["r5"] >= 15 or f["r20"] >= 30
    pre = MODEL.get("pre") or {"cols": MODEL["cols"], "coef": MODEL["coef"], "intercept": MODEL["intercept"]}
    z = pre["intercept"] + sum(w * float(f[k]) for k, w in zip(pre["cols"], pre["coef"]))
    p = 1 / (1 + np.exp(-z))
    extra = {"hot": bool(hot)}
    om = MODEL.get("open")
    if om:
        gi = om["cols"].index("gap")
        extra["z0"] = round(om["intercept"] + sum(w * float(f[k]) for i, (k, w) in enumerate(zip(om["cols"], om["coef"]))
                                                  if i != gi), 5)
        extra["gw"] = om["coef"][gi]
    why = []
    if hot: why.append(f"熱門股（5日{f['r5']:+.0f}%、20日{f['r20']:+.0f}%），盤前猜方向本來就不準")
    if f["limup"]: why.append("昨天漲停（隔天偏強）")
    if f["limdn"]: why.append("昨天跌停（隔天偏弱）")
    if abs(night_pct) >= 0.5: why.append(f"夜盤 {night_pct:+.1f}%")
    raw = max(p, 1 - p)
    call = ("收紅" if p >= 0.5 else "收黑", float(honest("pre", raw, hot)))
    return call, why, extra


def tier(prob):
    return "高" if prob >= 0.70 else "中" if prob >= 0.60 else "低"


def day_lines(code, start, prev, gap_mid, preds, story_lines):
    """For one stock: a direction only when history is clear (and this stock's past calls have held up), then its news."""
    out = []
    today = preds["date"]
    cap_hi, cap_lo = limits(prev, code)
    op = min(cap_hi, max(cap_lo, prev * (1 + gap_mid / 100)))
    call, extra = None, {}
    n_all, h_all = live_record(today)
    paused = n_all >= 12 and h_all / n_all < PAUSE_BELOW
    try:
        call, why, extra = direction_call(code, preds["night"])
        if paused:                                    # keep extra (z0/gw): the phone's after-open update still works
            call = None
            raise RuntimeError(f"盤前暫停：最近 {n_all} 次實際只猜對 {h_all} 次（{h_all / n_all * 100:.0f}%），"
                               "跟丟銅板差不多。9 點開盤後手機版會用開盤價重算（過去準度約 65%）")
        n, h = track(code, today)
        rec = f"；這檔目前 {h}/{n} 次猜對" if n else ""
        note = "；五五波，等開盤後看手機版的更新" if call[1] < 0.6 else ""
        out.append(f"     收盤方向：{call[0]}（過去同類情況猜對 {call[1] * 100:.0f}%，信心{tier(call[1])}"
                   f"{'；' + '、'.join(why) if why else ''}{note}{rec}）")
    except Exception as e:                                # noqa: BLE001
        call = None
        out.append(f"     收盤方向：{e}" if paused else f"     收盤方向：資料不足（{e}）")
    out += story_lines or ["     消息面：昨晚到今早沒有這檔的重要新聞"]
    preds["stocks"][code] = {"prev": prev, "open": to_tick(op, code), "call": call[0] if call else "",
                             "prob": round(call[1], 3) if call else "", **extra}
    try:                                                  # plain fact for the phone page: last month's revenue
        import revenue
        rv = revenue.facts().get(code)
        if rv:
            preds["stocks"][code]["rev"] = rv
    except Exception:                                     # noqa: BLE001
        pass
    return out


def log_predictions(preds):
    """Store this morning's predictions in the database (replacing any earlier run of the same day)."""
    rows = [r for r in read_log() if r["date"] != preds["date"]]
    for code, p in preds["stocks"].items():
        rows.append({"date": preds["date"], "code": code, "prev": p["prev"], "open_est": p["open"],
                     "call": p["call"], "prob": p["prob"], "news": p.get("news", ""),
                     "z0": p.get("z0", ""), "gw": p.get("gw", "")})     # lets the scoreboard grade the after-open call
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
        top = [x for x in top if matters(ex_by_id[id(x)], x) or "MACRO" in x["kw"]][:5]   # US data (NFP/CPI/rates) always shown   # drop news with no clear effect on you
        if ex["overall"]:
            lines += ["【一句話重點】", f"  {ex['overall']}", ""]
        if top:
            lines.append("【昨晚重點新聞】（重點與可能影響）")
            lines += lines_for(top, {"items": [ex_by_id[id(x)] for x in top]}, link=False)
            lines.append("")
    except Exception as e:                                # noqa: BLE001 — news is a bonus, never block the alert
        print("新聞處理失敗：", e)
    lines.append("【今天開盤估計】")
    preds = {"date": today, "stocks": {}, "night": float(last.night_pct),
             "open_calib": {"edges": MODEL.get("edges"), **((MODEL.get("open") or {}).get("calib") or {})}}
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
            at = lambda pct: (min(lu, max(ld, to_tick(prev_close * (1 + pct / 100), code))) if code != "TAIEX"
                              else prev_close * (1 + pct / 100))
            tag = "（漲停價）" if at(mid) >= lu else "（跌停價）" if at(mid) <= ld else ""
            lines.append(f"  {name}：昨收 {fmt(prev_close)} → 開盤約 {fmt(at(mid))}{tag}（{mid:+.2f}%，"
                         f"平常誤差約 ±{m['mae']:.1f}%）；過去 2 年猜開盤方向 {m['hit'] * 100:.0f}% 正確")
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
                preds["stocks"][code]["err"] = round(m["mae"], 2)     # shown by the phone page next to the estimate
            else:
                preds["index"] = {"prev": prev_close, "open": round(at(mid), 2), "err": round(m["mae"], 2)}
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
    try:                                                  # Kronos (made on the user's PC before this run)
        import kronos_view
        kl = kronos_view.lines(today)
        if kl:
            lines += [""] + kl
    except Exception as e:                                # noqa: BLE001 - a bonus, never blocks the alert
        print("Kronos 段落失敗：", e)
    lines += ["", "說明：開盤估計根據昨晚台指期夜盤，「平常誤差」是過去一半的日子會比這個差距更準。不用範圍算命中，收盤分析會直接比「誤差多少、有沒有比直接猜平盤準」。過去 1 年：2327、2464 約 6～7 成的日子比猜平盤準；3114、4909 約一半；加權指數沒有比猜平盤準。",
              "   收盤方向：寫的百分比是「過去 2 年模型沒看過的資料裡，同樣情況實際猜對幾次」，不是模型自己喊的機率。熱門股（近 5 天漲 15% 以上或 20 天漲 30% 以上）盤前通常只有 5 成多準，所以多半標信心低；9 點開盤後手機版會加入開盤價重算，準度約 65%，信心高時約 75～85%。",
              "   每次判斷都記進資料庫，收盤分析會依信心高低分別報告命中率，讓你知道哪種等級可以參考。",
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
        try:
            import kronos_view
            imgs = kronos_view.charts(today)
        except Exception as e:                            # noqa: BLE001
            print("K 線圖失敗：", e)
            imgs = {}
        send(subject, body, images=imgs)
        with open(SENT, "w", encoding="utf-8") as f:
            f.write(today)
        if LAST_PREDS.get("stocks"):
            log_predictions(LAST_PREDS)
        print("\n已寄出")
