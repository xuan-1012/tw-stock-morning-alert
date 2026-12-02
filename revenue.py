"""Monthly revenue for every listed + OTC company, kept in data/revenue/YYYYMM.csv (code, rev, rev_ly; thousand NT$).

Source: MOPS summary pages via the mopsov.twse.com.tw mirror (mops.twse.com.tw refuses requests from abroad).
Companies must report month M by the 10th of M+1, so month M is only fetched on/after the 11th of M+1 -- before
that the page is incomplete. One page per market, ~40 s each, sometimes dropped: retried.
"""
import io
import time
import urllib.request
from datetime import date
from pathlib import Path

import pandas as pd

DIR = Path(__file__).resolve().parent / "data" / "revenue"


def _page(market, y, m):
    url = f"https://mopsov.twse.com.tw/nas/t21/{market}/t21sc03_{y - 1911}_{m}_0.html"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        html = r.read().decode("big5", "ignore")
    rows = []
    for t in pd.read_html(io.StringIO(html)):
        if t.shape[1] < 10:
            continue
        t.columns = [str(c[-1] if isinstance(c, tuple) else c).replace(" ", "") for c in t.columns]
        if "公司代號" in t.columns:
            t = t[t["公司代號"].astype(str).str.fullmatch(r"\d{4}")]
            rows.append(t[["公司代號", "當月營收", "去年當月營收"]])
    d = pd.concat(rows)
    d.columns = ["code", "rev", "rev_ly"]
    return d


def latest_complete(today):
    """The newest revenue month that is complete on `today` (a date): last month from the 11th, else the one before."""
    y, m = today.year, today.month - (1 if today.day >= 11 else 2)
    while m < 1:
        y, m = y - 1, m + 12
    return y, m


def ensure(today):
    """Fetch the newest complete month if it is missing. Returns 'YYYYMM' of the newest file on disk."""
    DIR.mkdir(parents=True, exist_ok=True)
    y, m = latest_complete(today)
    f = DIR / f"{y}{m:02d}.csv"
    if not f.exists():
        parts = []
        for mk in ("sii", "otc"):
            for tries in range(4):
                try:
                    parts.append(_page(mk, y, m))
                    break
                except Exception as e:                    # noqa: BLE001
                    print("月營收下載失敗", mk, y, m, e)
                    time.sleep(10)
        if len(parts) == 2:
            pd.concat(parts).drop_duplicates("code").to_csv(f, index=False)
    files = sorted(DIR.glob("*.csv"))
    return files[-1].stem if files else None


def panel():
    """DataFrame index=month 'YYYYMM', columns=code: (rev, rev_ly)."""
    rv, ly = {}, {}
    for f in sorted(DIR.glob("*.csv")):
        d = pd.read_csv(f, dtype={"code": str}).drop_duplicates("code").set_index("code")
        rv[f.stem] = pd.to_numeric(d.rev, errors="coerce")
        ly[f.stem] = pd.to_numeric(d.rev_ly, errors="coerce")
    return pd.DataFrame(rv).T.sort_index(), pd.DataFrame(ly).T.sort_index()


def facts(month=None):
    """{code: {"month", "yoy" %, "hi12" bool}} for the newest (or given) month."""
    R, RL = panel()
    if R.empty:
        return {}
    month = month or R.index[-1]
    yoy = (R.loc[month] / RL.loc[month].where(RL.loc[month] > 0) - 1) * 100
    win = R.loc[:month].tail(12)
    hi = (R.loc[month] >= win.max()) if len(win) >= 12 else pd.Series(False, index=R.columns)
    out = {}
    for c in R.columns:
        if pd.notna(R.loc[month, c]):
            out[c] = {"month": month, "yoy": None if pd.isna(yoy.get(c)) else round(float(yoy[c]), 1),
                      "hi12": bool(hi.get(c, False))}
    return out


def s3_picks(month, codes, top=20):
    """Variant C of research/revenue_momentum.py: revenue at a 12-month high and YoY > 0, top `top` by YoY,
    among `codes` (the liquid universe)."""
    f = facts(month)
    cand = [(v["yoy"], c) for c, v in f.items() if c in codes and v["hi12"] and v["yoy"] is not None and v["yoy"] > 0]
    return [c for _, c in sorted(cand, reverse=True)[:top]]
