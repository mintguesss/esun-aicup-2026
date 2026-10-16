"""比賽規則檢查器:送出前一定要過。

權重 dict:{symbol: 佔淨值比例, ..., "CASH": 現金比例},總和 = 1。
規則(初賽簡章):
  - 持股 20~30 檔
  - 台積電單檔 ≤ 25%,其他單檔 ≤ 10%
  - 現金 ≤ 25%,不能負(禁止融資)、不能有負權重(禁止放空)
  - 標的必須在 150 檔股票池內
  - Active Share ≥ 20%(基準待官方確認;預設用 150 檔市值加權)
"""
from dataclasses import dataclass

TSMC = "2330.TW"
CASH = "CASH"


@dataclass(frozen=True)
class Limits:
    n_min: int = 20
    n_max: int = 30
    tsmc_max: float = 0.25
    single_max: float = 0.10
    cash_max: float = 0.25
    active_share_min: float = 0.20


LIMITS = Limits()


def active_share(w, bench):
    """0.5 × Σ|w_i − b_i|,只看股票部位(兩邊都正規化成股票合計 100%)。"""
    ws = {s: v for s, v in w.items() if s != CASH and v > 0}
    tw, tb = sum(ws.values()), sum(bench.values())
    if tw <= 0 or tb <= 0:
        return 1.0
    keys = set(ws) | set(bench)
    return 0.5 * sum(abs(ws.get(k, 0) / tw - bench.get(k, 0) / tb) for k in keys)


def check(w, universe, bench=None, lim=LIMITS, tol=1e-6):
    """回傳違規清單(空 = 通過)。"""
    errs = []
    stocks = {s: v for s, v in w.items() if s != CASH}
    cash = w.get(CASH, 0.0)
    total = cash + sum(stocks.values())
    if abs(total - 1) > 1e-4:
        errs.append(f"權重合計 {total:.4f} ≠ 1")
    neg = [s for s, v in w.items() if v < -tol]
    if neg:
        errs.append(f"負權重(放空/融資):{neg}")
    held = [s for s, v in stocks.items() if v > tol]
    if not lim.n_min <= len(held) <= lim.n_max:
        errs.append(f"持股 {len(held)} 檔,不在 {lim.n_min}~{lim.n_max}")
    out = [s for s in held if s not in universe]
    if out:
        errs.append(f"不在股票池:{out}")
    for s in held:
        cap = lim.tsmc_max if s == TSMC else lim.single_max
        if stocks[s] > cap + tol:
            errs.append(f"{s} 佔 {stocks[s]:.2%},超過上限 {cap:.0%}")
    if cash > lim.cash_max + tol:
        errs.append(f"現金 {cash:.2%} 超過 {lim.cash_max:.0%}")
    if bench:
        a = active_share(w, bench)
        if a < lim.active_share_min - tol:
            errs.append(f"Active Share {a:.1%} 低於 {lim.active_share_min:.0%}")
    return errs


def fix(w, universe, fill_order, lim=LIMITS, buffer=0.015, cash_min=0.005, cash_buffer=0.04, fill_w=0.01):
    """把目標權重修到符合規則,並留緩衝避免隔天價格變動就超標:
    單檔比上限低 buffer;現金至少 cash_min(付手續費)、最多 cash_max − cash_buffer(大跌時現金比例會被動變高)。
    fill_order:補檔數時依序挑的股票(例如市值大到小),每檔 fill_w。回傳新的 dict。"""
    w = {s: max(0.0, v) for s, v in w.items() if s == CASH or (s in universe and v > 0)}
    w.pop(CASH, None)
    # 檔數不足:依序補進 fill_w 小部位(超過 100% 時最後會等比例縮減)
    for s in fill_order:
        if len(w) >= lim.n_min:
            break
        if s in universe and s not in w:
            w[s] = fill_w
    # 檔數太多:砍最小的
    while len(w) > lim.n_max:
        s = min(w, key=w.get)
        w.pop(s)
    _cap(w, lim, buffer)
    # 現金 = 1 − 股票合計(上面砍掉、壓掉的部分自動變現金),再把現金壓在上限內
    stock = sum(w.values())
    cash = 1 - stock
    if cash > lim.cash_max - cash_buffer:
        scale = (1 - (lim.cash_max - cash_buffer)) / stock
        w = {s: v * scale for s, v in w.items()}
        cash = 1 - sum(w.values())
        cash += _cap(w, lim, buffer)  # 放大後可能又碰到單檔上限
    if cash < cash_min:
        stock = sum(w.values())
        w = {s: v * (1 - cash_min) / stock for s, v in w.items()}
        cash = cash_min
    w[CASH] = cash
    return w


def _cap(w, lim, buffer):
    """就地把單檔壓到上限內,超出的部分依剩餘空間分給其他股票;都滿了就回傳要轉成現金的量。"""
    limit = {s: (lim.tsmc_max if s == TSMC else lim.single_max) - buffer for s in w}
    to_cash = 0.0
    for _ in range(20):
        excess = sum(max(0.0, w[s] - limit[s]) for s in w)
        if excess <= 1e-12:
            break
        for s in w:
            w[s] = min(w[s], limit[s])
        room = {s: limit[s] - w[s] for s in w if limit[s] - w[s] > 1e-9}
        tot = sum(room.values())
        if tot <= excess:
            for s in room:
                w[s] = limit[s]
            to_cash += excess - tot
            break
        for s, r in room.items():
            w[s] += excess * r / tot
    return to_cash
