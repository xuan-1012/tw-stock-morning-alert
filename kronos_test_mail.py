"""Send a 【測試】 mail with the latest Kronos forecast and its K-line charts (whatever date it is for), to check how
the charts look in the inbox. Run by the manual workflow 「Kronos 測試信」."""
import json
import os

import kronos_view
from notify import send

k = json.load(open(os.path.join(kronos_view.DATA, "kronos_pred.json"), encoding="utf-8"))
day = k["date"]
lines = kronos_view.lines(day)
imgs = kronos_view.charts(day)
body = [f"這是測試信，確認 K 線圖在信箱裡的樣子（預測對象：{day}，用 {k['base_day']} 收盤前的資料）。", ""] + lines + \
    ["", "藍色虛線 = Kronos 預測的中間走勢，淡藍色範圍 = 8 次模擬中間 6 成落在的區間；橘線 20 日均線、紫線 60 日均線。"]
print("\n".join(body))
send(f"【測試】Kronos K 線圖｜{day}", "\n".join(body), images=imgs)
print("已寄出", list(imgs))
