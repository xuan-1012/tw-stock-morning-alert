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
import smtplib
import ssl
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText

import numpy as np
import pandas as pd

TPE = timezone(timedelta(hours=8))
WATCH = [c for c in os.environ.get("WATCH_CODES", "2327,4909").split(",") if c]
UA = {"User-Agent": "Mozilla/5.0"}


def get_json(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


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


def us_closes():
    """Last two daily closes: FinMind USStockPrice first, Yahoo chart API as fallback."""
    out = {}
    start = (datetime.now(TPE) - timedelta(days=10)).strftime("%Y-%m-%d")
    for sym, name in (("^GSPC", "標普500"), ("^IXIC", "那斯達克"), ("^SOX", "費城半導體"), ("TSM", "台積電ADR"), ("NVDA", "輝達")):
        out[name] = None
        try:
            x = finmind("USStockPrice", urllib.request.quote(sym), start)
            x = x[x.Close > 0].tail(2)
            if len(x) == 2:
                out[name] = (x.date.iloc[-1], x.Close.iloc[-1], (x.Close.iloc[-1] / x.Close.iloc[-2] - 1) * 100)
                continue
        except Exception:
            pass
        try:
            c = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(sym)}?range=5d&interval=1d")
            cl = [v for v in c["chart"]["result"][0]["indicators"]["quote"][0]["close"] if v]
            out[name] = ("", cl[-1], (cl[-1] / cl[-2] - 1) * 100)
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


def build():
    now = datetime.now(TPE)
    today = now.strftime("%Y-%m-%d")
    if twse_closed(today):
        return None, f"{today} 台股休市，不寄信"
    start = (now - timedelta(days=800)).strftime("%Y-%m-%d")
    night = night_series(start)
    if night.empty or night.index[-1] < (now - timedelta(days=4)).strftime("%Y-%m-%d"):
        return None, "夜盤資料尚未更新，不寄信"
    last = night.iloc[-1]
    lines = [f"開盤前提示｜{today}（{'一二三四五'[now.weekday()]}）", ""]
    lines.append(f"【台指期夜盤】收 {last.night_close:,.0f}，相對日盤收盤 {last.day_close:,.0f}：{last.night_pct:+.2f}%")
    us = us_closes()
    lines.append("【美股收盤】" + "；".join(f"{k} {v[2]:+.2f}%" for k, v in us.items() if v) if any(us.values()) else "【美股收盤】資料暫缺")
    lines.append("")
    lines.append("【今天開盤估計】（只估開盤，不猜收盤）")
    nm = names(WATCH)
    for code, name in [("TAIEX", "加權指數")] + [(c, f"{c} {nm[c]}") for c in WATCH]:
        try:
            g = gaps(code, start)
            m = fit(night, g)
            prev_close = finmind("TaiwanStockPrice", code, (now - timedelta(days=10)).strftime("%Y-%m-%d"))
            prev_close = float(prev_close[prev_close.close > 0].close.iloc[-1])
            mid = m["a"] + m["b"] * last.night_pct
            lo, hi = mid + m["lo"], mid + m["hi"]
            fmt = (lambda v: f"{v:,.0f}") if code == "TAIEX" else (lambda v: f"{v:,.2f}")
            lines.append(f"  {name}：昨收 {fmt(prev_close)} → 開盤約 {fmt(prev_close * (1 + mid / 100))}（{mid:+.2f}%），"
                         f"80% 範圍 {fmt(prev_close * (1 + lo / 100))}～{fmt(prev_close * (1 + hi / 100))}")
            lines.append(f"     過去 2 年用這個方法猜開盤方向的準確度：{m['hit'] * 100:.0f}%（{m['n']} 天）")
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
        from news_watch import important, news
        hours = 66 if now.weekday() == 0 else 18          # Monday: the whole weekend
        items = news(now, hours)
        top = [n for n in items if important(n[2])][:6] or items[:5]
        if top:
            lines += ["", "【昨晚重點新聞】（開盤估計只看價格，這裡補上新聞面）"]
            lines += [f"  ● {t:%m/%d %H:%M} {title}" for _, t, title, _ in top]
    except Exception as e:                                # noqa: BLE001 — news is a bonus, never block the alert
        print("新聞抓取失敗：", e)
    lines += ["", "提醒：這是根據夜盤估的開盤區間，大約 2 成會落在範圍外；收盤方向無法可靠預測。不是投資建議。",
              "（由 GitHub Actions 在雲端自動產生，你的電腦關機也會寄出）"]
    return f"【開盤前提示】{today} 加權指數夜盤 {last.night_pct:+.2f}%", "\n".join(lines)


def check_secrets(user, pw, to):
    """Print only the SHAPE of the secrets (never their values) so a typo can be spotted in the log."""
    clean = "".join(pw.split())
    print("secret check:",
          f"GMAIL_USER has @gmail.com={user.strip().lower().endswith('@gmail.com')}, extra spaces={user != user.strip()};",
          f"GMAIL_APP_PASSWORD length={len(clean)} (should be 16), only a-z={clean.isascii() and clean.isalpha() and clean.islower()};",
          f"MAIL_TO has @={'@' in to}")
    return user.strip(), clean, to.strip()


def send(subject, body):
    user, pw, to = check_secrets(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"], os.environ["MAIL_TO"])
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    last = None
    for attempt, port in enumerate((587, 465, 587)):
        try:
            if port == 465:
                srv = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30, context=ssl.create_default_context())
            else:
                srv = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
                srv.ehlo()
                srv.starttls(context=ssl.create_default_context())
                srv.ehlo()
            with srv:
                srv.login(user, pw)
                srv.sendmail(user, [to], msg.as_string())
            return
        except smtplib.SMTPAuthenticationError as e:
            raise SystemExit(f"Gmail 拒絕登入（{e.smtp_code}）：GMAIL_USER 或 GMAIL_APP_PASSWORD 不正確") from e
        except (smtplib.SMTPServerDisconnected, OSError) as e:
            last = e
            print(f"寄信第 {attempt + 1} 次失敗（port {port}）：{e}")
            import time
            time.sleep(5)
    raise SystemExit(f"寄信失敗：{last}（多半是密碼不正確，或 Google 擋下新地點登入）")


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
    print(subject + "\n\n" + body)
    if not dry:
        send(subject, body)
        with open(SENT, "w", encoding="utf-8") as f:
            f.write(today)
        print("\n已寄出")
