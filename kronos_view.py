"""Kronos forecast (made on the user's PC, data/kronos_pred.json) for the morning mail: text lines + K-line charts.

lines(today) -> mail lines, with [[IMG:<cid>]] where a chart goes; charts() -> {cid: png bytes}.
The direction is shown only while Kronos's live record (data/scoreboard.json "kronos") is not below 55% over its
last 40 judged calls; otherwise it is marked paused. Backtest (research/kronos_check.py, 2025-09..2026-11, data the
model never saw): next-day direction 51.1% on 17,074 calls, about a coin flip.
"""
import io
import json
import os

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
BACKTEST_NOTE = ("Kronos 回測（模型沒看過的 2025/9～2026/11）：明天收紅／收黑只猜對 51%；預測 20 天漲最多的股票反而輸大盤；"
                 "跟我們自己的模型合併時，最佳比重算出來 Kronos 幾乎是 0。所以 K 線圖可以看，預測方向不要當依據")


def load(today):
    p = os.path.join(DATA, "kronos_pred.json")
    if not os.path.exists(p):
        return None
    k = json.load(open(p, encoding="utf-8"))
    return k if k.get("date") == today else None


def live_record():
    try:
        sb = json.load(open(os.path.join(DATA, "scoreboard.json"), encoding="utf-8"))
        return (sb.get("kronos") or {}).get("last40") or {}
    except (OSError, ValueError):
        return {}


def lines(today):
    k = load(today)
    if not k or not k.get("stocks"):
        return []
    rec = live_record()
    paused = rec.get("n", 0) >= 20 and (rec.get("pct") or 0) < 55
    L = ["【走勢預測：Claude（歷史相似情況）＋ Kronos AI】（電腦每天 5:30 計算；圖上橘色 = Claude，藍色 = Kronos）"]
    for code, s in k["stocks"].items():
        if paused:
            d = "明天方向：暫停（最近實際命中率太低）"
        else:
            d = f"明天{s['call']}（8 次模擬裡 {round(s['p_up'] * 8)} 次收紅）"
        L.append(f"  {code} {s.get('name', '')}：昨收 {s['last']:g}")
        cl = s.get("claude")
        if cl:
            L.append(f"    Claude（過去 5 年 {cl['n']:,} 個相似例子，{cl['state']}）：20 天後上漲機率 {cl['p_up20'] * 100:.0f}%，"
                     f"中位數 {cl['med20']:+.1f}%")
        L.append(f"    Kronos：{d}｜5 天 {s['r5']:+.1f}%、20 天 {s['r20']:+.1f}%")
        L.append(f"[[IMG:k{code}]]")
    if rec.get("n"):
        L.append(f"  實際成績：最近 {rec['n']} 次猜對 {rec['hit']} 次（{rec['pct']}%）")
    L.append("  " + BACKTEST_NOTE)
    return L


def chart(code, s):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    bars = s["bars"]
    path = s["path"]
    n = len(bars)
    fig, (ax, axv) = plt.subplots(2, 1, figsize=(7.2, 3.6), dpi=110, sharex=True,
                                  gridspec_kw={"height_ratios": [3.2, 1], "hspace": 0.05})
    up_c, dn_c = "#d92d20", "#12875a"                   # Taiwan colours: red up, green down
    for i, (_, o, h, l, c, v) in enumerate(bars):
        col = up_c if c >= o else dn_c
        ax.vlines(i, l, h, color=col, linewidth=0.8)
        ax.add_patch(plt.Rectangle((i - 0.35, min(o, c)), 0.7, max(abs(c - o), 1e-6), color=col))
        axv.bar(i, v, width=0.7, color=col, alpha=0.6)
    xs = list(range(n - 1, n + len(path)))
    med = [bars[-1][4]] + [p["c"] for p in path]
    lo = [bars[-1][4]] + [p["lo"] for p in path]
    hi = [bars[-1][4]] + [p["hi"] for p in path]
    ax.fill_between(xs, lo, hi, color="#1d4ed8", alpha=0.12, linewidth=0)
    ax.plot(xs, med, color="#1d4ed8", linewidth=1.6, linestyle="--")
    cl = s.get("claude")
    if cl:
        cp = cl["path"]
        ax.fill_between(xs, [bars[-1][4]] + [p["lo"] for p in cp], [bars[-1][4]] + [p["hi"] for p in cp],
                        color="#ea580c", alpha=0.12, linewidth=0)
        for ex, lw in zip(cl.get("examples") or [], (1.0, 1.4, 1.0)):     # three real past cases: weak / middle / strong
            ax.plot(xs, [bars[-1][4]] + list(ex), color="#ea580c", linewidth=lw, alpha=0.85)
    closes = [b[4] for b in bars]
    for w, colr in ((20, "#9ca3af"), (60, "#8b5cf6")):
        if n >= w:
            ma = [sum(closes[i - w + 1:i + 1]) / w if i >= w - 1 else None for i in range(n)]
            ax.plot([i for i in range(n) if ma[i]], [m for m in ma if m], color=colr, linewidth=0.9)
    ax.axvline(n - 0.5, color="#9ca3af", linewidth=0.8, linestyle=":")
    ax.set_title(f"{code}   last {bars[-1][4]:g}   orange = Claude: 3 real past similar cases + 20-80% band   blue = Kronos",
                 fontsize=9, loc="left")
    ticks = [0, n // 2, n - 1, n + len(path) - 1]
    labels = [bars[0][0][5:], bars[n // 2][0][5:], bars[-1][0][5:], path[-1]["d"][5:]]
    axv.set_xticks(ticks)
    axv.set_xticklabels(labels, fontsize=8)
    ax.tick_params(labelsize=8)
    axv.tick_params(labelsize=7)
    axv.set_yticks([])
    for a in (ax, axv):
        for sp in ("top", "right"):
            a.spines[sp].set_visible(False)
    ax.set_xlim(-1, n + len(path))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def charts(today):
    k = load(today)
    out = {}
    for code, s in (k or {}).get("stocks", {}).items():
        try:
            out[f"k{code}"] = chart(code, s)
        except Exception as e:                          # noqa: BLE001 - a chart is a bonus
            print("K 線圖失敗", code, e)
    return out
