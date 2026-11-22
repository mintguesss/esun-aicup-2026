"""核心 + 衛星配置。回測與每天實際執行都呼叫同一個 target(),保證兩邊邏輯一致。

  核心:台積電固定權重 + 市值前 N 大(不含台積電)依市值比例,單檔有上限。
  衛星:動能分數(半年報酬、距 52 週高點)前段班,等權重;跌破 50 日線或從進場價跌 15% 出場。
  市場環境:0050 跌破 200 日線或距 60 日高點跌超過 10% = 修正期 → 衛星縮小、現金拉高,
           (選用)部分衛星名額改用「逢低」訊號(研究中修正期逢低較好)。

所有特徵都只用「當天收盤以前」的資料,交易在隔天執行(見 backtest.py)。
"""
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .lib.indicators import rsi
from . import rules
from .rules import CASH, TSMC


@dataclass(frozen=True)
class Params:
    tsmc_w: float = 0.22          # 台積電目標權重(規則上限 25%,留空間給價格波動)
    n_core: int = 12              # 核心:台積電以外的市值前 N 大
    core_w: float = 0.40          # 核心(不含台積電)合計
    core_single_max: float = 0.08
    n_sat: int = 10               # 衛星檔數
    sat_w: float = 0.35           # 衛星合計(多頭)
    sat_keep_rank: int = 25       # 已持有的衛星排名掉出前 N 才換掉(減少換手)
    trail_ma: int = 50            # 衛星跌破 N 日線出場(0 = 不用)
    stop: float = -0.15           # 衛星從進場價跌 15% 出場
    regime: bool = True           # 是否依市場環境調整
    sat_w_bear: float = 0.23      # 修正期衛星合計(其餘轉現金)
    dip_slots: int = 0            # 修正期衛星裡改用逢低訊號的名額
    dip_hold: int = 60            # 逢低部位持有天數
    satellite: bool = True        # False = 只有核心(對照組)
    fill_w: float = 0.01          # 檔數不足 20 時,補進的市值大股每檔權重
    single_cap: float = 0.085     # 單檔目標權重上限(規則 10%,留空間給隔天漲停)
    trim_at: float = 0.09         # 單檔漲到這個比例,隔天開盤減碼回 single_cap
    exclude_ind: tuple = ()       # 不買的產業(證交所產業別,例如 "17" 金融保險)
    max_per_ind: int = 0          # 衛星同一產業最多幾檔(只限制新買進;0 = 不限。上櫃股沒有產業別,不受限)
    cash_min: float = 0.005       # 目標現金下限。比賽用前一天收盤價算股數、當天均價成交,買進當天上漲會多花錢,
                                  # 現金變負數 = 違規且當天交易作廢,所以要留緩衝
    cash_min_first: float = 0.07  # 第一天從全現金建倉(買進約 93%):當天整體上漲時要多付的錢較多,緩衝放大
    rebal_drop: float = 0.0       # 0050 單日跌超過這個幅度(例如 -0.02)就當天加做一次調整;0 = 不用
    panic: float = 0.0            # 0050 單日跌超過這個幅度 = 恐慌日:只有停損才賣(不因跌破均線/排名賣),
                                  # 空的名額優先補「今天跌得比大盤多、但動能仍在」的股票;0 = 不用
    drop_deploy: bool = False     # 修正期遇到 rebal_drop 的大跌日:把修正期留的現金投回衛星(大跌進場)
    score: str = "mix"            # 動能分數:mix = 半年報酬 + 距 52 週高點;ret = 只看半年報酬(偏向波動大的強勢股)

    def but(self, **kw):
        return replace(self, **kw)


STABLE = Params()                 # 穩健版:贏大盤一點,回檔小
# 比賽版:一萬多隊取前 6 名要的是右尾。不配核心、不買金融股,動能前 13 檔各約 7.2%,修正期降到 77%
# (docs/TOURNAMENT.md 的 H1 改成 13 檔;13~17 檔都比 11 檔好,見 docs/ROBUSTNESS.md)
AGGRESSIVE = Params(tsmc_w=0.0, n_core=0, core_w=0.0, n_sat=13, sat_w=0.935, sat_keep_rank=15,
                    regime=True, sat_w_bear=0.77, fill_w=0.003, exclude_ind=("17",),
                    score="r60+rev_accel")   # 10/17 策略搜尋:近 3 個月報酬 + 月營收年增加速(docs/STRATEGY_SEARCH.md)
DEFAULT = STABLE


@dataclass
class Features:
    C: pd.DataFrame               # 收盤(還原)
    O: pd.DataFrame               # 開盤
    vwap: pd.DataFrame            # 當日均價的近似值 (開+高+低+收)/4;比賽成交價是當日成交均價
    cap: pd.DataFrame             # 推估市值
    score: pd.DataFrame           # 動能分數(越高越強),不合格 = NaN
    score_ret: pd.DataFrame       # 只看半年報酬的版本
    ma: pd.DataFrame              # trail_ma 日線
    dip: pd.DataFrame             # 逢低訊號(bool)
    dip_prio: pd.DataFrame        # 逢低優先順序(跌越深越前面)
    correction: pd.Series         # 市場環境:True = 修正期
    mret: pd.Series               # 0050 單日報酬
    industry: dict
    names: dict = field(default_factory=dict)
    scores: dict = field(default_factory=dict)   # 其他選股分數(研究用,名稱 → 日期×股票,越高越好)


def build(prices, uni, trail_ma=50):
    """prices: {sym: OHLCV};uni: universe.load() 的 list。"""
    from .prices import calendar
    cal = calendar(prices)
    syms = [r["symbol"] for r in uni if r["symbol"] in prices]
    get = lambda k: pd.DataFrame({s: prices[s][k] for s in syms}).reindex(cal)
    C, O, H, V = get("Close"), get("Open"), get("High"), get("Volume")
    # Yahoo 偶爾整批缺某一天的 K 棒(例如 2025-08-01):沿用前一天收盤(最多 5 天),
    # 否則那天的動能分數全部是 NaN,衛星會被整批清掉
    gap = C.isna() & C.ffill(limit=5).notna()
    C, H = C.ffill(limit=5), H.ffill(limit=5)
    O = O.where(~gap, C)
    V = V.where(~gap, 0.0)
    # 推估歷史市值:現在市值 × 還原價變化(假設股數不變;有增資/減資的會有誤差)
    now_cap = pd.Series({r["symbol"]: r["cap"] for r in uni})[syms]
    # universe.json 的市值是抓取日(asof)前一個交易日的收盤 × 股數;要以那天的價格為基準換算,
    # 不能用最新收盤當基準(否則最新一天的市值永遠停在抓取當時,大跌的股票市值會被高估)
    from . import universe as U
    Cf = C.ffill()
    ref = Cf.loc[:pd.Timestamp(U.asof()) - pd.Timedelta(days=1)] if U.asof() else Cf.iloc[:0]
    base = ref.iloc[-1] if len(ref) else Cf.iloc[-1]
    cap = C / base * now_cap
    # 動能:半年報酬 + 收盤距 52 週高點,兩者取每天的百分位排名平均
    r126 = C / C.shift(126) - 1
    near = C / H.rolling(252, min_periods=200).max()
    ma50 = C.rolling(50).mean()
    ok = C.notna() & (C.notna().rolling(252).sum() >= 250) & (C > ma50)
    score = ((r126.rank(axis=1, pct=True) + near.rank(axis=1, pct=True)) / 2).where(ok)
    score_ret = r126.rank(axis=1, pct=True).where(ok)
    rk = lambda x: x.rank(axis=1, pct=True)
    r20, r60 = C / C.shift(20) - 1, C / C.shift(60) - 1
    vol60 = C.pct_change().rolling(60).std()
    brk = ((C >= H.rolling(252, min_periods=200).max() * 0.999) & (V / V.shift(1).rolling(20).mean() >= 1.5))
    brk10 = brk.rolling(10, min_periods=1).max().fillna(0)
    scores = {"mix": score, "ret": score_ret,
              "r20": rk(r20).where(ok), "r60": rk(r60).where(ok),
              "short_mix": ((rk(r20) + rk(r60) + rk(near)) / 3).where(ok),
              "volmom": rk(r126 / vol60).where(ok),
              "breakout": (score + 0.5 * brk10).where(ok),
              "r60_brk": (rk(r60) + 0.5 * brk10).where(ok),
              "short_mix_brk": ((rk(r20) + rk(r60) + rk(near)) / 3 + 0.5 * brk10).where(ok),
              "r60_near": ((rk(r60) + rk(near)) / 2).where(ok),
              "_brk10": brk10, "_r60": rk(r60), "_r20": rk(r20), "_near": rk(near)}   # _ 開頭:組合用的原料,不直接當分數
    ma = C.rolling(trail_ma).mean() if trail_ma else None
    # 逢低(沿用 stock-watch 研究的「跌深 + 沒爆量」):≥2 條件 + 比大盤多跌 4% + 距 20 日高點跌 15% + 量 < 2 倍
    idx = prices["0050.TW"]["Close"].reindex(cal)
    ret1, iret = C.pct_change(), idx.pct_change()
    dd20 = C / H.rolling(20).max() - 1
    ma20 = C.rolling(20).mean()
    madip = (ma20 > ma20.shift(5)) & ((C / ma20 - 1).abs() <= 0.015)
    n = (ret1 <= -0.03).astype(int) + (dd20 <= -0.10) + C.apply(lambda c: rsi(c, 14) <= 30) + madip
    vr = V / V.shift(1).rolling(20).mean()
    dip = (n >= 2) & (ret1.sub(iret, axis=0) <= -0.04) & (dd20 <= -0.15) & (vr < 2)
    # 市場環境
    correction = (idx < idx.rolling(200).mean()) | (idx / idx.rolling(60).max() - 1 <= -0.10)
    L = get("Low").ffill(limit=5)
    vwap = ((O + H + L + C) / 4).where(~gap, C)
    F = Features(C=C, O=O, vwap=vwap, cap=cap, score=score, score_ret=score_ret, scores=scores, ma=ma, dip=dip.fillna(False), dip_prio=-dd20,
                    correction=correction.fillna(False), mret=iret.fillna(0.0),
                    industry={r["symbol"]: r.get("industry") for r in uni}, names={r["symbol"]: r["name"] for r in uni})
    # 有月營收資料(cache/revenue.pkl)就加上營收類分數
    try:
        from . import altscores
        altscores.revenue_scores(F)
    except FileNotFoundError:
        pass
    return F


SCORE_DESC = {"mix": "半年報酬與距 52 週高點", "ret": "半年報酬", "r60": "近 3 個月股價報酬",
              "r60+rev_accel": "近 3 個月股價報酬與月營收年增加速", "r60+near+rev_accel": "近 3 個月股價報酬、距 52 週高點與月營收年增加速"}


def describe(p):
    """選股分數的中文描述(D-Plan、說明書、報告共用)。"""
    return SCORE_DESC.get(p.score, p.score)


def pick_score(F, p):
    return F.scores.get(p.score) if F.scores.get(p.score) is not None else (F.score_ret if p.score == "ret" else F.score)


def fill_order(F, d, p):
    """補足 20 檔時依序挑的股票:先照動能分數(主力前 n_sat 名之後的第 14、15… 名),
    動能合格的不夠才用市值大的;都排除不買的產業。
    這樣 20 檔全部符合「動能」理念(公開說明書的宣告),不會出現跌破 50 日線的大型股。"""
    sc = pick_score(F, p).loc[d].dropna().sort_values(ascending=False)
    mom = [s for s in sc.index if F.industry.get(s) not in p.exclude_ind]
    rest = [s for s in F.cap.loc[d].dropna().sort_values(ascending=False).index
            if F.industry.get(s) not in p.exclude_ind and s not in set(mom)]
    return mom + rest


def bench_weights(F, d, top=None):
    """當天的市值加權基準(預設 150 檔全部;top=N 只取前 N 大)。"""
    c = F.cap.loc[d].dropna()
    if top:
        c = c.nlargest(top)
    return (c / c.sum()).to_dict()


def _core(F, d, p):
    c = F.cap.loc[d].dropna().drop(TSMC, errors="ignore").nlargest(p.n_core)
    w = c / c.sum() * p.core_w
    for _ in range(10):                       # 單檔上限,超出的依比例分給其他核心股
        over = (w - p.core_single_max).clip(lower=0).sum()
        if over <= 1e-12:
            break
        w = w.clip(upper=p.core_single_max)
        room = (p.core_single_max - w).clip(lower=0)
        w += over * room / room.sum()
    out = w.to_dict()
    if TSMC in F.C.columns and pd.notna(F.C.at[d, TSMC]):
        out[TSMC] = p.tsmc_w
    return out


def target(F, d, state, p=DEFAULT, exclude=None):
    """d = 訊號日(用當天收盤以前的資料)。state:{"sat": {sym: {"entry": 價, "day": 進場日序, "kind": ...}}}。
    exclude:{sym: 原因},例如新聞風險檢查標出的重大利空;衛星不買、已持有的出場。
    回傳 (目標權重 dict 含 CASH, 新的 state, 說明 dict)。"""
    i = F.C.index.get_loc(d)
    core = _core(F, d, p)
    bear = bool(p.regime and F.correction.loc[d])
    big_drop = bool(p.rebal_drop and F.mret.loc[d] <= p.rebal_drop)
    sat_total = (p.sat_w_bear if bear and not (p.drop_deploy and big_drop) else p.sat_w) if p.satellite else 0.0
    sat_prev = dict(state.get("sat", {}))
    sat, why = {}, {}
    exclude = dict(exclude or {})
    panic_day = bool(p.panic and F.mret.loc[d] <= p.panic)
    for s, ind in F.industry.items():
        if ind and ind in p.exclude_ind:
            exclude.setdefault(s, f"不買產業別 {ind}")
    if p.satellite:
        sc = pick_score(F, p).loc[d].drop(list(core) + list(exclude), errors="ignore").dropna().sort_values(ascending=False)
        rank = {s: k + 1 for k, s in enumerate(sc.index)}
        c = F.C.loc[d]
        # 1) 已持有的:檢查出場條件
        for s, info in sat_prev.items():
            if s in core:
                why[s] = "升為核心"
                continue
            if s in exclude:
                why[s] = f"新聞風險:{exclude[s]}"
                continue
            px = c.get(s)
            if not px > 0:
                sat[s] = info                  # 停牌:先留著
                continue
            if px <= info["entry"] * (1 + p.stop):
                why[s] = f"停損({px / info['entry'] - 1:+.1%})"
            elif info["kind"] == "dip":
                if i - info["day"] >= p.dip_hold:
                    why[s] = f"逢低持有滿 {p.dip_hold} 天"
                else:
                    sat[s] = info
            elif panic_day:
                sat[s] = info                                   # 恐慌日:被大盤牽連的下跌不賣
            elif p.trail_ma and px < F.ma.at[d, s]:
                why[s] = f"跌破 {p.trail_ma} 日線"
            elif rank.get(s, 999) > p.sat_keep_rank:
                why[s] = f"選股分數排名掉到 {rank.get(s, '—')}"
            else:
                sat[s] = info
        # 2) 修正期:逢低名額
        if bear and p.dip_slots:
            dips = F.dip.iloc[max(0, i - 4):i + 1].any()          # 最近 5 天出現過訊號
            cand = F.dip_prio.loc[d][dips[dips].index].drop(list(core) + list(sat), errors="ignore")
            n_dip = sum(1 for v in sat.values() if v["kind"] == "dip")
            for s in cand.sort_values(ascending=False).index[:max(0, p.dip_slots - n_dip)]:
                sat[s] = {"entry": float(c[s]), "day": i, "kind": "dip"}
                why[s] = "新進:逢低"
        # 3) 補滿動能名額(恐慌日:今天跌得比大盤多的強勢股排前面,也就是被牽連的)
        order = list(sc.index)
        if panic_day:
            r1 = c / F.C.iloc[i - 1] - 1
            dragged = [s for s in order if r1.get(s, 0) < F.mret.loc[d]]
            order = dragged + [s for s in order if s not in dragged]
        def crowded(s):
            ind = F.industry.get(s)
            return bool(p.max_per_ind and ind and sum(F.industry.get(x) == ind for x in sat) >= p.max_per_ind)
        for s in order:
            if len(sat) >= p.n_sat:
                break
            if s not in sat and not crowded(s):
                sat[s] = {"entry": float(c[s]), "day": i, "kind": "mom"}
                why[s] = f"新進:選股分數第 {rank[s]} 名"
        # 4) 大跌時合格的動能股可能不夠(都跌破 50 日線):空的名額不留現金(現金上限 25%),
        #    先放市值大的股票,等下次調整再換成動能股
        if len(sat) < p.n_sat:
            for s in F.cap.loc[d].dropna().sort_values(ascending=False).index:
                if len(sat) >= p.n_sat:
                    break
                if s not in sat and s not in core and s not in exclude and c.get(s, 0) > 0:
                    sat[s] = {"entry": float(c[s]), "day": i, "kind": "mom"}
                    why[s] = "新進:合格股不足,暫放大型股"
    w = dict(core)
    for s in sat:
        w[s] = w.get(s, 0) + sat_total / len(sat)
    w[CASH] = 1 - sum(w.values())
    info = {"bear": bear, "changes": why}
    return w, {"sat": sat}, info


def decide(F, d, state, w, p=DEFAULT, rebalance=True, exclude=None, lim=rules.LIMITS):
    """每天收盤後的決策(回測與每日執行共用)。
    w:目前實際權重(含 CASH);rebalance:今天是不是完整調整日(每 5 個交易日一次)。
    回傳 (目標權重或 None = 不用交易, 必須完整執行的股票, 新 state, 說明)。
    完整調整日:重算核心+衛星;平常日:只處理停損和「單檔漲到 trim_at」的減碼。"""
    gap = lim.single_max - p.single_cap
    exclude = exclude or {}
    fill = [s for s in fill_order(F, d, p) if s not in exclude]   # 新聞重大利空的股票不補進
    if w.get(CASH, 0) > 0.99:                              # 全現金 = 第一天建倉
        p = p.but(cash_min=max(p.cash_min, p.cash_min_first))
    if rebalance or (p.rebal_drop and F.mret.loc[d] <= p.rebal_drop):
        tgt, state, info = target(F, d, state, p, exclude)
        return (rules.fix(tgt, set(F.C.columns), fill, lim, buffer=gap, fill_w=p.fill_w, cash_min=p.cash_min),
                set(), state, info)
    c = F.C.loc[d]
    state = {"sat": dict(state["sat"])}
    forced, tgt, why = set(), dict(w), {}
    for s, info in list(state["sat"].items()):
        if w.get(s, 0) > 0 and c[s] <= info["entry"] * (1 + p.stop):
            forced.add(s)
            tgt[s] = 0.0
            why[s] = f"停損({c[s] / info['entry'] - 1:+.1%})"
            del state["sat"][s]
    # 新聞重大利空:已持有的出場(含補足小部位;主力有利空時 dplan 會改成完整調整日)
    for s in exclude:
        if w.get(s, 0) > 0 and s not in forced:
            forced.add(s)
            tgt[s] = 0.0
            why[s] = "新聞重大利空"
            state["sat"].pop(s, None)
    for s in list(tgt):
        if s == CASH:
            continue
        top = lim.tsmc_max - (lim.single_max - p.trim_at) if s == TSMC else p.trim_at
        if tgt[s] > top:                                   # 漲到 trim_at 就減回 single_cap,隔天再漲停也不會超標
            forced.add(s)
            tgt[s] = (lim.tsmc_max - gap) if s == TSMC else p.single_cap
            why[s] = f"漲到 {w[s]:.1%},減碼避免超過上限"
    info = {"bear": bool(p.regime and F.correction.loc[d]), "changes": why}
    if not forced:
        return None, set(), state, info
    # 停損後現金可能超過 25%、檔數可能少於 20 → 一樣交給規則修正器
    tgt[CASH] = 1 - sum(v for s, v in tgt.items() if s != CASH)
    return (rules.fix(tgt, set(F.C.columns), fill, lim, buffer=gap, fill_w=p.fill_w, cash_min=p.cash_min),
            forced, state, info)
