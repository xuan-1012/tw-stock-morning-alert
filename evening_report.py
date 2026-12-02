"""收盤分析 — runs in GitHub Actions every weekday ~17:40 Taipei. Rule-based, no AI, no tokens.

1. Downloads today's whole-market close (TWSE MI_INDEX + TPEx /www/ dailyQuotes, date-checked) into
   data/market/YYYYMMDD.csv (the workflow commits it, keeping the last 130 sessions).
2. Builds the after-close analysis: market breadth, watchlist levels, Claude's S2 rules (market filter,
   breakouts), whole-market scan, and how this morning's opening estimate did.
3. Updates Claude's simulated S2 account (claude_account.py; master copy data/claude_account.json, the PC
   dashboard only downloads it) and e-mails everything. The user's own simulated account stays on the PC.
Local test: python evening_report.py --dry-run
"""
import csv
import io
import math
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from morning_alert import TPE, WATCH, finmind, fit, gaps, get_json, names, night_series, send, twse_closed

HERE = Path(__file__).resolve().parent
MKT = HERE / "data" / "market"
KEEP = 130
_last = [0.0]


def _get(url):
    wait = 3.2 - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    return get_json(url, timeout=90)


def _num(s):
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


def valid_code(c):
    return (len(c) == 4 and c.isdigit()) or (c.startswith("00") and 4 <= len(c) <= 6)


def _roc(day):
    """YYYYMMDD -> the ROC date string TWSE open data uses (20261201 -> 1151201)."""
    return f"{int(day[:4]) - 1911}{day[4:]}"


def twse_day(day):
    """TWSE listed stocks for `day` -> rows [code, open, high, low, close, volume, value].

    1st choice: www.twse.com.tw (full table, ready right after the close). Since 2026-12-01 that site refuses
    automated requests from abroad (GitHub gets 307, Japan gets the connection dropped), so fall back to TWSE's
    open-data API (openapi.twse.com.tw), which only serves the latest day and publishes it later in the evening.
    Returns [] when neither has `day` yet."""
    try:
        t = _get(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={day}&type=ALLBUT0999&response=json")
        rows = []
        if t.get("stat") == "OK":
            for tb in t.get("tables", []):
                f = tb.get("fields") or []
                if "證券代號" in f and "收盤價" in f and len(tb.get("data") or []) > 300:
                    i = {k: f.index(k) for k in ("證券代號", "開盤價", "最高價", "最低價", "收盤價", "成交股數", "成交金額")}
                    for r in tb["data"]:
                        c = r[i["證券代號"]].strip()
                        if valid_code(c) and _num(r[i["收盤價"]]):
                            rows.append([c] + [_num(r[i[k]]) for k in ("開盤價", "最高價", "最低價", "收盤價", "成交股數", "成交金額")])
        if rows:
            return rows
    except Exception as e:                                # noqa: BLE001
        print("證交所網站抓不到（", e, "）→ 改用證交所開放資料")
    data = get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=90)
    if not data or data[0].get("Date") != _roc(day):
        raise RuntimeError(f"證交所開放資料還沒有 {day}（目前是 {data[0].get('Date') if data else '空的'}）")
    rows = []
    for r in data:
        c = str(r.get("Code", "")).strip()
        if valid_code(c) and _num(r.get("ClosingPrice")):
            rows.append([c] + [_num(r.get(k)) for k in ("OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice",
                                                         "TradeVolume", "TradeValue")])
    return rows


def fetch_day(day):
    """day YYYYMMDD -> rows [code, open, high, low, close, volume, value]; raises if TPEx is not ready."""
    rows = twse_day(day)
    if not rows:
        return []
    twse = {r[0] for r in rows}
    t = _get(f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={day[:4]}%2F{day[4:6]}%2F{day[6:]}&response=json")
    if str(t.get("date", "")) != day:
        raise RuntimeError(f"櫃買中心 {day} 資料尚未公布（回傳 {t.get('date')}）")
    for tb in t.get("tables", []):
        f = tb.get("fields") or []
        if "代號" in f and "收盤" in f:
            i = {k: f.index(k) for k in ("代號", "開盤", "最高", "最低", "收盤", "成交股數", "成交金額(元)")}
            for r in tb.get("data") or []:
                c = r[i["代號"]].strip()
                if valid_code(c) and _num(r[i["收盤"]]):
                    rows.append([c] + [_num(r[i[k]]) for k in ("開盤", "最高", "最低", "收盤", "成交股數", "成交金額(元)")])
    n_otc = sum(1 for r in rows if r[0] not in twse)
    if n_otc < 300:                            # TPEx can answer with the right date but an empty table while publishing
        raise RuntimeError(f"櫃買中心 {day} 資料不完整（{n_otc} 檔）")
    return rows


def save_day(day, rows):
    MKT.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["code", "open", "high", "low", "close", "volume", "value"])
    w.writerows(rows)
    (MKT / f"{day}.csv").write_text(buf.getvalue(), encoding="utf-8")
    for old in sorted(MKT.glob("*.csv"))[:-KEEP]:
        old.unlink()


def load_bars():
    out = {}
    for p in sorted(MKT.glob("*.csv")):
        day = f"{p.stem[:4]}-{p.stem[4:6]}-{p.stem[6:]}"
        for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))):
            try:
                c = float(r["close"])
                out.setdefault(r["code"], []).append({"time": day, "open": float(r["open"] or c), "high": float(r["high"] or c),
                                                      "low": float(r["low"] or c), "close": c, "value": float(r["value"] or 0)})
            except ValueError:
                pass
    return out


def taiex_close(ymd):
    """(close, change %) of the TAIEX for `ymd`. Tries the TWSE site, then TWSE open data, then Yahoo (^TWII)."""
    try:
        t = _get(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ymd}&type=IND&response=json")
        for tb in t.get("tables", []):
            for r in tb.get("data") or []:
                if r and r[0] == "發行量加權股價指數":
                    return _num(r[1]), _num(r[4])
    except Exception as e:                                # noqa: BLE001
        print("證交所指數網站抓不到（", e, "）→ 改用其他來源")
    try:
        for r in get_json("https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX", timeout=60):
            if r.get("指數") == "發行量加權股價指數" and r.get("日期") == _roc(ymd):
                pct = _num(r.get("漲跌百分比"))
                return _num(r.get("收盤指數")), -pct if r.get("漲跌") == "-" else pct
    except Exception as e:                                # noqa: BLE001
        print("證交所開放資料指數抓不到（", e, "）")
    c = get_json("https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?range=5d&interval=1d", timeout=60)["chart"]["result"][0]
    days = [datetime.fromtimestamp(x, TPE).strftime("%Y%m%d") for x in c["timestamp"]]
    closes = c["indicators"]["quote"][0]["close"]
    if ymd in days:
        i = days.index(ymd)
        if closes[i] and i > 0 and closes[i - 1]:
            return closes[i], (closes[i] / closes[i - 1] - 1) * 100
    raise RuntimeError("加權指數今天的收盤還拿不到")


def levels(b):
    prior = b[:-1]
    return max(x["high"] for x in prior[-55:]), min(x["low"] for x in prior[-20:]), sum(x["value"] for x in b[-20:]) / 20


ACCOUNT = float(os.environ.get("ACCOUNT_SIZE") or 200_000)


def tick(price, code=""):
    if code.startswith("00"):
        return 0.01 if price < 50 else 0.05
    for lim, t in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < lim:
            return t
    return 5.0


def limit_up(close, code):
    p = close * 1.1
    t = tick(p, code)
    return round(math.floor(p / t + 1e-9) * t, 2)


def atr20(b):
    trs = [max(b[i]["high"] - b[i]["low"], abs(b[i]["high"] - b[i - 1]["close"]), abs(b[i]["low"] - b[i - 1]["close"]))
           for i in range(len(b) - 20, len(b))]
    return sum(trs) / 20


def pick_lines(picks, bars, nm, buy):
    """Concrete order plan for each S2 breakout (backtest buys at the next open, no price cap — see research/s2_gap_check.py)."""
    out = []
    for val, code, px, h in picks:
        b = bars[code]
        a = atr20(b)
        stop = px - 2 * a
        cash = ACCOUNT * 0.2
        sh = int(cash / (px * 1.02))
        lu = limit_up(px, code)
        out.append(f"  ▶ {code} {nm.get(code, '')}：收 {px:g}，突破 55 日高 {h:.1f}（+{(px / h - 1) * 100:.1f}%），日均成交額 {val / 1e8:.1f} 億")
        if buy:
            out.append(f"     明天：開盤買進，約 {sh:,} 股（{sh // 1000} 張 {sh % 1000} 股，約 {sh * px:,.0f} 元）。"
                       f"整股用市價；零股只能限價，掛漲停價 {lu:g} 會以撮合價成交")
        else:
            out.append(f"     若濾網打開：開盤買約 {sh:,} 股（約 {sh * px:,.0f} 元）")
        out.append(f"     停損：約 {stop:.1f}（買進價 − 2 倍 ATR，ATR {a:.1f}）；另外跌破 20 日低點或持有滿 60 個交易日就賣")
    return out


def build(dry=False):
    now = datetime.now(TPE)
    for a in sys.argv:                         # test hook: --day=2026-11-19 builds that day's report
        if a.startswith("--day="):
            now = datetime.strptime(a[6:], "%Y-%m-%d").replace(hour=18, tzinfo=TPE)
    today = now.strftime("%Y-%m-%d")
    ymd = now.strftime("%Y%m%d")
    if twse_closed(today):
        return None, f"{today} 台股休市，不寄信"
    if "--refetch" in sys.argv and (MKT / f"{ymd}.csv").exists():
        (MKT / f"{ymd}.csv").unlink()          # test hook: prove the exchanges are reachable from here
    if not (MKT / f"{ymd}.csv").exists():
        for attempt in range(24):                # up to ~2 hours: TWSE open data publishes later in the evening
            try:
                rows = fetch_day(ymd)
                if rows:
                    save_day(ymd, rows)
                    break
            except Exception as e:                # noqa: BLE001 — not published yet, or a source is refusing us
                print(e, "→ 5 分鐘後重試")
            time.sleep(300)
    if not (MKT / f"{ymd}.csv").exists():
        return None, "今天的全市場資料還沒公布，不寄信"
    bars = load_bars()
    nm = names(list(bars))
    L = [f"收盤分析｜{today}（{'一二三四五'[now.weekday()]}）", ""]

    # 1) market
    for attempt in range(4):
        try:
            t_last, t_pct = taiex_close(ymd)
            break
        except Exception as e:                    # noqa: BLE001
            if attempt == 3:
                raise
            print(e, "→ 5 分鐘後重試")
            time.sleep(300)
    t_prev = t_last / (1 + t_pct / 100)
    up = down = flat = lu = ld = 0
    value = 0.0
    for b in bars.values():
        if len(b) < 2 or b[-1]["time"] != today:
            continue
        r = b[-1]["close"] / b[-2]["close"] - 1 if b[-2]["close"] else 0
        value += b[-1]["value"]
        up += r > 0.0001
        down += r < -0.0001
        flat += abs(r) <= 0.0001
        lu += r >= 0.095
        ld += r <= -0.095
    L.append(f"【大盤】加權指數 {t_last:,.2f}（{(t_last / t_prev - 1) * 100:+.2f}%）")
    L.append(f"  上漲 {up} 家／下跌 {down} 家／平盤 {flat} 家；漲停約 {lu}、跌停約 {ld}；成交值約 {value / 1e8:,.0f} 億")
    L.append("  盤勢：" + ("多方占優" if up > down * 1.5 else "空方占優" if down > up * 1.5 else "多空拉鋸"))

    # 2) S2 market filter (0050 vs its 200-day average, split-adjusted via FinMind)
    e = finmind("TaiwanStockPrice", "0050", (now - timedelta(days=420)).strftime("%Y-%m-%d"))
    e = e[(e.close > 0) & (e.date < today)][["date", "close"]].reset_index(drop=True)
    if bars.get("0050") and bars["0050"][-1]["time"] == today:   # today's close straight from TWSE (FinMind updates later)
        e.loc[len(e)] = [today, bars["0050"][-1]["close"]]
    sp = finmind("TaiwanStockSplitPrice", "0050", "2000-01-01")
    for _, s in sp.iterrows():
        if s.after_price:
            e.loc[e.date < s.date, "close"] /= s.before_price / s.after_price
    sma = e.close.tail(200).mean()
    on = e.close.iloc[-1] > sma
    L.append("")
    L.append(f"【Claude S2 策略】大盤濾網：0050 收 {e.close.iloc[-1]:.2f}，200 日均線 {sma:.2f} → "
             + ("開（可以買新股票）" if on else f"關（不買新股票；0050 要再漲 {(sma / e.close.iloc[-1] - 1) * 100:.1f}% 才會打開）"))

    # 3) scan
    ups, dns, n = [], [], 0
    for code, b in bars.items():
        if len(b) < 56 or b[-1]["time"] != today:
            continue
        hi55, lo20, val = levels(b)
        if val < 50e6:
            continue
        n += 1
        if b[-1]["close"] > hi55:
            ups.append((val, code, b[-1]["close"], hi55))
        elif b[-1]["close"] < lo20:
            dns.append((val, code))
    ups.sort(reverse=True)
    dns.sort(reverse=True)
    L.append("")
    if on and ups:
        L.append(f"【Claude 推薦股票】依 S2 規則，明天開盤買進（成交額最大的前 5 檔；以帳戶 {ACCOUNT:,.0f} 元、每檔 20% 計算）")
        L += pick_lines(ups[:5], bars, nm, buy=True)
    elif ups:
        L.append("【Claude 推薦股票】今天不推薦：大盤濾網關閉，S2 不買新股票")
        L.append(f"  觀察名單：今天有 {len(ups)} 檔突破 55 日高點。若濾網是開的就會買，現在只供參考，不是買進建議")
        L += pick_lines(ups[:5], bars, nm, buy=False)
    else:
        L.append("【Claude 推薦股票】今天不推薦：沒有股票突破 55 日高點")
    L.append("")
    try:                                   # Claude's simulated account: master copy in data/claude_account.json
        import claude_account

        def filt(d):
            x = e[e.date <= d].close
            if len(x) < 200:
                return None, None, None
            m = float(x.tail(200).mean())
            return bool(x.iloc[-1] > m), float(x.iloc[-1]), m
        real = not dry and not any(a.startswith("--day=") for a in sys.argv)
        L += claude_account.mail_lines(claude_account.update(bars, today, filt, keep=real), bars, nm, today)
    except Exception as ex:
        L.append(f"【Claude 模擬帳戶】更新失敗：{ex}（明天會自動補跑）")
    L.append("")
    try:                                   # S3: monthly-revenue momentum, data/s3_account.json (research/revenue_momentum.py)
        import s3_account
        real3 = not dry and not any(a.startswith("--day=") for a in sys.argv)
        L += s3_account.mail_lines(s3_account.update(bars, today, keep=real3), bars, nm, today)
        wl = s3_account.watch_lines(WATCH, nm)
        if wl:
            L += ["", "【觀察股月營收】（事實資料，不是預測）"] + wl
    except Exception as ex:
        L.append(f"【S3 月營收模擬帳戶】更新失敗：{ex}（明天會自動補跑）")
    L.append("")
    L.append(f"【全市場掃描】{n} 檔（日均成交額 ≥ 5,000 萬）：創 55 日新高 {len(ups)} 檔、跌破 20 日低點 {len(dns)} 檔")
    if ups:
        L.append("  新高（成交額前 10）：" + "、".join(f"{c}{nm.get(c, '')}" for *_, c, _p, _h in [(u[0], u[1], u[2], u[3]) for u in ups[:10]]))
    if dns:
        L.append("  破底（成交額前 10）：" + "、".join(f"{c}{nm.get(c, '')}" for _, c in dns[:10]))

    # 4) watchlist
    L.append("")
    L.append("【自選股】")
    for c in WATCH:
        b = bars.get(c)
        if not b or b[-1]["time"] != today or len(b) < 56:
            L.append(f"  {c} {nm.get(c, '')}：今天沒有資料")
            continue
        hi55, lo20, _ = levels(b)
        last, prev = b[-1]["close"], b[-2]["close"]
        state = "突破 55 日高點（強勢）" if last > hi55 else "跌破 20 日低點（弱勢延續）" if last < lo20 else "在區間內"
        L.append(f"  {c} {nm.get(c, '')}：收 {last:g}（{(last / prev - 1) * 100:+.2f}%），55 日高 {hi55:.1f}／20 日低 {lo20:.1f}，{state}")
        gap = (hi55 / last - 1) * 100
        if gap > 20:      # far below the breakout level: the price would read like an entry price, which it is not
            L.append(f"    S2（追強勢、買創 55 日新高的股）：離買進訊號很遠（要漲 {gap:+.0f}% 才會出現），短期不會碰這檔")
        elif gap > 0:
            L.append(f"    S2 進場門檻：收盤站上 {hi55:.1f}（還差 {gap:+.1f}%）且大盤濾網打開")
        else:
            L.append("    S2：已站上 55 日高，若大盤濾網打開就符合買進條件")

    # 5) this morning's opening estimate vs actual
    try:
        start = (now - timedelta(days=800)).strftime("%Y-%m-%d")
        night = night_series(start)
        if today in night.index:
            L.append("")
            L.append("【今天早上的開盤估計 vs 實際】")
            for code, label in [("TAIEX", "加權指數")] + [(c, f"{c} {nm.get(c, '')}") for c in WATCH]:
                g = gaps(code, start)
                if today not in g.index:
                    b = bars.get(code) or []
                    if code == "TAIEX" or len(b) < 2 or b[-1]["time"] != today:
                        if code == "TAIEX":
                            L.append("  加權指數：開盤資料稍晚才更新，明天早上的開盤前提示會一起對答案")
                        continue
                    g.loc[today, "gap"] = (b[-1]["open"] / b[-2]["close"] - 1) * 100    # today's open from the TWSE/TPEx file
                m = fit(night[night.index < today], g[g.index < today])
                est = m["a"] + m["b"] * night.loc[today, "night_pct"]
                act = g.loc[today, "gap"]
                # scored by how far off it was and against the do-nothing guess "opens flat" -- never by
                # "inside a range": a wide enough range always "hits" and says nothing (user, 2026-12-02)
                err, naive = abs(act - est), abs(act)
                verdict = "比直接猜平盤準" if err < naive else "沒有比直接猜平盤準"
                L.append(f"  {label}：估 {est:+.2f}%，實際開盤 {act:+.2f}%，差 {err:.2f} 個百分點"
                         f"（方向{'正確' if np.sign(est) == np.sign(act) else '錯誤'}；{verdict}）")
    except Exception as ex:
        L.append(f"  （開盤對答案略過：{ex}）")

    # 6) this morning's direction calls vs what happened, written back into the prediction database
    #    (data/pred_log.csv); the morning alert suspends a stock's calls if its record turns bad
    try:
        from morning_alert import call_hit, read_log, write_log
        rows = read_log()
        todays = [r for r in rows if r["date"] == today]
        lines6 = []
        for r in todays:
            b = bars.get(r["code"]) or []
            if not b or b[-1]["time"] != today:
                continue
            x = b[-1]
            r.update(open=x["open"], high=x["high"], low=x["low"], close=x["close"])
            oe = float(r["open_est"])
            line = f"  {r['code']} {nm.get(r['code'], '')}：開盤 {x['open']:g}（估 {oe:g}，差 {(x['open'] / oe - 1) * 100:+.1f}%）"
            h = call_hit(r)
            if h is not None:
                line += f"；早上判斷「收盤{r['call']}」，實際收 {x['close']:g} → {'對' if h else '錯'}"
            lines6.append(line)
        if todays:
            write_log(rows)
        if lines6:
            L += ["", "【今天早上的預測 vs 實際】"] + lines6
        from morning_alert import tier
        record = []
        for code in sorted({r["code"] for r in rows}):
            hits = [call_hit(r) for r in rows if r["code"] == code]
            hits = [v for v in hits if v is not None]
            if hits:
                record.append(f"  {code} {nm.get(code, '')}：收盤方向猜了 {len(hits)} 次，對 {sum(hits)} 次（{sum(hits) / len(hits) * 100:.0f}%）")
        by_tier = {}
        for r in rows:
            v = call_hit(r)
            if v is not None and r.get("prob"):
                by_tier.setdefault(tier(float(r["prob"])), []).append(v)
        for t in ("高", "中", "低"):
            if t in by_tier:
                x = by_tier[t]
                record.append(f"  信心{t}的判斷：{len(x)} 次，對 {sum(x)} 次（{sum(x) / len(x) * 100:.0f}%）")
        if record:
            L += ["", "【收盤方向成績單】（命中率明顯高於 50% 的信心等級才值得參考）"] + record
    except Exception as ex:                               # noqa: BLE001
        L.append(f"  （預測對答案略過：{ex}）")

    L += ["", "（由 GitHub Actions 在雲端自動產生，你的電腦關機也會寄出。數字來自證交所、櫃買中心、FinMind。不是投資建議。）"]
    return f"【收盤分析】{today} 加權 {(t_last / t_prev - 1) * 100:+.2f}%｜上漲 {up}／下跌 {down}", "\n".join(L)


SENT = HERE / "data" / "last_sent.txt"   # committed by the workflow, so a 2nd run the same day does not mail again


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    test = any(a.startswith("--day=") for a in sys.argv)
    today = datetime.now(TPE).strftime("%Y-%m-%d")
    if not dry and not test and SENT.exists() and SENT.read_text(encoding="utf-8").strip() == today:
        print(f"{today} 的收盤分析已經寄過，不重複寄")
        sys.exit(0)
    subject, body = build(dry)
    if subject is None:
        print(body)
        sys.exit(0)
    print(subject + "\n\n" + body)
    if test:
        subject = "【測試】" + subject
    if not dry:
        send(subject, body)
        if not test:
            SENT.write_text(today, encoding="utf-8")
        print("\n已寄出")
