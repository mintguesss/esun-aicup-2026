"""評級條件研究:對「已觸發的訊號」(≥2 條 + 比大盤多跌門檻),逐一測候選條件,
看「有這個條件 vs 沒有」之後 20 天的超額報酬差多少;訓練期挑、測試期驗證,台美分開看。
最後回測評級本身:A 是否真的比 C 好。
用法: python -m research.features      結果寫到 research/RESULTS_features.md
"""
import sys

import numpy as np
import pandas as pd

from watch.indicators import rsi

from . import study as S

THR = {"US": -0.03, "TW": -0.04}     # 和 config 的 markets 一致
FEATURES = {   # 名稱: (說明, 預期方向 +1=有比較好)
    "up200": ("個股站上 200 日線", +1),
    "own_pos": ("本檔過去同類訊號 20 天中位數 > 0(至少 5 次)", +1),
    "no_earn": ("接下來 28 天內沒有財報", +1),
    "regime": ("大盤在 200 日線上", +1),
    "rs120": ("過去 120 天漲贏大盤", +1),
    "deep_exc": ("當天比大盤多跌 6% 以上", +1),
    "volspike": ("爆量(量 ≥ 20 日均量 2 倍)", +1),
    "rsi30": ("RSI14 ≤ 30", +1),
    "deep_pull": ("距 20 日高點跌 15% 以上", +1),
    "close_strong": ("收在當天區間上半部(低點有買盤)", +1),
    "gap_down": ("開盤跳空跌 3% 以上", +1),
    "streak3": ("連跌 3 天以上", +1),
    "mkt_selloff": ("大盤當天跌 2% 以上", +1),
    "extended": ("股價高於 200 日線 50% 以上", +1),
    "earn_recent": ("7 天內剛公布財報(財報後下跌)", +1),
    "highvol": ("20 天波動 ≥ 30%", +1),
    "near_high60": ("前一天還在 60 日高點附近(5% 內)", +1),
}


def build(prices, earn):
    rows = []
    idx = {}
    for m, s in S.INDEX.items():
        c = prices[s]["Close"]
        idx[m] = pd.DataFrame({"ic": c, "iret": c.pct_change(), "ireg": c > c.rolling(200).mean(), "i120": c.pct_change(120)})
    for sym, df in prices.items():
        if sym in S.SKIP:
            continue
        m = S.mkt(sym)
        o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume"))
        f = pd.DataFrame(index=df.index)
        f["sym"], f["mk"], f["c"] = sym, m, c
        f = f.join(idx[m], how="left")
        f[["ic", "iret", "i120"]] = f[["ic", "iret", "i120"]].ffill()
        f["ireg"] = f["ireg"].astype("boolean").ffill().fillna(False).astype(bool)
        f["ret1"] = c.pct_change()
        f["exc"] = f["ret1"] - f["iret"]
        f["dd20"] = c / h.rolling(20).max() - 1
        f["rsi14"] = rsi(c, 14)
        sma20 = c.rolling(20).mean()
        madip = (sma20 > sma20.shift(5)) & ((c / sma20 - 1).abs() <= 0.015)
        f["n"] = (f["ret1"] <= -0.03).astype(int) + (f["dd20"] <= -0.10) + (f["rsi14"] <= 30) + madip
        ma200 = c.rolling(200).mean()
        f["up200"] = c > ma200
        f["regime"] = f["ireg"]
        f["rs120"] = (c.pct_change(120) - f["i120"]) > 0
        f["deep_exc"] = f["exc"] <= -0.06
        f["volspike"] = v / v.shift(1).rolling(20).mean() >= 2
        f["rsi30"] = f["rsi14"] <= 30
        f["deep_pull"] = f["dd20"] <= -0.15
        rng = (h - l).replace(0, np.nan)
        f["close_strong"] = ((c - l) / rng) >= 0.5
        f["gap_down"] = (o / c.shift(1) - 1) <= -0.03
        f["streak3"] = (f["ret1"] < 0) & (f["ret1"].shift(1) < 0) & (f["ret1"].shift(2) < 0)
        f["mkt_selloff"] = f["iret"] <= -0.02
        f["extended"] = (c / ma200 - 1) >= 0.5
        f["highvol"] = c.pct_change().rolling(60).std() * np.sqrt(20) >= 0.30
        f["near_high60"] = (c.shift(1) / c.rolling(60).max().shift(1)) >= 0.95
        # 財報日(只用已知的公布日,不偷看未來的驚喜數字)
        f["no_earn"], f["earn_recent"] = True, False
        if sym in earn:
            tz = "America/New_York" if m == "US" else "Asia/Taipei"
            ed = pd.DatetimeIndex(sorted({pd.Timestamp(t.tz_convert(tz).date()) for t in earn[sym].index}))
            days = f.index.values.astype("datetime64[D]")
            e = ed.values.astype("datetime64[D]")
            pos = np.searchsorted(e, days, side="left")
            nxt = np.where(pos < len(e), e[np.minimum(pos, len(e) - 1)], np.datetime64("NaT"))
            prv = np.where(pos > 0, e[np.maximum(pos - 1, 0)], np.datetime64("NaT"))
            dn = (nxt - days).astype("timedelta64[D]").astype(float)
            dp = (days - prv).astype("timedelta64[D]").astype(float)
            f["no_earn"] = ~(dn <= 28)
            f["earn_recent"] = dp <= 7
        f["f20"] = c.shift(-20) / c - 1 - S.COST[m]
        f["f60"] = c.shift(-60) / c - 1 - S.COST[m]
        f["dvol"] = (c * v).rolling(20).mean()
        thr = THR[m]
        sel = (f["n"] >= 2) & (f["exc"] <= thr)
        f["entry"] = sel & ~sel.shift(1, fill_value=False)
        rows.append(f.iloc[200:])
    A = pd.concat(rows)
    A.index.name = "date"
    A = A[A["dvol"] > 0]
    A["x20"] = A["f20"] - A.groupby(["date", "mk"])["f20"].transform("mean")
    A["x60"] = A["f60"] - A.groupby(["date", "mk"])["f60"].transform("mean")
    E = A[A["entry"]].reset_index()   # 每筆訊號一個唯一列號,避免同日不同股互相覆蓋
    # 本檔過去同類訊號(20 天後結果已知的)中位數 > 0 —— 只用當下已經知道的資料
    own = pd.Series(False, index=E.index)
    for _, g in E.groupby("sym"):
        g = g.sort_values("date")
        dates, res = g["date"].values, g["f20"].values
        for k, (i, d) in enumerate(zip(g.index, dates)):
            known = [res[j] for j in range(k) if not np.isnan(res[j]) and dates[j] + np.timedelta64(30, "D") <= d]
            own[i] = len(known) >= 5 and float(np.median(known)) > 0
    E["own_pos"] = own
    return E.set_index("date")


def diff_t(d, feat):
    g = d.groupby([d.index.to_period("M"), d[feat]])["x20"].mean().unstack()
    if True not in g or False not in g:
        return np.nan
    m = (g[True] - g[False]).dropna()
    return m.mean() / (m.std(ddof=1) / np.sqrt(len(m))) if len(m) > 5 and m.std() > 0 else np.nan


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    prices = pd.read_pickle(S.CACHE / "prices.pkl")
    earn = pd.read_pickle(S.CACHE / "earnings.pkl")
    E = build(prices, earn).dropna(subset=["x20"])
    out = ["# 評級條件研究(已觸發訊號之後 20 個交易日的超額報酬)", "",
           f"訊號數:{len(E)}(美股 {(E.mk == 'US').sum()}、台股 {(E.mk == 'TW').sum()})。"
           "超額 = 減掉同一天同市場所有股票的平均。差 = 有此條件 − 沒有此條件。t 依月份叢集。", "",
           "| 條件 | 市場 | 訓練 有/無 次數 | 訓練 差 (t) | 測試 有/無 次數 | 測試 差 (t) |", "|---|---|---|---:|---|---:|"]
    keep = []
    for feat, (desc, _) in FEATURES.items():
        diffs = []
        for mk in ("US", "TW"):
            cells = []
            for per in (S.TRAIN, S.TEST):
                d = E[(E.mk == mk) & (E.index >= per[0]) & (E.index <= per[1])]
                a, b = d[d[feat]], d[~d[feat]]
                df_ = a["x20"].mean() - b["x20"].mean() if len(a) and len(b) else np.nan
                diffs.append(df_)
                cells.append((len(a), len(b), df_, diff_t(d, feat)))
            out.append(f"| {desc} | {mk} | {cells[0][0]}/{cells[0][1]} | {cells[0][2] * 100:+.2f}% ({cells[0][3]:+.1f}) | "
                       f"{cells[1][0]}/{cells[1][1]} | {cells[1][2] * 100:+.2f}% ({cells[1][3]:+.1f}) |")
        ok = all(x == x for x in diffs) and (all(x > 0.002 for x in diffs) or all(x < -0.002 for x in diffs))
        if ok:
            keep.append((feat, 1 if diffs[0] > 0 else -1))
        print(feat, [f"{x * 100:+.2f}" for x in diffs], "一致" if ok else "", flush=True)
    out += ["", "四格(台美 × 訓練測試)方向一致且差距都 > 0.2% 的條件:" + (
        "、".join(f"{FEATURES[f][0]}({'好' if s > 0 else '差'})" for f, s in keep) or "無")]

    # ---- 評級回測:舊的三條 vs 新的(一致條件計分)
    def grade_old(d):
        pts = d["up200"].astype(int) + d["own_pos"].astype(int) + d["no_earn"].astype(int)
        return np.where(pts == 3, "A", np.where(pts == 2, "B", "C"))

    def score_new(d):
        return sum((d[f] if s > 0 else ~d[f]).astype(int) for f, s in keep) if keep else pd.Series(0, index=d.index)

    tr = E[(E.index >= S.TRAIN[0]) & (E.index <= S.TRAIN[1])]
    sc_tr = score_new(tr)
    qa, qc = np.quantile(sc_tr, 0.75), np.quantile(sc_tr, 0.25)  # 訓練期定 A/C 門檻(前 25% / 後 25%)

    def grade_new(d):
        sc = score_new(d)
        return np.where(sc >= qa, "A", np.where(sc <= qc, "C", "B"))
    out += ["", f"新評級分數門檻(訓練期定):分數 ≥ {qa:g} 為 A、≤ {qc:g} 為 C,其餘 B。", "",
            "| 評級方式 | 市場 | 期間 | A 次數/超額/勝率 | B 次數/超額/勝率 | C 次數/超額/勝率 | A−C |", "|---|---|---|---|---|---|---:|"]
    for name, fn in (("舊(3 項)", grade_old), ("新(一致條件計分)", grade_new)):
        for mk in ("US", "TW"):
            for pname, per in (("訓練", S.TRAIN), ("測試", S.TEST)):
                d = E[(E.mk == mk) & (E.index >= per[0]) & (E.index <= per[1])].copy()
                d["g"] = fn(d)
                cells, m = [], {}
                for g in "ABC":
                    x = d[d.g == g]
                    m[g] = x["x20"].mean() if len(x) else np.nan
                    cells.append(f"{len(x)} / {m[g] * 100:+.2f}% / {(x['f20'] > 0).mean() * 100:.0f}%" if len(x) else "0")
                out.append(f"| {name} | {mk} | {pname} | {cells[0]} | {cells[1]} | {cells[2]} | {(m['A'] - m['C']) * 100:+.2f}% |")
    (S.ROOT / "research" / "RESULTS_features.md").write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
