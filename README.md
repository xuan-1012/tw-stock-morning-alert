# 開盤前提示（雲端）

每個台股交易日台北 05:40（日本 06:40），GitHub Actions 在雲端執行 `morning_alert.py`：

1. 抓台指期夜盤收盤（FinMind）和美股收盤
2. 用過去 2 年的「夜盤漲跌 → 隔天開盤跳空」關係，估今天加權指數與自選股的**開盤**區間（不猜收盤）
3. 寄信，並附上一個交易日的對答案

電腦關機也會寄。免費，不耗用 Claude 額度。

- 手動測試：GitHub 倉庫 → Actions → 開盤前提示 → Run workflow
- 改自選股：倉庫 Settings → Secrets and variables → Actions → Variables → `WATCH_CODES`（例：`2327,4909,2330`）
- 密碼放在倉庫 Settings → Secrets：`GMAIL_USER`、`GMAIL_APP_PASSWORD`、`MAIL_TO`（程式碼裡沒有任何密碼或信箱）
- 本機試跑（不寄信）：`python morning_alert.py --dry-run`

# 收盤分析（雲端）

每個交易日台北 15:10（日本 16:10），`evening_report.py` 下載當天全市場收盤（證交所＋櫃買中心，核對日期），存進 `data/market/`（保留最近 130 個交易日），寄出收盤分析：大盤漲跌家數、Claude S2 規則判斷、全市場掃描、自選股、早上開盤估計的對答案。模擬帳戶在使用者電腦上，不在這封信裡。

本機試跑：`python evening_report.py --dry-run --day=2026-11-19`
