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
