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
LOG_COLS = ["date", "code", "prev", "open_est", "hi50", "lo50", "c10", "c25", "c50", "c75", "c90", "news",
            # the model's prediction BEFORE any correction: corrections are learned from these, so a correction is
            # never measured against an already-corrected number (that would compound and drift)
            "raw_hi50", "raw_lo50", "raw_c25", "raw_c50", "raw_c75",
            "open", "high", "low", "close"]
NEWS_MIN_DAYS = 3        # days with a given news tilt (all watch stocks pooled) before it moves a prediction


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


def calibration(code, today):
    """This stock's own track record (up to 60 finished days before today): how far the close usually lands from the
    predicted middle (bias, in % of the previous close) and whether the 50% band was too wide or too narrow (scale).
    Both are shrunk toward 'no change' while there are few days: weight n / (n + 10). Needs 5+ days."""
    rows = [r for r in read_log() if r["code"] == code and r["date"] < today and r.get("close")][-60:]
    n = len(rows)
    if n < 5:
        return {"n": n, "bias": 0.0, "hi_bias": 0.0, "lo_bias": 0.0, "scale": 1.0}
    f = lambda r, k: float(r.get("raw_" + k) or r[k])            # the uncorrected prediction when it was stored
    err = np.array([(float(r["close"]) - f(r, "c50")) / float(r["prev"]) * 100 for r in rows])
    half = np.array([max(1e-6, (f(r, "c75") - f(r, "c25")) / 2 / float(r["prev"]) * 100) for r in rows])
    hi_err = np.mean([(float(r["high"]) - f(r, "hi50")) / float(r["prev"]) * 100 for r in rows])
    lo_err = np.mean([(float(r["low"]) - f(r, "lo50")) / float(r["prev"]) * 100 for r in rows])
    w = n / (n + 10)
    ratio = float(np.clip(np.median(np.abs(err) / half), 0.5, 2.0))   # 1.0 = the 50% band was right
    return {"n": n, "bias": float(err.mean()) * w, "hi_bias": float(hi_err) * w, "lo_bias": float(lo_err) * w,
            "scale": 1 + (ratio - 1) * w, "mae": float(np.abs(err).mean()), "hit50": float((np.abs(err) <= half).mean())}


def news_effect(tilt, today):
    """How much the close has landed above (+) or below (-) the uncorrected prediction on days with this news tilt,
    compared with all days, pooled over every watch stock (one stock alone would take months to learn).
    Shrunk by n / (n + 10); 0 until NEWS_MIN_DAYS such days exist. Returns (effect %, days, raw effect %)."""
    rows = [r for r in read_log() if r["date"] < today and r.get("close")]
    err = lambda r: (float(r["close"]) - float(r.get("raw_c50") or r["c50"])) / float(r["prev"]) * 100
    same = [err(r) for r in rows if r.get("news") == tilt]
    if tilt not in ("偏多", "偏空") or len(same) < NEWS_MIN_DAYS:
        return 0.0, len(same), 0.0
    raw = float(np.mean(same) - np.mean([err(r) for r in rows]))
    return raw * len(same) / (len(same) + 10), len(same), raw


def day_lines(code, start, prev, gap_mid, preds, news):
    """Lines for one stock: intraday high/low, close (prediction + 50% band), where it tends to close, the news side,
    and this stock's own calibration from the prediction database."""
    out = []
    today = preds["date"]
    try:
        s = intraday(code, start, gap_mid)
        cal = calibration(code, today)
        tilt = ""
        if news is not None:
            tilt = ("偏多" if news["pos"] > news["neg"] else "偏空" if news["neg"] > news["pos"] else "中性") if news["stories"] else "無"
        n_eff, n_days, n_raw = news_effect(tilt, today)
        cap_hi, cap_lo = limits(prev, code)                         # ±10% price limits, on the tick
        clip = lambda v: min(cap_hi, max(cap_lo, v))
        op = clip(prev * (1 + gap_mid / 100))
        shift = cal["bias"] + n_eff                                  # this stock's own bias + what this kind of news did
        px = lambda pct_from_open, bias=0.0: clip(op * (1 + pct_from_open / 100) + prev * bias / 100)
        h50, h80 = px(s["hi50"], cal["hi_bias"] + n_eff), px(s["hi80"], cal["hi_bias"] + n_eff)
        l50, l20 = px(s["lo50"], cal["lo_bias"] + n_eff), px(s["lo20"], cal["lo_bias"] + n_eff)
        raw_mid = op * (1 + s["co50"] / 100)
        mid = raw_mid + prev * shift / 100
        band = lambda q, m=mid, k=cal["scale"]: clip(m + op * (s[f"co{q}"] - s["co50"]) / 100 * k)
        c10, c25, c50, c75, c90 = band(10), band(25), clip(mid), band(75), band(90)
        raw = {"raw_hi50": round(px(s["hi50"]), 2), "raw_lo50": round(px(s["lo50"]), 2),
               "raw_c25": round(band(25, raw_mid, 1.0), 2), "raw_c50": round(clip(raw_mid), 2),
               "raw_c75": round(band(75, raw_mid, 1.0), 2)}
        f = lambda v: f"{v:,.2f}"
        out.append(f"     收盤預測：{f(c50)}（{(c50 / prev - 1) * 100:+.1f}%），一半機率落在 {f(c25)}～{f(c75)}"
                   f"（8 成範圍 {f(c10)}～{f(c90)}）；收紅機率 {s['up_vs_prev'] * 100:.0f}%")
        out.append(f"     盤中最高：一半機率會到 {f(h50)}" + ("（漲停價）" if h50 >= cap_hi * 0.999 else "")
                   + f"；盤中最低：一半機率會到 {f(l50)}" + ("（跌停價）" if l50 <= cap_lo * 1.001 else ""))
        out.append(f"     尾盤：收在當天高檔的機率 {s['close_high'] * 100:.0f}%、收在低檔 {s['close_low'] * 100:.0f}%；"
                   f"收盤高於開盤的機率 {s['up_vs_open'] * 100:.0f}%")
        if cal["n"] >= 5:
            out.append(f"     本檔校正（過去 {cal['n']} 天）：收盤平均偏差 {cal['bias'] / (cal['n'] / (cal['n'] + 10)):+.1f}%、"
                       f"平均誤差 {cal['mae']:.1f}%、一半範圍命中 {cal['hit50'] * 100:.0f}%；已依此修正"
                       f"（往{'上' if cal['bias'] > 0 else '下'} {abs(cal['bias']):.1f}%，範圍 ×{cal['scale']:.2f}）")
        else:
            out.append(f"     本檔校正：預測紀錄第 {cal['n'] + 1} 天，滿 5 天後開始依這檔自己的誤差自動修正")
        if tilt in ("偏多", "偏空"):
            if n_days >= NEWS_MIN_DAYS:
                out.append(f"     消息面調整：過去 {n_days} 個「{tilt}」日，收盤平均比預測{'高' if n_raw > 0 else '低'} "
                           f"{abs(n_raw):.1f}%，今天預測已往{'上' if n_eff > 0 else '下'}調 {abs(n_eff):.1f}%")
            else:
                out.append(f"     消息面調整：「{tilt}」日的紀錄 {n_days} 天，滿 {NEWS_MIN_DAYS} 天開始依實際結果調整")
        preds["stocks"][code] = {"prev": prev, "open": round(op, 2), "hi50": round(h50, 2), "hi80": round(h80, 2),
                                 "lo50": round(l50, 2), "lo20": round(l20, 2), "c10": round(c10, 2), "c25": round(c25, 2),
                                 "c50": round(c50, 2), "c75": round(c75, 2), "c90": round(c90, 2), "news": tilt, **raw}
    except Exception as e:                                # noqa: BLE001
        out.append(f"     盤中範圍：無法估計（{e}）")
    if news is not None:
        if news["stories"]:
            tilt = "偏多" if news["pos"] > news["neg"] else "偏空" if news["neg"] > news["pos"] else "中性"
            out.append(f"     消息面：{tilt}（偏多字眼 {news['pos']}、偏空字眼 {news['neg']}）")
            out += [f"       ・{st['title'][:60]}（{st['source']}）" for st in news["stories"]]
        else:
            out.append("     消息面：昨晚到今早沒有重要新聞")
    return out


def log_predictions(preds):
    """Store this morning's predictions in the database (replacing any earlier run of the same day)."""
    rows = [r for r in read_log() if r["date"] != preds["date"]]
    for code, p in preds["stocks"].items():
        rows.append({"date": preds["date"], "code": code, "prev": p["prev"], "open_est": p["open"], "hi50": p["hi50"],
                     "lo50": p["lo50"], "c10": p["c10"], "c25": p["c25"], "c50": p["c50"], "c75": p["c75"],
                     "c90": p["c90"], "news": p.get("news", ""),
                     **{k: p.get(k, "") for k in ("raw_hi50", "raw_lo50", "raw_c25", "raw_c50", "raw_c75")}})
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
    lines.append("【今天開盤估計】")
    nm = names(WATCH)
    try:
        from news_watch import stock_news
        snews = stock_news(now, 66 if now.weekday() == 0 else 18)
    except Exception as e:                                # noqa: BLE001 — news is a bonus
        print("個股新聞失敗：", e)
        snews = {}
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
                         f"80% 範圍 {fmt(at(lo))}～{fmt(at(hi))}")
            lines.append(f"     過去 2 年用這個方法猜開盤方向的準確度：{m['hit'] * 100:.0f}%（{m['n']} 天）")
            if code != "TAIEX":
                lines += day_lines(code, start, prev_close, mid, preds, snews.get(code))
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
    # overnight headlines: the estimate above only sees prices, so show what happened since yesterday's close
    try:
        from news_watch import top_stories
        hours = 66 if now.weekday() == 0 else 18          # Monday: the whole weekend
        top = top_stories(now, hours, 6)                  # scored the same way as the night alerts
        if top:
            lines += ["", "【昨晚重點新聞】（開盤估計只看價格，這裡補上新聞面；依重要性排序）"]
            lines += [f"  ● {s['time']:%m/%d %H:%M} {s['title']}（{s['source']}）" for s in top]
        if top and top[0]["score"] >= 8:
            lines.append("  ⚠ 昨晚有重大消息，開盤可能偏離上面的估計範圍")
    except Exception as e:                                # noqa: BLE001 — news is a bonus, never block the alert
        print("新聞抓取失敗：", e)
    lines += ["", "提醒：開盤估計根據夜盤；收盤預測與最高最低，來自這檔股票「過去 2 年開盤情況相似的日子」，",
              "   再依它在預測資料庫裡的實際誤差自動修正（滿 5 天才開始）。「一半機率」範圍約有一半的日子會落在外面。",
              "   消息面：同一種新聞（偏多／偏空）的日子累積 3 天以上，會依那些日子的實際結果調整預測。",
              "   今晚的收盤分析會對答案。不是投資建議。",
              "（由 GitHub Actions 在雲端自動產生，你的電腦關機也會寄出）"]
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
