"""畫初賽成績圖(讀 data/daily_results.csv,輸出到 docs/img/)。

    python scripts/plot_results.py

需要 matplotlib;中文字型依序找 Microsoft JhengHei、Noto Sans CJK TC、PingFang TC。
"""
import csv
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "img"

FONTS = ["Microsoft JhengHei", "Noto Sans CJK TC", "Noto Sans TC", "PingFang TC", "Heiti TC"]
have = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams["font.family"] = [f for f in FONTS if f in have] or ["sans-serif"]
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams.update({"axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
                     "grid.color": "#e5e7eb", "grid.linewidth": 0.8, "font.size": 11})

US, BENCH, MED, TOP, CUT = "#2563eb", "#6b7280", "#d97706", "#059669", "#dc2626"


def load():
    rows = list(csv.DictReader(open(ROOT / "data" / "daily_results.csv", encoding="utf-8")))
    num = lambda v: float(v) if v not in ("", None) else None
    for r in rows:
        r["d"] = datetime.strptime(r["date"], "%Y-%m-%d")
        for k in list(r):
            if k not in ("date", "d"):
                r[k] = num(r[k])
    return rows


def axis_dates(ax):
    ax.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=mdates.MO))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m/%d"))


def series(rows, k):
    pts = [(r["d"], r[k]) for r in rows if r[k] is not None]
    return [p[0] for p in pts], [p[1] for p in pts]


def cum_chart(rows):
    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=150)
    for k, label, c, kw in [("student_top_cum_pct", "學生組第 1 名", TOP, {"lw": 1.4}),
                            ("bench_0050_cum_pct", "0050(未含配息)", BENCH, {"lw": 1.6, "ls": "--"}),
                            ("median_cum_pct", "全體中位數", MED, {"lw": 1.6}),
                            ("cum_pct", "我們(TEAM_11886)", US, {"lw": 2.6})]:
        x, y = series(rows, k)
        ax.plot(x, y, color=c, label=label, **kw)
    x, y = series(rows, "student_6th_cum_pct")
    ax.plot(x, y, color=CUT, marker="o", ms=4, lw=1.2, label="學生組第 6 名(晉級門檻,僅有最後 5 天)")
    for r in rows:
        if r["rebalance"]:
            ax.axvline(r["d"], color="#cbd5e1", lw=0.8, zorder=0)
    ax.axhline(0, color="#9ca3af", lw=0.8)
    last = rows[-1]
    ax.annotate(f"{last['cum_pct']:+.1f}%", (last["d"], last["cum_pct"]), xytext=(6, -4),
                textcoords="offset points", color=US, fontweight="bold")
    r24 = next(r for r in rows if r["date"] == "2026-11-24")
    ax.annotate("11/24 大反彈日\n(同時是調整日)", (r24["d"], r24["cum_pct"]), xytext=(-110, 40),
                textcoords="offset points", arrowprops={"arrowstyle": "->", "color": "#475569"}, color="#334155")
    ax.set_ylabel("累積報酬(%)")
    ax.set_title("累積報酬:我們 vs 0050 vs 全體中位數(灰色直線 = 完整調整日)", loc="left", fontsize=13)
    axis_dates(ax)
    ax.legend(loc="lower left", fontsize=9, frameon=False)
    fig.tight_layout()
    fig.savefig(OUT / "cum_return.png")


def rank_chart(rows):
    fig, ax = plt.subplots(figsize=(10, 4.6), dpi=150)
    x, y = series(rows, "student_rank")
    tot = [r["student_total"] for r in rows if r["student_rank"] is not None]
    pct = [a / b * 100 for a, b in zip(y, tot)]
    ax.plot(x, pct, color=US, lw=2.4, marker="o", ms=4)
    for xi, yi, p, ti in zip(x, y, pct, tot):
        if xi.strftime("%m/%d") in ("10/28", "11/02", "11/20", "11/24", "11/27"):
            ax.annotate(f"{int(yi)} / {int(ti)} 名", (xi, p), xytext=(7, -3), textcoords="offset points",
                        ha="left", va="center", fontsize=9, color="#1e3a8a", fontweight="bold",
                        bbox={"boxstyle": "round,pad=0.2", "fc": "white", "ec": "none", "alpha": 0.85})
    ax.axhline(50, color=MED, lw=1, ls="--")
    ax.text(x[-1], 48, "學生組中段", color=MED, fontsize=9, ha="right", va="bottom")
    ax.invert_yaxis()
    ax.set_ylim(100, 0)
    ax.set_ylabel("學生組名次百分位(%,越上面越好)")
    ax.set_title("學生組名次走勢(參賽隊數每天會變,所以用百分位)", loc="left", fontsize=13)
    axis_dates(ax)
    fig.tight_layout()
    fig.savefig(OUT / "rank.png")


def excess_chart(rows):
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(10, 6.2), dpi=150, sharex=True,
                                  gridspec_kw={"height_ratios": [3, 1.2]})
    xb = [r["d"] for r in rows]
    ex_b = [r["cum_pct"] - r["bench_0050_cum_pct"] for r in rows]
    ax.plot(xb, ex_b, color=BENCH, lw=2, label="減 0050")
    x, y = series(rows, "median_cum_pct")
    ours = {r["d"]: r["cum_pct"] for r in rows}
    ax.plot(x, [ours[a] - b for a, b in zip(x, y)], color=MED, lw=2, label="減全體中位數")
    ax.axhline(0, color="#9ca3af", lw=0.8)
    ax.fill_between(xb, ex_b, 0, where=[v < 0 for v in ex_b], color=BENCH, alpha=0.12)
    ax.set_ylabel("累積報酬差(百分點)")
    ax.set_title("相對表現:下跌段領先,反彈段落後", loc="left", fontsize=13)
    ax.legend(loc="upper left", fontsize=9, frameon=False)
    stops = [r["stops"] for r in rows]
    ax2.bar(xb, stops, color=CUT, width=0.6, label="停損出場檔數")
    ax2b = ax2.twinx()
    ax2b.plot(xb, [r["cash_after_pct"] for r in rows], color="#0f766e", lw=1.6, label="委託後現金比(%)")
    ax2b.set_ylim(0, 30)
    ax2b.spines["right"].set_visible(True)
    ax2.set_ylabel("停損檔數")
    ax2b.set_ylabel("現金 %")
    ax2.set_ylim(0, 4)
    h1, l1 = ax2.get_legend_handles_labels()
    h2, l2 = ax2b.get_legend_handles_labels()
    ax2.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8, frameon=False, ncol=2)
    axis_dates(ax2)
    fig.tight_layout()
    fig.savefig(OUT / "relative.png")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    rows = load()
    cum_chart(rows)
    rank_chart(rows)
    excess_chart(rows)
    print("→", OUT)
