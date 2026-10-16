"""營收類、法人籌碼類的選股分數,加進 Features.scores(研究用;要先有 cache/revenue.pkl、cache/flows.pkl)。

避免偷看未來:
  - 月營收:M 月的營收在 M+1 月 10 日前公布,一律從 M+1 月 11 日(遇假日順延到下一個交易日)才開始使用
  - 法人買賣超:收盤後公布,當天收盤後的決策就能用(和我們「收盤後決策、隔天成交」的流程一致)
所有分數都只在「動能資格」(收盤在 50 日線上、資料滿一年)的股票裡排名。
"""
import pandas as pd

from .paths import CACHE


def _ok(F):
    return F.score.notna()


def revenue_scores(F, rev=None, lag_days=10):
    """lag_days:資料月份 M 的營收從 M+1 月 1 日再過幾天開始使用(預設 10 → 11 日;壓力測試用 19、40)。"""
    rev = rev if rev is not None else pd.read_pickle(CACHE / "revenue.pkl")
    code2sym = {s.split(".")[0]: s for s in F.C.columns}
    rev = rev[[c for c in rev.columns if c in code2sym]].rename(columns=code2sym).sort_index()
    r3 = rev.rolling(3, min_periods=3).sum()
    yoy = rev / rev.shift(12) - 1                     # 單月年增
    yoy3 = r3 / r3.shift(12) - 1                      # 近 3 個月年增(較穩)
    accel = yoy3 - yoy3.shift(3)                      # 年增率加速
    high12 = (r3 >= r3.rolling(12, min_periods=12).max() * 0.999).astype(float)   # 近 3 月營收創一年新高
    # 公布日:資料月份 M → M+1 月 11 日起可用;對齊到交易日(之後的交易日都沿用最近一次公布的值)
    def to_daily(x):
        x = x.copy()
        x.index = [m + pd.offsets.MonthBegin(1) + pd.Timedelta(days=lag_days) for m in x.index]
        return x.reindex(x.index.union(F.C.index)).ffill().reindex(F.C.index)
    ok = _ok(F)
    rk = lambda x: x.rank(axis=1, pct=True)
    yoy3_d, accel_d, high_d, yoy_d = to_daily(yoy3), to_daily(accel), to_daily(high12), to_daily(yoy)
    mix = F.scores["mix"]
    out = {
        "rev_yoy3": rk(yoy3_d).where(ok),
        "rev_accel": rk(accel_d).where(ok),
        "rev_yoy_accel": ((rk(yoy3_d) + rk(accel_d)) / 2).where(ok),
        "mix+rev_yoy3": ((mix + rk(yoy3_d)) / 2).where(ok),
        "mix+rev_accel": ((mix + rk(accel_d)) / 2).where(ok),
        "mix+rev_high": (mix + 0.5 * high_d.fillna(0)).where(ok),
        "mix+rev_yoy3+accel": ((2 * mix + rk(yoy3_d) + rk(accel_d)) / 4).where(ok),
    }
    out["_rev_yoy3"], out["_rev_accel"] = yoy3_d, accel_d          # 原始值(D-Plan 事實層用)
    # 和價格類最佳(3 個月報酬、爆量加分)的組合
    acc, r60, brk, near = rk(accel_d), F.scores["_r60"], F.scores["_brk10"], F.scores["_near"]
    out.update({
        "r60+rev_accel": ((r60 + acc) / 2).where(ok),
        "r60+rev_accel+brk": ((r60 + acc) / 2 + 0.5 * brk).where(ok),
        "mix+rev_accel+brk": ((mix + acc) / 2 + 0.5 * brk).where(ok),
        "rev_accel+brk": (acc + 0.5 * brk).where(ok),
        "r60+near+rev_accel": ((r60 + near + acc) / 3).where(ok),
        "r60+rev_accel+yoy3": ((r60 + acc + rk(yoy3_d)) / 3).where(ok),
    })
    F.scores.update(out)
    return list(out)


def flow_scores(F, flows=None):
    flows = flows if flows is not None else pd.read_pickle(CACHE / "flows.pkl")
    code2sym = {s.split(".")[0]: s for s in F.C.columns}
    vol = None
    out = {}
    ok = _ok(F)
    rk = lambda x: x.rank(axis=1, pct=True)
    mix = F.scores["mix"]
    for kind, df in (("trust", flows["trust"]), ("foreign", flows["foreign"])):
        df = df[[c for c in df.columns if c in code2sym]].rename(columns=code2sym)
        df.index = pd.to_datetime(df.index)
        df = df.reindex(F.C.index).fillna(0.0)
        if vol is None:
            # 用 60 日平均成交量正規化:「買超了幾天的成交量」,大小型股可以比較
            from . import prices as P
            pr = P.load()
            vol = pd.DataFrame({s: pr[s]["Volume"] for s in F.C.columns if s in pr}).reindex(F.C.index)
            vol = vol.rolling(60, min_periods=20).mean().replace(0, float("nan"))
        n20 = df.rolling(20).sum() / vol
        n5 = df.rolling(5).sum() / vol
        streak = (df > 0).astype(int).rolling(10).sum()               # 近 10 天有幾天買超
        out[f"{kind}20"] = rk(n20).where(ok)
        out[f"{kind}5"] = rk(n5).where(ok)
        out[f"{kind}_streak"] = rk(streak + n20.rank(axis=1, pct=True) / 10).where(ok)
        out[f"mix+{kind}20"] = ((mix + rk(n20)) / 2).where(ok)
    out["mix+trust20+foreign20"] = ((2 * mix + out["trust20"].fillna(0) + out["foreign20"].fillna(0)) / 4).where(ok)
    F.scores.update(out)
    return list(out)
