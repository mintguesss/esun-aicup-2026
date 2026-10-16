"""條件會不會「看市場環境」而反過來?把訊號依市場環境分組,再看每個條件在各組裡是否穩定。
環境:大盤多空(指數 vs 200 日線)、波動高低(指數 20 日波動 vs 過去 500 天中位數)、大盤近 20 日漲跌。
一致 = 同一種環境下,台美 × 訓練測試四格方向相同且差距都 > 0.3%,每格至少 30 筆。
用法: python -m research.regimes      結果寫到 research/RESULTS_regimes.md
"""
import sys

import numpy as np
import pandas as pd

from . import features as F
from . import study as S

MIN_N = 30


def index_regimes(prices):
    out = {}
    for mk, sym in S.INDEX.items():
        c = prices[sym]["Close"]
        r = c.pct_change()
        vol = r.rolling(20).std() * np.sqrt(252)
        out[mk] = pd.DataFrame({
            "bull": c > c.rolling(200).mean(),
            "hivol": vol > vol.rolling(500, min_periods=250).median(),   # 只用過去資料,不偷看
            "up20": c.pct_change(20) > 0,
            "vol20": vol, "ret20": c.pct_change(20), "ma200gap": c / c.rolling(200).mean() - 1,
        })
    return out


REGIMES = {
    "bull": ("大盤在 200 日線上(多頭)", "大盤在 200 日線下(空頭)"),
    "hivol": ("大盤波動偏高", "大盤波動偏低"),
    "up20": ("大盤近 20 日上漲", "大盤近 20 日下跌"),
}


def cell(d, feat):
    a, b = d[d[feat]], d[~d[feat]]
    if len(a) < MIN_N or len(b) < MIN_N:
        return None, len(a), len(b)
    return a["x20"].mean() - b["x20"].mean(), len(a), len(b)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    prices = pd.read_pickle(S.CACHE / "prices.pkl")
    E = F.build(prices, pd.read_pickle(S.CACHE / "earnings.pkl")).dropna(subset=["x20"])
    R = index_regimes(prices)
    for col in ("bull", "hivol", "up20"):
        E[col] = False
        for mk in ("US", "TW"):
            m = E.mk == mk
            E.loc[m, col] = R[mk][col].reindex(E.index[m]).fillna(False).astype(bool).values
    out = ["# 條件在不同市場環境下的效果(已觸發訊號之後 20 天的超額,差 = 有 − 沒有)", "",
           "一致 = 同一種環境下,台美 × 訓練/測試四格方向相同、差距都 > 0.3%、每格至少 30 筆。", ""]
    found = []
    for reg, (on_name, off_name) in REGIMES.items():
        for state, sname in ((True, on_name), (False, off_name)):
            out += [f"## {sname}", "", "| 條件 | 美股 訓練 | 美股 測試 | 台股 訓練 | 台股 測試 | 判斷 |", "|---|---:|---:|---:|---:|---|"]
            for feat, (desc, _) in F.FEATURES.items():
                if feat in ("regime",):
                    continue
                cells = []
                for mk in ("US", "TW"):
                    for per in (S.TRAIN, S.TEST):
                        d = E[(E.mk == mk) & (E[reg] == state) & (E.index >= per[0]) & (E.index <= per[1])]
                        cells.append(cell(d, feat))
                diffs = [c[0] for c in cells]
                ok = all(x is not None for x in diffs) and (all(x > 0.003 for x in diffs) or all(x < -0.003 for x in diffs))
                verdict = ("✅ 一致較好" if diffs[0] > 0 else "❌ 一致較差") if ok else ""
                if ok:
                    found.append((reg, state, sname, feat, desc, diffs))
                txt = [("—" if c[0] is None else f"{c[0] * 100:+.2f}%") + f"<br><small>{c[1]}/{c[2]}</small>" for c in cells]
                out.append(f"| {desc} | " + " | ".join(txt) + f" | {verdict} |")
            out.append("")
    out += ["## 摘要:在特定環境下四格一致的條件", ""]
    out += [f"- {sname}:{desc} {'較好' if d[0] > 0 else '較差'}(差距 " + "、".join(f"{x * 100:+.1f}%" for x in d) + ")"
            for reg, st, sname, feat, desc, d in found] or ["- 無"]
    # 現在的環境
    out += ["", "## 現在的市場環境(資料最後一天)", ""]
    for mk, name in (("US", "美股 SPY"), ("TW", "台股 0050")):
        r = R[mk].dropna().iloc[-1]
        day = R[mk].dropna().index[-1].date()
        out.append(f"- {name}({day}):{'多頭(200 日線上)' if r.bull else '空頭(200 日線下)'},距 200 日線 {r.ma200gap * 100:+.1f}%;"
                   f"波動{'偏高' if r.hivol else '偏低'}(年化 {r.vol20 * 100:.0f}%);近 20 日 {r.ret20 * 100:+.1f}%")
    (S.ROOT / "research" / "RESULTS_regimes.md").write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out[-len(found) - 8:]))


if __name__ == "__main__":
    main()
