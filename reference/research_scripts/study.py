"""大範圍策略研究:訓練期挑方法,測試期只驗證一次。
資料:research/cache/prices.pkl(python -m research.fetch)、earnings.pkl(python -m research.fetch_earnings)
用法: python -m research.study            結果同時寫到 research/RESULTS_raw.md
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from watch.indicators import rsi

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "cache"
TRAIN = (pd.Timestamp("2016-10-01"), pd.Timestamp("2021-12-31"))
TEST = (pd.Timestamp("2022-01-01"), pd.Timestamp("2026-12-31"))
COST = {"US": 0.001, "TW": 0.005}
INDEX = {"US": "SPY", "TW": "0050.TW"}
SKIP = {"SPY", "QQQ", "SOXX", "^TWII", "0050.TW"}
OUT = []


def say(s=""):
    print(s, flush=True)
    OUT.append(s)


def mkt(sym):
    return "TW" if sym.endswith((".TW", ".TWO")) else "US"


# ---------------------------------------------------------------- 特徵
def build(prices, watch):
    idx = {}
    for m, s in INDEX.items():
        c = prices[s]["Close"]
        idx[m] = pd.DataFrame({"ic": c, "iret": c.pct_change(), "regime": c > c.rolling(200).mean(),
                               "iret20": c.pct_change(20)})
    rows = []
    for sym, df in prices.items():
        if sym in SKIP:
            continue
        m = mkt(sym)
        c, h = df["Close"], df["High"]
        f = pd.DataFrame(index=df.index)
        f["sym"], f["mk"], f["watch"] = sym, m, sym in watch
        f["c"] = c
        f["ret1"] = c.pct_change()
        f = f.join(idx[m], how="left")
        f[["ic", "iret", "iret20"]] = f[["ic", "iret", "iret20"]].ffill()
        f["regime"] = f["regime"].astype("boolean").ffill().fillna(False).astype(bool)
        f["exc"] = f["ret1"] - f["iret"]
        f["dd20"] = c / h.rolling(20).max() - 1
        f["rsi14"] = rsi(c, 14)
        sma20 = c.rolling(20).mean()
        f["sma20"] = sma20
        f["madip"] = (sma20 > sma20.shift(5)) & ((c / sma20 - 1).abs() <= 0.015)
        f["up200"] = c > c.rolling(200).mean()
        f["n"] = ((f["ret1"] <= -0.03).astype(int) + (f["dd20"] <= -0.10) + (f["rsi14"] <= 30) + f["madip"])
        cost = COST[m]
        for k in (5, 10, 20, 40, 60):
            f[f"f{k}"] = c.shift(-k) / c - 1 - cost
        f["dvol"] = (c * df["Volume"]).rolling(20).mean()
        rows.append(f.iloc[200:])  # 200 日暖身
    A = pd.concat(rows)
    A.index.name = "date"
    A = A[A["dvol"] > 0]
    for k in (5, 10, 20, 40, 60):
        A[f"x{k}"] = A[f"f{k}"] - A.groupby(["date", "mk"])[f"f{k}"].transform("mean")
    return A


def entries(A, mask):
    m = mask.fillna(False).astype(bool)
    prev = m.groupby(A["sym"]).shift(1, fill_value=False)
    return m & ~prev


def cluster_t(x, freq):
    if len(x) < 10:
        return np.nan
    g = x.groupby(x.index.to_period(freq)).mean()
    if len(g) < 5 or g.std() == 0:
        return np.nan
    return g.mean() / (g.std(ddof=1) / np.sqrt(len(g)))


def row(A, sel, period, k, label):
    d = A[sel & (A.index >= period[0]) & (A.index <= period[1])]
    f, x = d[f"f{k}"].dropna(), d[f"x{k}"].dropna()
    if len(f) == 0:
        return [label, 0, "", "", "", ""]
    t = cluster_t(x, "W" if k <= 10 else "M")
    return [label, len(f), f"{f.mean() * 100:+.2f}%", f"{(f > 0).mean() * 100:.0f}%", f"{x.mean() * 100:+.2f}%",
            f"{t:+.1f}" if t == t else "—"]


def table(title, A, cases, k, groups=(("US", None), ("TW", None))):
    say(f"\n### {title}(持有 {k} 個交易日)\n")
    say("| 條件 | 市場 | 期間 | 次數 | 平均報酬 | 勝率 | 超額(減同日同市場平均) | t |")
    say("|---|---|---|---:|---:|---:|---:|---:|")
    for label, sel in cases.items():
        for g, _ in groups:
            gm = (A["mk"] == g) if g in ("US", "TW") else A["watch"]
            for pname, per in (("訓練", TRAIN), ("測試", TEST)):
                r = row(A, sel & gm, per, k, label)
                say(f"| {label} | {g if g != 'W' else '觀察清單'} | {pname} | {r[1]} | {r[2]} | {r[3]} | {r[4]} | {r[5]} |")


# ---------------------------------------------------------------- 出場規則
def simulate_exits(A, sel, rule, max_days=20, seed=0, limit=40000):
    """依出場規則模擬每筆交易。rule: fixed / ma20 / target。回傳 DataFrame(date, mk, ret, days)。"""
    d = A[sel]
    if len(d) > limit:
        d = d.sample(limit, random_state=seed)
    out = []
    for sym, g in d.groupby("sym"):
        s = A[A["sym"] == sym]
        c = s["c"].values
        sma = s["sma20"].values
        pos = s.index.get_indexer(g.index)
        cost = COST[mkt(sym)]
        for p, dt in zip(pos, g.index):
            if p < 0 or p + 1 >= len(c):
                continue
            entry, ret, held = c[p], None, 0
            for j in range(1, max_days + 1):
                if p + j >= len(c):
                    break
                r = c[p + j] / entry - 1
                held = j
                if rule == "ma20" and (c[p + j] >= sma[p + j] or r <= -0.08):
                    ret = r
                    break
                if rule == "target" and (r >= 0.08 or r <= -0.08):
                    ret = r
                    break
            if ret is None:
                if p + max_days >= len(c):
                    continue
                ret = c[p + max_days] / entry - 1
                held = max_days
            out.append((dt, mkt(sym), ret - cost, held))
    return pd.DataFrame(out, columns=["date", "mk", "ret", "days"]).set_index("date")


def exit_table(A, sel, label):
    say(f"\n### 出場規則比較:{label}\n")
    say("| 出場規則 | 市場 | 期間 | 次數 | 平均報酬 | 勝率 | 平均持有天數 | 每持有日報酬 | 隨機進場同規則每日報酬 |")
    say("|---|---|---|---:|---:|---:|---:|---:|---:|")
    base_sel = A["f20"].notna()
    for rule, name in (("fixed", "固定 20 天"), ("ma20", "站回 20 日線或 -8% 停損(最多 20 天)"),
                       ("target", "+8% 停利 / -8% 停損(最多 20 天)")):
        for per_name, per in (("訓練", TRAIN), ("測試", TEST)):
            pm = (A.index >= per[0]) & (A.index <= per[1])
            tr = simulate_exits(A, entries(A, sel) & pm, rule)
            bs = simulate_exits(A, base_sel & pm, rule, limit=15000)
            for g in ("US", "TW"):
                t, b = tr[tr["mk"] == g], bs[bs["mk"] == g]
                if not len(t):
                    continue
                say(f"| {name} | {g} | {per_name} | {len(t)} | {t['ret'].mean() * 100:+.2f}% | "
                    f"{(t['ret'] > 0).mean() * 100:.0f}% | {t['days'].mean():.1f} | "
                    f"{t['ret'].mean() / t['days'].mean() * 100:+.3f}% | "
                    f"{b['ret'].mean() / b['days'].mean() * 100:+.3f}% |")


# ---------------------------------------------------------------- 財報
def earnings_events(A, earn):
    """事件日 e = 公布日當天或之後的第一個交易日;進場 = e+1 收盤(一定在消息公開之後)。"""
    ev = []
    by = {k: g for k, g in A.groupby("sym")}
    for sym, d in earn.items():
        s = by.get(sym)
        if s is None or s.empty:
            continue
        days = s.index
        tz = "America/New_York" if mkt(sym) == "US" else "Asia/Taipei"
        for ts, r in d.iterrows():
            t = ts.tz_convert(tz) if ts.tzinfo else ts
            e = days.searchsorted(pd.Timestamp(t.date()))
            if e < 1 or e + 1 >= len(days):
                continue
            entry = days[e + 1]
            react = s["c"].iloc[e + 1] / s["c"].iloc[e - 1] - 1 - (s["ic"].iloc[e + 1] / s["ic"].iloc[e - 1] - 1)
            ev.append((entry, sym, float(r["Surprise(%)"]), react))
    E = pd.DataFrame(ev, columns=["date", "sym", "surprise", "react"]).drop_duplicates(["date", "sym"])
    return E


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    import yaml
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    watch = set(cfg["watchlist"]["us"]) | set(cfg["watchlist"]["tw"])
    prices = pd.read_pickle(CACHE / "prices.pkl")
    A = build(prices, watch)
    nus, ntw = A[A.mk == "US"].sym.nunique(), A[A.mk == "TW"].sym.nunique()
    say(f"# 研究原始結果\n\n股票池:美股 {nus} 檔、台股 {ntw} 檔;訓練期 {TRAIN[0]:%Y-%m}~{TRAIN[1]:%Y-%m},"
        f"測試期 {TEST[0]:%Y-%m}~最新。費用:美股來回 0.1%、台股 0.5%。")
    base = A["f5"].notna()
    only = set(sys.argv[1:]) or {"dip", "pead", "exit"}

    s0 = A["n"] >= 2
    gate = A["exc"] <= -0.02
    reg = A["regime"]
    cases = {
        "任意一天(基準)": base,
        "S0 符合≥2條": entries(A, s0),
        "S1 ≥2條+比大盤多跌2%(目前)": entries(A, s0 & gate),
        "S1+大盤多頭(指數>200日線)": entries(A, s0 & gate & reg),
        "S1+大盤空頭(指數<200日線)": entries(A, s0 & gate & ~reg),
        "S1+個股站上200日線": entries(A, s0 & gate & A["up200"]),
    }
    if "dip" in only:
        for k in (5, 20):
            table("H1/H2 逢低條件與大盤狀態", A, cases, k)
        say("\n觀察清單 34 檔:")
        table("觀察清單", A, {k: v for k, v in cases.items()}, 20, groups=(("W", None),))

    earn_path = CACHE / "earnings.pkl"
    if "pead" in only and earn_path.exists():
        earn = pd.read_pickle(earn_path)
        E = earnings_events(A, earn)
        say(f"\n財報事件 {len(E)} 筆({E.sym.nunique()} 檔)。")
        key = pd.MultiIndex.from_arrays([A.index, A["sym"]])
        def ev_mask(cond):
            sel = E[cond]
            return pd.Series(key.isin(pd.MultiIndex.from_arrays([sel["date"], sel["sym"]])), index=A.index)
        pead = {
            "P0 所有財報後": ev_mask(E["surprise"].notna()),
            "P1 EPS 驚喜≥+5%": ev_mask(E["surprise"] >= 5),
            "P2 驚喜≥+5% 且公布後漲贏大盤": ev_mask((E["surprise"] >= 5) & (E["react"] > 0)),
            "P3 驚喜≥+10% 且漲贏大盤 3%": ev_mask((E["surprise"] >= 10) & (E["react"] > 0.03)),
            "P4 驚喜≤-5%(對照組)": ev_mask(E["surprise"] <= -5),
            "P5 驚喜≤-5% 且公布後跌輸大盤": ev_mask((E["surprise"] <= -5) & (E["react"] < 0)),
        }
        for k in (20, 60):
            table("H3 財報後漂移", A, pead, k)
        # H6:逢低 + 最近一次財報是正驚喜(基本面沒壞的下跌)
        last = E.sort_values("date").copy()
        A2 = A.reset_index()
        A2 = pd.merge_asof(A2.sort_values("date"), last[["date", "sym", "surprise"]].sort_values("date"),
                           on="date", by="sym", direction="backward", tolerance=pd.Timedelta(days=100))
        A2 = A2.sort_values(["sym", "date"]).set_index("date")
        A2 = A2.loc[:, ~A2.columns.duplicated()]
        pos = pd.Series(A2["surprise"].values > 0, index=A2.index)
        A_ = A2.drop(columns=["surprise"])
        s0b = A_["n"] >= 2
        gb = A_["exc"] <= -0.02
        table("H6 逢低+最近財報正驚喜", A_, {
            "S1 目前": entries(A_, s0b & gb),
            "S1+最近財報正驚喜": entries(A_, s0b & gb & pos),
            "S1+最近財報負驚喜": entries(A_, s0b & gb & ~pos & A2["surprise"].notna().values),
        }, 20)
    else:
        say("\n(還沒有 earnings.pkl,略過財報研究)")

    if "exit" in only:
        exit_table(A, s0 & gate, "S1 目前條件")
        exit_table(A, s0 & gate & A["up200"], "S1+個股站上200日線")
    name = "RESULTS_raw.md" if only == {"dip", "pead", "exit"} else f"RESULTS_raw_{'_'.join(sorted(only))}.md"
    (ROOT / "research" / name).write_text("\n".join(OUT), encoding="utf-8")


if __name__ == "__main__":
    main()
