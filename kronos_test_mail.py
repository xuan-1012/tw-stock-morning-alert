"""Send the latest Kronos forecast with its K-line charts (whatever date it is for).
  python kronos_test_mail.py               # 【測試】 mail, to check how the charts look in the inbox
  python kronos_test_mail.py --supplement  # 【Kronos 補充】: the PC ran late (after the 06:40 morning mail)
Run by the manual workflow 「Kronos 測試信」 (the PC triggers it with supplement=true when it runs late)."""
import json
import os
import sys

import kronos_view
from notify import send

k = json.load(open(os.path.join(kronos_view.DATA, "kronos_pred.json"), encoding="utf-8"))
day = k["date"]
sup = "--supplement" in sys.argv
lines = kronos_view.lines(day)
imgs = kronos_view.charts(day)
first = (f"今天早上 5:30 電腦沒開，Kronos 在開機後補算完成；開盤前的信裡沒有這段，補寄給你（預測對象：{day}）。" if sup else
         f"這是測試信，確認 K 線圖在信箱裡的樣子（預測對象：{day}，用 {k['base_day']} 收盤的資料）。")
body = [first, ""] + lines + \
    ["", "橘色 = Claude：橘線是 Claude 判斷最有可能的走勢（過去 5 年相似情況裡最典型的一段真實走勢），淡橘色是中間 6 成範圍；藍色 = Kronos 預測；灰線 20 日、紫線 60 日均線。"]
print("\n".join(body))
send(f"{'【Kronos 補充】' if sup else '【測試】Kronos K 線圖'}｜{day}", "\n".join(body), images=imgs)
print("已寄出", list(imgs))
