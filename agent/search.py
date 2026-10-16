"""策略搜尋:用同一把尺比較各種選股方法,目標是「一個月賺最多」(初賽長度 23 個交易日)。

每個版本都算:
  - 10 年、5 種調整日錯開方式的平均(避免挑到運氣好的那組):年化、最大回檔、一個月平均報酬、
    一個月 >+10% / >+20% 的機率(全期 / 2022 年後)、最差 5% 的月份、違規天數
  - 近三個月 13 個不同起跑日的一個月:贏 0050 幾次、平均差多少、最近一個月的報酬

    python -m agent.search price        價格類(短期動能、突破爆量、風險調整動能…)
    python -m agent.search rev          營收類(需要 cache/revenue.pkl)
    python -m agent.search flow         法人籌碼類(需要 cache/flows.pkl)
    python -m agent.search combo        組合
結果附加到 docs/STRATEGY_SEARCH.md
"""
import sys
import time

import numpy as np
import pandas as pd

from . import backtest as B
from . import prices as P
from . import strategy as S
from . import universe
from .paths import ROOT

OUT = ROOT / "docs" / "STRATEGY_SEARCH.md"
HEAD = ("| 版本 | 年化 | 最大回檔 | 一個月平均 | >+10% | >+20%(全期/2022~) | 最差 5% | 違規 | 近三個月贏 0050 | 近三個月平均差 | 最近一個月 |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")


def evaluate(F, prices, p, phases=5, recent=13):
    cal, end = F.C.index, F.C.index[-1]
    idx = prices["0050.TW"]["Close"].reindex(cal).ffill()
    rows = []
    for k in range(phases):
        res = B.run(F, p, cal[260 + k], end)
        r, _ = B.windows(res["nav"])
        t = r[r.index > B.TRAIN_END]
        st = B.stats(res["nav"])
        rows.append((st["年化"], st["最大回檔"], r.mean(), (r > 0.1).mean(), (r > 0.2).mean(), (t > 0.2).mean(),
                     r.quantile(.05), res["viol"].mean()))
    a = np.array(rows).mean(axis=0)
    rec, last = [], None
    for i in range(len(cal) - 1 - 23 - 5 * (recent - 1), len(cal) - 23, 5):
        nav = B.run(F, p, cal[i], cal[i + 23])["nav"]
        mine = nav.iloc[-1] / nav.iloc[0] - 1
        rec.append(mine - (idx.iloc[i + 23] / idx.iloc[i] - 1))
        last = mine
    rec = np.array(rec)
    return (f"{a[0]:+.1%} | {a[1]:.0%} | {a[2]:+.1%} | {a[3]:.1%} | {a[4]:.1%} / {a[5]:.1%} | {a[6]:+.1%} | {a[7]:.2%} | "
            f"{int((rec > 0).sum())}/{len(rec)} | {rec.mean():+.1%} | {last:+.1%}")


def run(title, variants, F=None, prices=None):
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    prices = prices or P.load()
    F = F or S.build(prices, universe.load(), 50)
    out = [f"\n## {title}({time.strftime('%Y-%m-%d %H:%M')})\n", HEAD]
    for name, p in variants.items():
        line = f"| {name} | {evaluate(F, prices, p)} |"
        out.append(line)
        print(line, flush=True)
    with open(OUT, "a", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


BASE = S.AGGRESSIVE


def price_variants():
    return {f"現行:半年報酬+距 52 週高點": BASE,
            "只看 1 個月報酬": BASE.but(score="r20"),
            "只看 3 個月報酬": BASE.but(score="r60"),
            "1 個月+3 個月+距 52 週高點": BASE.but(score="short_mix"),
            "半年報酬 ÷ 波動(風險調整)": BASE.but(score="volmom"),
            "現行 + 近 10 天創新高爆量加分": BASE.but(score="breakout")}


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else "price"
    if not OUT.exists():
        OUT.write_text("# 策略搜尋:一個月賺最多\n\n" + __doc__.split("\n\n")[1] + "\n", encoding="utf-8")
    if what == "price":
        run("價格類", price_variants())
    elif what == "price2":
        run("價格類組合", {"3 個月報酬 + 爆量加分": BASE.but(score="r60_brk"),
                        "1 月+3 月+距高點 + 爆量加分": BASE.but(score="short_mix_brk"),
                        "3 個月報酬 + 距 52 週高點": BASE.but(score="r60_near")})
    elif what in ("rev", "flow"):
        from . import altscores
        prices = P.load()
        F = S.build(prices, universe.load(), 50)
        names = altscores.revenue_scores(F) if what == "rev" else altscores.flow_scores(F)
        if "--only" in sys.argv:
            names = [n for n in names if n in sys.argv[sys.argv.index("--only") + 1].split(",")]
        label = {"rev_yoy3": "近 3 月營收年增", "rev_accel": "營收年增加速", "rev_yoy_accel": "營收年增+加速",
                 "mix+rev_yoy3": "現行動能+營收年增", "mix+rev_accel": "現行動能+營收加速",
                 "mix+rev_high": "現行動能+營收創新高加分", "mix+rev_yoy3+accel": "現行動能×2+營收年增+加速",
                 "trust20": "投信 20 日買超", "trust5": "投信 5 日買超", "trust_streak": "投信連續買超",
                 "foreign20": "外資 20 日買超", "foreign5": "外資 5 日買超", "foreign_streak": "外資連續買超",
                 "mix+trust20": "現行動能+投信 20 日", "mix+foreign20": "現行動能+外資 20 日",
                 "mix+trust20+foreign20": "現行動能×2+投信+外資",
                 "r60+rev_accel": "3 月報酬+營收加速", "r60+rev_accel+brk": "3 月報酬+營收加速+爆量加分",
                 "mix+rev_accel+brk": "現行動能+營收加速+爆量加分", "rev_accel+brk": "營收加速+爆量加分",
                 "r60+near+rev_accel": "3 月報酬+距高點+營收加速", "r60+rev_accel+yoy3": "3 月報酬+營收加速+營收年增"}
        run("營收類" if what == "rev" else "法人籌碼類",
            ({} if "--only" in sys.argv else {"現行(對照)": BASE}) | {label.get(n, n): BASE.but(score=n) for n in names},
            F, prices)


if __name__ == "__main__":
    main()
