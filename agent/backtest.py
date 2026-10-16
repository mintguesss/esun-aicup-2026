"""帳戶層級回測:照比賽方式模擬 10 億本金的整個帳戶。

  - 訊號日 d 收盤後算目標權重 → 隔天(d+1)成交。照比賽規則:股數用 d 的收盤價算、成交價是 d+1 的當日均價
    (用 (開+高+低+收)/4 近似);現金變負數的那天交易作廢並記違規。--exec open / close 是舊的簡化做法。
  - 每 5 個交易日完整調整一次;其他日子只處理停損與規則超標。
  - 每次調整換手率上限 20%(第一天從全現金建倉不受限);權重差 < 0.5% 不動,省成本。
  - 成本:買 0.1425%、賣 0.1425% + 證交稅 0.3%(比賽實際費率待確認)。
  - 每天收盤用規則檢查器檢查實際持股,統計會違規的天數。

  注意:股票池是「現在」的市值前 150 大,回頭測會高估(存活者偏差),
  所以重點是和同一個股票池的基準比(150 檔市值加權、0050),不是看絕對報酬。

用法:
  python -m agent.backtest                 主要版本 + 對照組,結果寫到 docs/BACKTEST.md
  python -m agent.backtest --exec close    成交價改用收盤價
"""
import sys

import numpy as np
import pandas as pd

from . import prices as P
from . import rules
from . import strategy as S
from . import universe
from .paths import ROOT
from .rules import CASH

FEE_BUY, FEE_SELL = 0.001425, 0.001425 + 0.003
TRAIN_END = pd.Timestamp("2021-12-31")
WINDOW = 23                       # 初賽約 23~24 個交易日


def run(F, p=S.DEFAULT, start=None, end=None, exec_px="vwap", every=5, turnover_cap=0.20, band=0.005,
        nav0=1e9, lim=rules.LIMITS):
    C = F.C
    # open / close:用成交價本身算股數(舊做法);vwap:照比賽規則,用前一天收盤價算股數、當天均價成交,
    # 現金變負數的那天交易作廢並記違規
    Px = {"open": F.O, "close": C, "vwap": F.vwap}[exec_px]
    real = exec_px == "vwap"
    voided = []
    cal = C.index[(C.index >= (start or C.index[0])) & (C.index <= (end or C.index[-1]))]
    uni = set(C.columns)
    lastC = C.ffill()
    cash, sh, state = nav0, {}, {"sat": {}}
    gap = lim.single_max - p.single_cap                       # 目標權重離上限的緩衝
    trim = {False: p.trim_at, True: lim.tsmc_max - (lim.single_max - p.trim_at)}   # 換手率上限不擋這些減碼
    pending, first = None, True            # pending = (目標權重, 必須完整執行的股票)
    retry = None                           # 昨天沒成交(停牌)的單,今天再試
    navs, viol, aslog, turn = [], [], [], []
    for k, d in enumerate(cal):
        # ---- 開盤(或收盤)成交昨天決定的單
        if pending is not None:
            tgt, forced = pending
            rulefix = bool(forced)          # 停損/規則修正的單:不受換手率上限限制
            px = Px.loc[d]
            refp = lastC.iloc[C.index.get_loc(d) - 1] if real else px        # 算股數用的價格
            snap = (cash, dict(sh))
            mark = {s: (refp[s] if refp[s] > 0 else lastC.at[d, s]) for s in set(sh) | set(tgt) if s != CASH}
            nav = cash + sum(n * mark[s] for s, n in sh.items())
            cur = {s: sh.get(s, 0) * mark[s] / nav for s in mark}
            dw = {s: tgt.get(s, 0) - cur.get(s, 0) for s in mark}
            dw = {s: x for s, x in dw.items()
                  if rulefix or abs(x) >= band or tgt.get(s, 0) == 0 or cur.get(s, 0) == 0}
            to = sum(abs(x) for x in dw.values()) / 2
            if not first and not rulefix and to > turnover_cap:
                # 換手率超過上限時只縮小「續抱股票的加減碼」;整筆出場、新進場一定完整執行,
                # 否則會出現賣一半、買一半的股票同時存在,持股檔數超過 30
                # 快碰到單檔上限的減碼也一定完整執行
                near = {s for s in dw if dw[s] < 0 and cur.get(s, 0) > trim[s == rules.TSMC]}
                whole = {s for s in dw if s in forced or s in near or tgt.get(s, 0) == 0 or cur.get(s, 0) == 0}
                part = sum(abs(x) for s, x in dw.items() if s not in whole) / 2
                f = max(0.0, turnover_cap - (to - part)) / part if part > 0 else 1.0
                # 只縮買單:縮賣單會讓「為了湊錢的減碼」變少,買的比賣的多,現金變負
                dw = {s: (x if s in whole or x < 0 else x * min(1.0, f)) for s, x in dw.items()}
            # 先賣;買單依可用現金等比例縮小(不會有哪一檔因為現金被前面吃光而只買到一點點)
            unfilled = {s for s in dw if not px[s] > 0}                  # 停牌/沒開盤價:隔天重試
            for s, x in dw.items():
                if x < 0 and s not in unfilled:
                    n = sh.get(s, 0) if tgt.get(s, 0) <= 0 else min(sh.get(s, 0), -x * nav / mark[s])
                    sh[s] = sh.get(s, 0) - n
                    cash += n * px[s] * (1 - FEE_SELL)
                    if sh[s] * px[s] < 1:                                # 清倉(避免浮點誤差留下 0.0000001 股)
                        del sh[s]
            buys = {s: x * nav for s, x in dw.items() if x > 0 and s not in unfilled}
            # 用參考價估算:買單縮到「估算後現金 ≥ 下限」(下單前就知道的資訊,比賽時 Agent 也這樣算)
            floor = (max(p.cash_min, p.cash_min_first) if first else p.cash_min) * nav if real else 0.0
            scale = min(1.0, max(0.0, cash - floor) / (1 + FEE_BUY) / sum(buys.values())) if buys else 1.0
            for s, amt in buys.items():
                n = amt * scale / mark[s]                                   # 股數依參考價決定
                sh[s] = sh.get(s, 0) + n
                cash -= n * px[s] * (1 + FEE_BUY)                           # 付的是實際成交價
                if s in state["sat"] and state["sat"][s]["day"] >= C.index.get_loc(d) - 1:
                    state["sat"][s]["entry"] = float(px[s])                # 進場價改成實際成交價
            # 安全網:現金超過 21%(換手率上限、停牌等原因沒買足)就把多的錢按比例買回現有持股
            nav = cash + sum(n * mark[s] for s, n in sh.items())
            extra = cash - (lim.cash_max - 0.04) * nav
            if extra > 0:
                room = {s: (lim.tsmc_max - gap if s == rules.TSMC else p.single_cap) * nav - n * mark[s]
                        for s, n in sh.items() if px[s] > 0}
                room = {s: r for s, r in room.items() if r > 0}
                tot = sum(room.values())
                for s, r in room.items():
                    amt = extra * r / tot if tot > extra else r
                    n = amt / (1 + FEE_BUY) / mark[s]
                    sh[s] += n
                    cash -= n * px[s] * (1 + FEE_BUY)
            if real and cash < 0:                                           # 現金變負:當天交易作廢、記違規
                cash, sh = snap[0], snap[1]
                voided.append(d)
            turn.append((d, to))
            retry = (tgt, forced & unfilled) if unfilled else None
            pending, first = None, False
        # ---- 收盤:記錄淨值、檢查規則
        c = lastC.loc[d]
        val = {s: n * c[s] for s, n in sh.items()}
        nav = cash + sum(val.values())
        navs.append(nav)
        w = {s: v / nav for s, v in val.items()}
        w[CASH] = cash / nav
        bench = S.bench_weights(F, d)
        errs = rules.check(w, uni, bench, lim) if sh else []
        viol.append(len(errs) > 0 or (bool(voided) and voided[-1] == d))
        aslog.append(rules.active_share(w, bench) if sh else np.nan)
        # ---- 決定明天的單
        if k == len(cal) - 1:
            break
        tgt, forced, state, _ = S.decide(F, d, state, w, p, rebalance=first or k % every == 0, lim=lim)
        if tgt is not None:
            pending = (tgt, forced)
        if pending is None and retry is not None:
            pending = retry
        retry = None
    nav = pd.Series(navs, index=cal[:len(navs)])
    return {"nav": nav, "viol": pd.Series(viol, index=nav.index), "as": pd.Series(aslog, index=nav.index),
            "turnover": pd.Series(dict(turn)), "voided": voided}


def bench_nav(F, prices, start, end):
    cal = F.C.index[(F.C.index >= start) & (F.C.index <= end)]
    r = F.C.pct_change(fill_method=None)
    w = F.cap.shift(1)
    cw = (r * w).sum(axis=1) / w.where(r.notna()).sum(axis=1)
    out = {"150 檔市值加權": (1 + cw.loc[cal].fillna(0)).cumprod()}
    e = prices["0050.TW"]["Close"].reindex(F.C.index).ffill().loc[cal]
    out["0050"] = e / e.iloc[0]
    for k in out:
        out[k] = out[k] / out[k].iloc[0]
    return out


def stats(nav):
    r = nav.pct_change().dropna()
    yrs = (nav.index[-1] - nav.index[0]).days / 365.25
    return {"年化": (nav.iloc[-1] / nav.iloc[0]) ** (1 / yrs) - 1, "最大回檔": (nav / nav.cummax() - 1).min(),
            "夏普": r.mean() / r.std() * np.sqrt(252), "波動": r.std() * np.sqrt(252)}


def windows(nav, n=WINDOW):
    """每個交易日起算、持有 n 天的報酬與期間最大回檔。"""
    v = nav.values
    ret = pd.Series(v[n:] / v[:-n] - 1, index=nav.index[:-n])
    mdd = pd.Series([(v[i:i + n + 1] / np.maximum.accumulate(v[i:i + n + 1]) - 1).min()
                     for i in range(len(v) - n)], index=nav.index[:-n])
    return ret, mdd


def fmt_stats(s):
    return f"{s['年化'] * 100:+.1f}% / {s['最大回檔'] * 100:.0f}% / {s['夏普']:.2f}"


VARIANTS = {
    "A 只有核心(台積電 22% + 市值前 12 大 73%)": dict(satellite=False, core_w=0.73),
    "B 核心 + 動能衛星(不看環境)": dict(regime=False),
    "C 核心 + 動能衛星 + 修正期降衛星(預設)": dict(),
    "D = C + 修正期 5 個逢低名額": dict(dip_slots=5),
    "E = C,衛星跌破 20 日線出場": dict(trail_ma=20),
    "F = C,衛星 15 檔": dict(n_sat=15),
}


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    exec_px = sys.argv[sys.argv.index("--exec") + 1] if "--exec" in sys.argv else "vwap"
    prices = P.load()
    uni = universe.load()
    Fs = {}
    start = prices["0050.TW"].index[260]          # 留一年算 52 週高點
    end = prices["0050.TW"].index[-1]
    periods = {"訓練 ~2021": (start, TRAIN_END), "測試 2022~": (TRAIN_END + pd.Timedelta(days=1), end),
               "全期": (start, end)}
    out = [f"# 回測結果(成交價:隔天{ {'open': '開盤', 'close': '收盤', 'vwap': '當日均價'}[exec_px] };{start.date()} ~ {end.date()})", "",
           "股票池 = 官方 150 檔(2026-07-31 市值;回頭測有存活者偏差,絕對報酬偏高;重點看和基準的差距)。",
           "格式:年化 / 最大回檔 / 夏普。違規天數 = 收盤時實際持股不符規則的交易日比例。", "",
           "## 整段期間", "",
           "| 版本 | " + " | ".join(periods) + " | 平均 Active Share | 違規天數 | 平均每次換手 |",
           "|---|" + "---|" * (len(periods) + 3)]
    full = {}
    B = bench_nav(Fs.setdefault(50, S.build(prices, uni, 50)), prices, start, end)
    for name, nav in B.items():
        row = [fmt_stats(stats(nav[(nav.index >= a) & (nav.index <= b)])) for a, b in periods.values()]
        out.append(f"| 基準:{name} | " + " | ".join(row) + " | — | — | — |")
        full[name] = nav
    for name, kw in VARIANTS.items():
        p = S.DEFAULT.but(**kw)
        F = Fs.setdefault(p.trail_ma, S.build(prices, uni, p.trail_ma))
        res = run(F, p, start, end, exec_px=exec_px)
        nav = res["nav"]
        row = [fmt_stats(stats(nav[(nav.index >= a) & (nav.index <= b)])) for a, b in periods.values()]
        out.append(f"| {name} | " + " | ".join(row) +
                   f" | {res['as'].mean():.0%} | {res['viol'].mean():.1%} | {res['turnover'].iloc[1:].mean():.1%} |")
        full[name] = nav
        print(name, row[-1], flush=True)
    # ---- 一個月(23 個交易日)視窗
    out += ["", f"## 任意 {WINDOW} 個交易日(≈ 初賽長度)的表現", "",
            "每個交易日都當成一次「比賽開始」,看接下來 23 天。贏 0050 = 報酬比 0050 高的比例。", "",
            "| 版本 | 期間 | 平均報酬 | 贏 0050 | 贏 150 檔 | 平均超額(vs 0050) | 超額 5% / 95% 分位 | 期間最大回檔 中位 / 最差 |",
            "|---|---|---:|---:|---:|---:|---:|---:|"]
    wb = {k: windows(full[k]) for k in ("0050", "150 檔市值加權")}
    for name, nav in full.items():
        if name in wb and name != "0050":
            pass
        r, mdd = windows(nav)
        for pn, (a, b) in periods.items():
            m = (r.index >= a) & (r.index <= b)
            x = r[m] - wb["0050"][0].reindex(r.index)[m]
            y = r[m] - wb["150 檔市值加權"][0].reindex(r.index)[m]
            out.append(f"| {name} | {pn} | {r[m].mean():+.2%} | {(x > 0).mean():.0%} | {(y > 0).mean():.0%} | "
                       f"{x.mean():+.2%} | {x.quantile(.05):+.1%} / {x.quantile(.95):+.1%} | "
                       f"{mdd[m].median():.1%} / {mdd[m].min():.1%} |")
    # ---- 每年和初賽同一段期間(10/26 ~ 11/27)
    out += ["", "## 歷年 10/26~11/27(和初賽同期)報酬", "",
            "| 年 | " + " | ".join(full) + " |", "|---|" + "---|" * len(full)]
    for y in range(start.year, end.year + 1):
        a, b = pd.Timestamp(f"{y}-10-26"), pd.Timestamp(f"{y}-11-27")
        cells = []
        for nav in full.values():
            s = nav[(nav.index >= a - pd.Timedelta(days=5)) & (nav.index <= b)]
            s0 = s[s.index < a]
            cells.append(f"{s.iloc[-1] / s0.iloc[-1] - 1:+.1%}" if len(s0) and s.index[-1] >= b - pd.Timedelta(days=4)
                         else "—")
        out.append(f"| {y} | " + " | ".join(cells) + " |")
    path = ROOT / "docs" / ("BACKTEST.md" if exec_px == "vwap" else f"BACKTEST_{exec_px}.md")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    pd.to_pickle(full, ROOT / "cache" / f"backtest_{exec_px}.pkl")
    print("\n".join(out))


if __name__ == "__main__":
    main()
