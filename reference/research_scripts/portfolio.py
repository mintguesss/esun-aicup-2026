"""帳戶層級回測:照「實際下單方式」模擬整個帳戶,看年化報酬、最大回檔,跟直接買大盤比。

下單方式(對應交易計畫會給你的指令):
  台股:訊號當天 14:00~14:30「盤後定價交易」買進 = 當天收盤價;出場日同樣用盤後定價賣出。
  美股:訊號出現後,隔天開盤市價買進(台灣晚上下單);出場日用「收盤市價單(MOC)」賣出。
資金:最多同時持有 N 檔,每檔投入「前一天帳戶淨值 / N」;同一天新進場最多 K 檔(依優先順序)。
成本:台股手續費 0.1425%×0.6 折(買賣各一次)+ 證交稅 0.3%;美股來回 0.1%。現金不計利息。
用法: python -m research.portfolio      結果寫到 research/RESULTS_portfolio.md
"""
import sys

import numpy as np
import pandas as pd

from . import adaptive as AD
from . import features as F
from . import momentum as MO
from . import study as S

FEE = {"TW": (0.001425 * 0.6, 0.001425 * 0.6 + 0.003), "US": (0.0005, 0.0005)}   # (買, 賣)
BENCH = {"US": "SPY", "TW": "0050.TW"}
PERIODS = {"訓練 2016/10~2021": S.TRAIN, "測試 2022~2026/10": S.TEST, "全期": (S.TRAIN[0], S.TEST[1])}


def matrices(prices, mk):
    syms = [s for s in prices if s not in S.SKIP and S.mkt(s) == mk]
    cal = prices[BENCH[mk]].index
    C = pd.DataFrame({s: prices[s]["Close"] for s in syms}).reindex(cal)
    O = pd.DataFrame({s: prices[s]["Open"] for s in syms}).reindex(cal)
    return C, O, cal


def simulate(mk, sigs, C, O, cal, hold=60, n_max=10, k_day=3, stop=None, trail_ma=None, start=None, end=None,
             hold_by_kind=None, stop_kinds=None):
    """sigs: DataFrame(date, sym, prio, kind)。回傳 (每日淨值 Series, 交易明細 DataFrame)。"""
    buy_fee, sell_fee = FEE[mk]
    ma = C.rolling(trail_ma).mean() if trail_ma else None
    by_day = {d: g.sort_values("prio", ascending=False) for d, g in sigs.groupby("date")}
    cal = cal[(cal >= (start or cal[0])) & (cal <= (end or cal[-1]))]
    pos_idx = {d: i for i, d in enumerate(C.index)}
    cash, pos, pending, trades, eq = 1.0, {}, [], [], []
    last_px = C.ffill()
    for d in cal:
        i = pos_idx[d]
        nav_prev = cash + sum(p["sh"] * last_px.at[C.index[i - 1], s] for s, p in pos.items()) if i else cash
        # 美股:昨天的訊號今天開盤買
        for s, kind in pending:
            if s in pos or len(pos) >= n_max:
                continue
            px = O.at[d, s]
            if not px > 0:
                continue
            amt = min(nav_prev / n_max, cash)
            if amt <= 0:
                continue
            sh = amt * (1 - buy_fee) / px
            cash -= amt
            pos[s] = {"sh": sh, "entry": px, "d0": d, "i0": i, "kind": kind}
        pending = []
        # 收盤:先出場(到期 / 停損 / 跌破均線),再進場
        for s in list(pos):
            p, c = pos[s], C.at[d, s]
            if not c > 0:
                continue
            held = i - p["i0"]
            why = None
            if held >= (hold_by_kind or {}).get(p["kind"], hold):
                why = "到期"
            elif stop is not None and (stop_kinds is None or p["kind"] in stop_kinds) and c <= p["entry"] * (1 + stop):
                why = "停損"
            elif trail_ma and p["kind"] == "breakout" and held >= 5 and c < ma.at[d, s]:
                why = "跌破均線"
            if why:
                cash += p["sh"] * c * (1 - sell_fee)
                trades.append({"sym": s, "kind": p["kind"], "d0": p["d0"], "d1": d, "days": held,
                               "ret": c * (1 - sell_fee) / (p["entry"] / (1 - buy_fee)) - 1, "why": why})
                del pos[s]
        todays = by_day.get(d)
        if todays is not None:
            picks = [r for r in todays.itertuples() if r.sym not in pos][:k_day]
            if mk == "US":
                pending = [(r.sym, r.kind) for r in picks]
            else:
                for r in picks:
                    if len(pos) >= n_max:
                        break
                    px = C.at[d, r.sym]
                    if not px > 0:
                        continue
                    amt = min(nav_prev / n_max, cash)
                    if amt <= 0:
                        break
                    cash -= amt
                    pos[r.sym] = {"sh": amt * (1 - buy_fee) / px, "entry": px, "d0": d, "i0": i, "kind": r.kind}
        eq.append(cash + sum(p["sh"] * last_px.at[d, s] for s, p in pos.items()))
    return pd.Series(eq, index=cal), pd.DataFrame(trades)


def metrics(eq, trades, exposure=None):
    if len(eq) < 50:
        return {}
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    r = eq.pct_change().dropna()
    dd = (eq / eq.cummax() - 1).min()
    m = {"年化": (eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1, "最大回檔": dd,
         "夏普": r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else np.nan}
    if trades is not None and len(trades):
        t = trades[(trades.d1 >= eq.index[0]) & (trades.d1 <= eq.index[-1])]
        m.update({"每年筆數": len(t) / yrs, "勝率": (t.ret > 0).mean(), "平均每筆": t.ret.mean()})
    return m


def fmt(m):
    if not m:
        return "—"
    s = f"{m['年化'] * 100:+.1f}% / {m['最大回檔'] * 100:.0f}% / {m['夏普']:.2f}"
    if "勝率" in m:
        s += f" / {m['每年筆數']:.0f} 筆 / {m['勝率'] * 100:.0f}% / {m['平均每筆'] * 100:+.1f}%"
    return s


def signals(prices, earn):
    E = F.build(prices, earn)
    E = E.reset_index()
    E["score"] = AD.score(E, AD.FIXED)
    dip = E[["date", "sym", "mk"]].assign(prio=E["score"] * 10 - E["exc"], kind="dip", score=E["score"])
    A = MO.build(prices, earn)
    e = MO.entries(A, A["hi252"] & (A["vr"] >= 1.5))
    B = A[e].reset_index()
    brk = B[["date", "sym", "mk"]].assign(prio=40 + B["vr"], kind="breakout", score=4)
    return dip, brk


def random_sigs(C, like, seed):
    """對照組:同一個股票池、每天的訊號數和真實訊號一樣多,但股票隨機挑。"""
    rng = np.random.default_rng(seed)
    per_day = like.groupby("date").size()
    rows = []
    for d, n in per_day.items():
        if d not in C.index:
            continue
        avail = C.columns[C.loc[d].notna().values]
        if len(avail):
            for s in rng.choice(avail, size=min(n, len(avail)), replace=False):
                rows.append((d, s, rng.random(), "dip"))
    return pd.DataFrame(rows, columns=["date", "sym", "prio", "kind"])


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    prices = pd.read_pickle(S.CACHE / "prices.pkl")
    dip, brk = signals(prices, pd.read_pickle(S.CACHE / "earnings.pkl"))
    if "--control" in sys.argv:
        return control(prices, dip, brk)
    out = ["# 帳戶層級回測(照實際下單方式、最多 10 檔、每天最多進 3 檔)", "",
           "格式:年化 / 最大回檔 / 夏普 / 每年筆數 / 勝率 / 平均每筆(已扣手續費與稅)。", ""]
    variants = {
        "逢低 全部,持有 20 天": (lambda d, b: d, dict(hold=20)),
        "逢低 全部,持有 60 天": (lambda d, b: d, dict(hold=60)),
        "逢低 全部,60 天 + 停損 -15%": (lambda d, b: d, dict(hold=60, stop=-0.15)),
        "逢低 只做 A(3~4 項),60 天": (lambda d, b: d[d.score >= 3], dict(hold=60)),
        "強勢突破,持有 60 天": (lambda d, b: b, dict(hold=60)),
        "強勢突破,跌破 20 日線出場(最多 120 天)": (lambda d, b: b, dict(hold=120, trail_ma=20)),
        "強勢突破,跌破 50 日線出場(最多 250 天)": (lambda d, b: b, dict(hold=250, trail_ma=50)),
        "逢低 A + 強勢突破,60 天": (lambda d, b: pd.concat([d[d.score >= 3], b]), dict(hold=60)),
        "逢低 A + 突破(跌破 20 日線出場)": (lambda d, b: pd.concat([d[d.score >= 3], b]), dict(hold=120, trail_ma=20)),
    }
    results = {}
    for mk in ("TW", "US"):
        C, O, cal = matrices(prices, mk)
        out += [f"## {'台股' if mk == 'TW' else '美股'}", "",
                "| 策略 | " + " | ".join(PERIODS) + " |", "|---|" + "---|" * len(PERIODS)]
        bench = prices[BENCH[mk]]["Close"]
        row = []
        for pn, (a, b) in PERIODS.items():
            bq = bench[(bench.index >= a) & (bench.index <= b)]
            row.append(fmt(metrics(bq / bq.iloc[0], None)))
        out.append(f"| 直接買 {BENCH[mk]} 放著 | " + " | ".join(row) + " |")
        for name, (pick, kw) in variants.items():
            sg = pick(dip[dip.mk == mk], brk[brk.mk == mk])
            row = []
            for pn, (a, b) in PERIODS.items():
                eq, tr = simulate(mk, sg, C, O, cal, start=a, end=b, **kw)
                row.append(fmt(metrics(eq, tr)))
                results[(mk, name, pn)] = (eq, tr)
            out.append(f"| {name} | " + " | ".join(row) + " |")
            print(mk, name, row[-1], flush=True)
        out.append("")
    (S.ROOT / "research" / "RESULTS_portfolio.md").write_text("\n".join(out), encoding="utf-8")
    pd.to_pickle({k: v for k, v in results.items() if k[2] == "全期"}, S.CACHE / "portfolio_runs.pkl")
    print("\n".join(out))


def control(prices, dip, brk):
    """隨機進場對照組(3 個亂數種子平均),跟主要策略並排。"""
    out = ["# 對照組:同股票池、同訊號數量、同資金規則,但隨機挑股票", "",
           "格式同 RESULTS_portfolio.md。策略要明顯贏過「隨機進場」才代表訊號本身有用。", ""]
    for mk in ("TW", "US"):
        C, O, cal = matrices(prices, mk)
        out += [f"## {'台股' if mk == 'TW' else '美股'}", "", "| 策略 | " + " | ".join(PERIODS) + " |",
                "|---|" + "---|" * len(PERIODS)]
        cases = [("逢低 全部,60 天", dip[dip.mk == mk], dict(hold=60)),
                 ("逢低 全部,60 天 + 停損 -15%", dip[dip.mk == mk], dict(hold=60, stop=-0.15)),
                 ("強勢突破,跌破 20 日線出場", brk[brk.mk == mk], dict(hold=120, trail_ma=20))]
        for name, sg, kw in cases:
            for label, sigs_list in ((name, [sg]), (f"  └ 隨機進場(訊號數同上,同出場規則)",
                                                    [random_sigs(C, sg, k) for k in range(3)])):
                row = []
                for pn, (a, b) in PERIODS.items():
                    ms = [metrics(*simulate(mk, x, C, O, cal, start=a, end=b,
                                            **{**kw, "trail_ma": None} if "隨機" in label and kw.get("trail_ma") else kw))
                          for x in sigs_list]
                    m = {k: float(np.nanmean([x[k] for x in ms if k in x])) for k in ms[0]}
                    row.append(fmt(m))
                out.append(f"| {label} | " + " | ".join(row) + " |")
                print(mk, label, row[-1], flush=True)
        out.append("")
    (S.ROOT / "research" / "RESULTS_portfolio_control.md").write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
