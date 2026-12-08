"""系統健康檢查：確認該跑的排程都跑了、該更新的檔案都有更新。有問題才寄信，沒問題不打擾。

  python health.py evening   # 收盤分析最後一步：今天早上和今天收盤的東西都有沒有出來
  python health.py morning   # 開盤前提示最後一步：上一個交易日收盤的東西有沒有出來
  加 --dry-run 只印出來不寄信
只讀 data/ 裡的檔案，標準函式庫，幾秒跑完。
"""
import json
import os
import sys
from datetime import date, datetime, timedelta

from notify import TPE

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def read(name):
    p = os.path.join(DATA, name)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return f.read().strip()


def jdate(name, *keys):
    try:
        v = json.loads(read(name) or "{}")
        for k in keys:
            v = v[k]
        return str(v)[:10]
    except (KeyError, TypeError, ValueError):
        return None


def last_market_day():
    days = sorted(f[:8] for f in os.listdir(os.path.join(DATA, "market")) if f.endswith(".csv"))
    return f"{days[-1][:4]}-{days[-1][4:6]}-{days[-1][6:]}" if days else None


def prev_weekday(d):
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def check(mode, today):
    problems, md = [], last_market_day()
    if mode == "evening":
        if md != today:
            return [f"今天 {today} 的全市場收盤資料沒有存到（最新是 {md}）。如果今天是假日可以忽略。"]
        if read("morning_sent.txt") != today:
            problems.append("今天早上的開盤前提示沒有寄出")
        if jdate("morning_pred.json", "date") != today:
            problems.append("今天早上的開盤預測沒有產生")
        if (read("last_sent.txt") or "")[:10] != today:
            problems.append("今天的收盤分析信沒有寄出")
        for name, label in (("claude_account.json", "S2 模擬帳戶"), ("s3_account.json", "S3 模擬帳戶"),
                            ("s4_account.json", "S4 模擬帳戶")):
            if jdate(name, "last_day") != today:
                problems.append(f"{label}今天沒有更新")
    else:
        want = prev_weekday(date.fromisoformat(today)).isoformat()
        if md is None or md < want:
            problems.append(f"上一個交易日 {want} 的收盤資料沒有存到（最新是 {md}）。如果那天是假日可以忽略。")
        else:
            if (read("last_sent.txt") or "")[:10] != md:
                problems.append(f"{md} 的收盤分析信沒有寄出")
            if jdate("trend_list.json", "date") != md:
                problems.append(f"{md} 的趨勢清單沒有更新")
            if jdate("scoreboard.json", "updated") != md:
                problems.append(f"{md} 的成績單沒有更新")
        state = read("news_state.json")
        if state:
            sess = json.loads(state).get("session", "")
            if sess and sess < want:
                problems.append(f"盤後快訊最近一次在 {sess} 跑，昨晚可能沒有在跑")
    return problems


def main():
    mode = "morning" if "morning" in sys.argv else "evening"
    today = datetime.now(TPE).strftime("%Y-%m-%d")
    problems = check(mode, today)
    if not problems:
        print(f"{today} {mode}：一切正常")
        return
    now = datetime.now(TPE)
    # each run is triggered twice (main + backup): only the backup or a later run raises the alarm,
    # and only once a day per mode (data/health_sent.txt)
    early = (mode == "morning" and now.hour * 60 + now.minute < 6 * 60) or \
        (mode == "evening" and now.hour * 60 + now.minute < 15 * 60 + 45)
    if early and "--dry-run" not in sys.argv:
        print("首次執行發現問題，等備援那一次再確認：", problems)
        return
    sent = read("health_sent.txt") or ""
    if f"{today} {mode}" in sent:
        print("今天已經通知過：", problems)
        return
    body = [f"系統健康檢查｜{today}（{'開盤前' if mode == 'morning' else '收盤後'}）", "", "**【有問題的地方】**"]
    body += [f"**● {p}**" for p in problems]
    body += ["", "這封信是自動檢查寄的，只有出問題才會寄。跟 Claude 說「系統異常」，它會去查原因。"]
    print("\n".join(body))
    if "--dry-run" in sys.argv:
        return
    from notify import send
    send(f"【系統異常】{len(problems)} 個問題｜{today}", "\n".join(body))
    with open(os.path.join(DATA, "health_sent.txt"), "w", encoding="utf-8") as f:
        f.write((sent + "\n" if sent else "") + f"{today} {mode}")


if __name__ == "__main__":
    main()
