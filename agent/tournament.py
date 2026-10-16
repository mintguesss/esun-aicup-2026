"""比賽導向的比較:一萬多隊、每組取前 6 名,要的是「一個月大漲」的機率(右尾),不是平均報酬。

每個交易日都當成一次初賽開始,看接下來 23 個交易日的報酬分布。
用法: python -m agent.tournament      結果寫到 docs/TOURNAMENT.md
"""
import sys

import numpy as np
import pandas as pd

from . import backtest as B
from . import prices as P
from . import strategy as S
from . import universe
from .paths import ROOT

AGGR = dict(n_core=0, core_w=0.0, fill_w=0.003, sat_keep_rank=15, tsmc_w=0.0, regime=True)
G3 = dict(AGGR, n_sat=11, sat_w=0.935, sat_w_bear=0.77)
NOFIN = dict(G3, exclude_ind=("17",))
VARIANTS = {
    "C 穩健": (dict(), 5),
    "G3 比賽版(動能 11 檔各 8.5%)": (G3, 5),
    "H1 = G3,不買金融股": (NOFIN, 5),
    "★ 最終比賽版 = H1,動能 13 檔各 7.2%": (dict(NOFIN, n_sat=13), 5),
    "H2 = H1,10 檔各 9%(漲到 9.5% 減碼)": (dict(NOFIN, n_sat=10, sat_w=0.90, sat_w_bear=0.75, single_cap=0.09, trim_at=0.095), 5),
    "H3 = H1,10 檔各 9.5%(漲到 9.8% 減碼)": (dict(NOFIN, n_sat=10, sat_w=0.95, sat_w_bear=0.77, single_cap=0.095, trim_at=0.098), 5),
    "H4 = H1,大盤跌 2% 當天加做調整": (dict(NOFIN, rebal_drop=-0.02), 5),
    "H5 = H1,大盤跌 3% 當天加做調整": (dict(NOFIN, rebal_drop=-0.03), 5),
    "H6 = H1,大盤跌 2% 當天不賣 + 補被牽連的強勢股": (dict(NOFIN, rebal_drop=-0.02, panic=-0.02), 5),
    "H7 = H1,大盤跌 2% 當天不賣(不加做調整)": (dict(NOFIN, panic=-0.02), 5),
    "H8 = H1,修正期大盤跌 2% 把現金投進去": (dict(NOFIN, rebal_drop=-0.02, drop_deploy=True), 5),
    "H9 = H1,修正期大盤跌 3% 把現金投進去": (dict(NOFIN, rebal_drop=-0.03, drop_deploy=True), 5),
}


def tail(r):
    return (f"{r.mean():+.1%} | {(r > 0.10).mean():.1%} | {(r > 0.20).mean():.1%} | {r.quantile(.95):+.1%} | "
            f"{r.quantile(.99):+.1%} | {r.quantile(.05):+.1%} | {(r < -0.10).mean():.1%}")


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    prices = P.load()
    uni = universe.load()
    start = prices["0050.TW"].index[260]
    end = prices["0050.TW"].index[-1]
    Fs, navs = {}, {}
    navs["0050"] = B.bench_nav(Fs.setdefault(50, S.build(prices, uni, 50)), prices, start, end)["0050"]
    for name, (kw, every) in VARIANTS.items():
        p = S.DEFAULT.but(**kw)
        F = Fs.setdefault(p.trail_ma, S.build(prices, uni, p.trail_ma))
        res = B.run(F, p, start, end, every=every)
        navs[name] = res["nav"]
        print(name, B.fmt_stats(B.stats(res["nav"])), f"違規 {res['viol'].mean():.1%}", flush=True)
        navs[name].attrs["viol"] = res["viol"].mean()
    periods = {"全期": (start, end), "測試 2022~": (B.TRAIN_END, end),
               "最近一年": (end - pd.Timedelta(days=365), end)}
    out = ["# 比賽導向:一個月(23 個交易日)報酬分布", "",
           "每個交易日都當成初賽第一天。一萬多隊取前 6 名 ≈ 前 0.1%,要看的是右尾(大漲的機率),不是平均。",
           "股票池 = 官方 150 檔,有存活者偏差,絕對數字偏高;各版本之間的比較才有意義。成交照比賽規則:前一天收盤價算股數、當天均價成交。", "",
           "## 整段期間", "", "| 版本 | 年化 / 最大回檔 / 夏普 | 違規天數 |", "|---|---|---:|"]
    for name, nav in navs.items():
        out.append(f"| {name} | {B.fmt_stats(B.stats(nav))} | {nav.attrs.get('viol', 0):.1%} |")
    for pn, (a, b) in periods.items():
        out += ["", f"## {pn}", "",
                "| 版本 | 平均 | >+10% 機率 | >+20% 機率 | 最好 5% | 最好 1% | 最差 5% | <−10% 機率 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for name, nav in navs.items():
            r, _ = B.windows(nav)
            out.append(f"| {name} | {tail(r[(r.index >= a) & (r.index <= b)])} |")
    # 每年 10/26 ~ 11/27
    out += ["", "## 歷年和初賽同期(10/26~11/27)", "", "| 年 | " + " | ".join(navs) + " |", "|---|" + "---|" * len(navs)]
    for y in range(start.year, end.year):
        a, b = pd.Timestamp(f"{y}-10-26"), pd.Timestamp(f"{y}-11-27")
        cells = []
        for nav in navs.values():
            s0, s1 = nav[nav.index < a], nav[nav.index <= b]
            cells.append(f"{s1.iloc[-1] / s0.iloc[-1] - 1:+.1%}" if len(s0) else "—")
        out.append(f"| {y} | " + " | ".join(cells) + " |")
    (ROOT / "docs" / "TOURNAMENT.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
