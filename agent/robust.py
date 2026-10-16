"""參數穩健性:比賽版(H1)的每個參數前後動一點,看結果是不是只在剛好那組參數才好(過度擬合的警訊)。
另外看成交價改成收盤價、加上同產業上限的影響。
用法: python -m agent.robust      結果寫到 docs/ROBUSTNESS.md
"""
import sys

from . import backtest as B
from . import prices as P
from . import strategy as S
from . import universe
from .paths import ROOT

BASE = S.AGGRESSIVE
CASES = [
    ("基準:比賽版(13 檔各 7.2%)", {}, {}),
    ("動能股 9 檔(各 8.5%)", dict(n_sat=9, sat_w=0.765, sat_w_bear=0.63), {}),
    ("動能股 11 檔(各 8.5%)", dict(n_sat=11), {}),
    ("動能股 15 檔(各 6.2%)", dict(n_sat=15), {}),
    ("動能股 17 檔(各 5.5%)", dict(n_sat=17), {}),
    ("排名掉出前 12 才換", dict(sat_keep_rank=12), {}),
    ("排名掉出前 20 才換", dict(sat_keep_rank=20), {}),
    ("跌破 20 日線出場", dict(trail_ma=20), {}),
    ("跌破 100 日線出場", dict(trail_ma=100), {}),
    ("停損 −10%", dict(stop=-0.10), {}),
    ("停損 −20%", dict(stop=-0.20), {}),
    ("不看市場環境", dict(regime=False), {}),
    ("每 3 天調整", {}, dict(every=3)),
    ("每 10 天調整", {}, dict(every=10)),
    ("成交價改用隔天開盤(舊做法)", {}, dict(exec_px="open")),
    ("同產業最多 3 檔", dict(max_per_ind=3), {}),
    ("同產業最多 2 檔", dict(max_per_ind=2), {}),
]


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    prices = P.load()
    uni = universe.load()
    start, end = prices["0050.TW"].index[260], prices["0050.TW"].index[-1]
    Fs = {}
    out = ["# 參數穩健性(比賽版,一次只改一個參數)", "",
           "一個月 = 任意 23 個交易日。好的策略應該在參數附近都差不多;只有某一組特別好就是過度擬合的警訊。", "",
           "| 變動 | 年化 / 最大回檔 / 夏普 | 一個月平均 | >+20% 機率(全期 / 2022~) | 最好 1% | 最差 5% | 違規天數 |",
           "|---|---|---:|---:|---:|---:|---:|"]
    for name, kw, run_kw in CASES:
        p = BASE.but(**kw)
        F = Fs.setdefault(p.trail_ma, S.build(prices, uni, p.trail_ma))
        res = B.run(F, p, start, end, **run_kw)
        r, _ = B.windows(res["nav"])
        t = r[r.index > B.TRAIN_END]
        out.append(f"| {name} | {B.fmt_stats(B.stats(res['nav']))} | {r.mean():+.1%} | "
                   f"{(r > 0.2).mean():.1%} / {(t > 0.2).mean():.1%} | {r.quantile(.99):+.1%} | "
                   f"{r.quantile(.05):+.1%} | {res['viol'].mean():.1%} |")
        print(out[-1], flush=True)
    (ROOT / "docs" / "ROBUSTNESS.md").write_text("\n".join(out) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
