"""動能型(買強)策略 vs 逢低型(買跌):同一套 10 年資料、同樣的訓練/測試驗證。
用法: python -m research.momentum      結果寫到 research/RESULTS_momentum.md
"""
import sys

import numpy as np
import pandas as pd

from . import study as S

H = (20, 60)


def build(prices, earn):
    idx = {}
    for m, s in S.INDEX.items():
        c = prices[s]["Close"]
        idx[m] = pd.DataFrame({"ic": c, "iret": c.pct_change(), "i126": c.pct_change(126)})
    rows = []
    for sym, df in prices.items():
        if sym in S.SKIP:
            continue
        m = S.mkt(sym)
        o, h, l, c, v = (df[k] for k in ("Open", "High", "Low", "Close", "Volume"))
        f = pd.DataFrame(index=df.index)
        f["sym"], f["mk"] = sym, m
        f = f.join(idx[m], how="left")
        f[["ic", "iret", "i126"]] = f[["ic", "iret", "i126"]].ffill()
        ret1 = c.pct_change()
        ma20, ma50, ma200 = (c.rolling(n).mean() for n in (20, 50, 200))
        vr = v / v.shift(1).rolling(20).mean()
        trend = (c > ma50) & (ma50 > ma200)
        f["r126x"] = c.pct_change(126) - f["i126"]          # 半年相對大盤
        f["hi252"] = c > h.shift(1).rolling(252).max()      # 創 52 週新高(收盤突破前高)
        f["hi20"] = c > h.shift(1).rolling(20).max()
        f["trend"] = trend
        f["vr"] = vr
        f["golden"] = (ma50 > ma200) & (ma50.shift(1) <= ma200.shift(1))
        f["lead_pull"] = trend & (l <= ma20 * 1.01) & (c >= ma20)            # 多頭股回測 20 日線守住
        # 逢低(目前的策略):≥2 條 + 比大盤多跌門檻
        dd20 = c / h.rolling(20).max() - 1
        from watch.indicators import rsi
        sma20 = ma20
        madip = (sma20 > sma20.shift(5)) & ((c / sma20 - 1).abs() <= 0.015)
        n = (ret1 <= -0.03).astype(int) + (dd20 <= -0.10) + (rsi(c, 14) <= 30) + madip
        exc = ret1 - f["iret"]
        f["dip"] = (n >= 2) & (exc <= (-0.03 if m == "US" else -0.04))
        f["dip_deep"] = f["dip"] & (dd20 <= -0.15) & (vr < 2)
        # 財報後跳空大漲(公布後兩天內漲贏大盤 5% 以上),隔天收盤進場
        f["earn_gap"] = False
        if sym in earn:
            tz = "America/New_York" if m == "US" else "Asia/Taipei"
            days = f.index
            for ts in earn[sym].index:
                e = days.searchsorted(pd.Timestamp(ts.tz_convert(tz).date()))
                if 1 <= e and e + 1 < len(days):
                    react = c.iloc[e + 1] / c.iloc[e - 1] - 1 - (f["ic"].iloc[e + 1] / f["ic"].iloc[e - 1] - 1)
                    if react >= 0.05:
                        f.iloc[e + 1, f.columns.get_loc("earn_gap")] = True
        for k in H:
            f[f"f{k}"] = c.shift(-k) / c - 1 - S.COST[m]
        f["dvol"] = (c * v).rolling(20).mean()
        rows.append(f.iloc[252:])
    A = pd.concat(rows)
    A.index.name = "date"
    A = A[A["dvol"] > 0]
    for k in H:
        A[f"x{k}"] = A[f"f{k}"] - A.groupby(["date", "mk"])[f"f{k}"].transform("mean")
    # 每天同市場半年相對強勢排前 10%
    A["rs_rank"] = A.groupby(["date", "mk"])["r126x"].rank(pct=True)
    return A


def entries(A, mask):
    m = mask.fillna(False).astype(bool)
    return m & ~m.groupby(A["sym"]).shift(1, fill_value=False)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    prices = pd.read_pickle(S.CACHE / "prices.pkl")
    A = build(prices, pd.read_pickle(S.CACHE / "earnings.pkl"))
    top = A["rs_rank"] >= 0.9
    strat = {
        "逢低(目前)": A["dip"],
        "逢低 + 跌深15% + 沒爆量": A["dip_deep"],
        "創 52 週新高": A["hi252"],
        "創 52 週新高 + 量 ≥1.5 倍": A["hi252"] & (A["vr"] >= 1.5),
        "多頭排列中突破 20 日高": A["trend"] & A["hi20"],
        "半年相對強勢前 10%(進入當天)": top,
        "強勢前 10% + 創 52 週新高": top & A["hi252"],
        "強勢前 10% 回測 20 日線守住": top & A["lead_pull"],
        "黃金交叉(50 日上穿 200 日)": A["golden"],
        "財報後跳空漲贏大盤 5%": A["earn_gap"],
    }
    n_sym = {mk: A[A.mk == mk].sym.nunique() for mk in ("US", "TW")}
    out = ["# 動能型 vs 逢低型(10 年、美股 %d 檔 / 台股 %d 檔)" % (n_sym["US"], n_sym["TW"]), "",
           "超額 = 減掉同日同市場所有股票平均;勝率 = 持有期間絕對報酬 > 0 的比例(已扣成本);"
           "次數/年 = 換算成 34 檔清單每年大約幾次;t 依月份叢集。", ""]
    for k in H:
        out += [f"## 持有 {k} 個交易日", "",
                "| 策略 | 市場 | 次數/年 | 訓練 超額/勝率 (t) | 測試 超額/勝率 (t) |", "|---|---|---:|---:|---:|"]
        for name, mask in strat.items():
            e = entries(A, mask)
            for mk in ("US", "TW"):
                cells = []
                for per in (S.TRAIN, S.TEST):
                    d = A[e & (A.mk == mk) & (A.index >= per[0]) & (A.index <= per[1])].dropna(subset=[f"x{k}"])
                    if len(d) < 30:
                        cells.append("—")
                        continue
                    t = S.cluster_t(d[f"x{k}"], "M")
                    cells.append(f"{d[f'x{k}'].mean() * 100:+.2f}% / {(d[f'f{k}'] > 0).mean() * 100:.0f}% ({t:+.1f})")
                yrs = (A.index.max() - A.index.min()).days / 365.25
                per_year = e[(A.mk == mk)].sum() / yrs / n_sym[mk] * 34
                out.append(f"| {name} | {mk} | {per_year:.0f} | {cells[0]} | {cells[1]} |")
            print(k, name, flush=True)
        out.append("")
    (S.ROOT / "research" / "RESULTS_momentum.md").write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
