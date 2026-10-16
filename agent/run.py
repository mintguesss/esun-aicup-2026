"""每天執行:算出明天的目標持股 → 規則檢查 → 交易清單 → 決策報告。

    python -m agent.run                 用最新資料產生 out/<日期>/(不提交)
    python -m agent.run --no-fetch      不重新下載價格(用 cache)
    python -m agent.run --llm haiku     報告與新聞風險檢查用 LLM(haiku / sonnet / opus;預設不用 LLM,報告用範本、不做新聞排除)
    python -m agent.run --stable        用穩健版參數(預設是比賽版 AGGRESSIVE)
    python -m agent.run --commit        把今天的結果當作「已成交」寫回 data/state.json(拿到官方成交回報前先用這個)
    python -m agent.run --state data/paper_state.json   用另一個帳戶檔(乾跑用)
    python -m agent.run --rebalance     不管排程,今天強制完整調整

選股與權重完全由程式規則決定(strategy.py),LLM 只負責把數據寫成報告,不會改任何權重。
交易書與決策報告的正式格式等官方公布後再接(目前輸出 CSV / Markdown 草稿)。
"""
import json
import sys
from datetime import date

import pandas as pd

from . import prices as P
from . import news, report, rules
from . import strategy as S
from . import universe
from .paths import DATA, ROOT

STATE = DATA / "state.json"
NAV0 = 1_000_000_000
LOT = 1000                    # 一張 = 1000 股(零股是否允許待官方確認)


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"cash": NAV0, "shares": {}, "sat": {}, "history": []}


def to_lots(target, px, nav, lot=LOT, cash_min=0.005):
    """目標權重 → 目標股數(整張)。
    小部位(例如補足檔數的 0.3%)無條件捨去會變 0 張、少一檔,所以有權重的至少 1 張;
    錢不夠時,從「湊整後超出目標最多」的股票一張一張減。"""
    sh = {}
    for s, w in target.items():
        if s == rules.CASH or w <= 0:
            continue
        p = float(px[s])
        sh[s] = max(lot, int(w * nav / p / lot) * lot)
    budget = nav * (1 - cash_min)
    while sum(n * float(px[s]) for s, n in sh.items()) > budget:
        s = max((x for x in sh if sh[x] > lot), key=lambda x: sh[x] * float(px[x]) / nav - target[x])
        sh[s] -= lot
    return sh


def lot_weights(sh, px, nav):
    w = {s: n * float(px[s]) / nav for s, n in sh.items()}
    w[rules.CASH] = 1 - sum(w.values())
    return w


def orders(sh, st, px, target):
    """目標股數 − 現有股數 = 要買賣的股數。"""
    rows = []
    for s in sorted(set(sh) | set(st["shares"])):
        want, have = int(sh.get(s, 0)), int(st["shares"].get(s, 0))
        if want != have:
            rows.append({"symbol": s, "side": "買" if want > have else "賣", "shares": abs(want - have),
                         "price_ref": round(float(px[s]), 2), "target_shares": want,
                         "target_w": round(target.get(s, 0), 4)})
    return pd.DataFrame(rows)


def main(argv=None):
    """回傳 dict 摘要(給 daily.py 用)。"""
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    args = sys.argv[1:] if argv is None else argv
    global STATE
    if "--state" in args:
        STATE = ROOT / args[args.index("--state") + 1]
    if "--no-fetch" not in args:
        P.main()
    prices = P.load()
    uni = universe.load()
    p = S.STABLE if "--stable" in args else S.AGGRESSIVE
    model = args[args.index("--llm") + 1] if "--llm" in args else None
    F = S.build(prices, uni, p.trail_ma)
    d = F.C.index[-1]
    st = load_state()
    px = F.C.loc[d]
    nav = st["cash"] + sum(n * float(px[s]) for s, n in st["shares"].items())
    # 新聞風險:目前衛星持股 + 動能前 30 名候選
    watch = set(st["sat"]) | set(S.pick_score(F, p).loc[d].dropna().nlargest(30).index)
    try:
        heads = news.by_stock(news.fetch(), watch)
    except Exception as e:
        print(f"[warn] 抓新聞失敗:{e}")
        heads = {}
    flagged, nusage = news.risk_check(heads, F.names, model)
    # 和回測同一套決策:每 5 個交易日完整調整一次(第一天、或新聞標出持股有重大利空時也調整),
    # 其他日子只處理停損和單檔超標
    w = lot_weights(st["shares"], px, nav) if st["shares"] else {rules.CASH: 1.0}
    n_days = len(st["history"]) - (1 if st["history"] and st["history"][-1]["date"] == str(d.date()) else 0)
    rebalance = (not st["shares"] or n_days % 5 == 0 or "--rebalance" in args
                 or bool(set(flagged) & set(st["sat"])))
    tgt, forced, new_sat, info = S.decide(F, d, {"sat": st["sat"]}, w, p, rebalance=rebalance, exclude=flagged)
    info["news"] = {"flagged": flagged, "n_stocks_with_news": len(heads)}
    info["rebalance"] = rebalance
    print(f"第 {n_days + 1} 個交易日:" + ("完整調整日" if rebalance else
                                          ("平常日,處理停損/超標" if tgt is not None else "平常日,不用交易")))
    bench = S.bench_weights(F, d)
    if tgt is None:
        sh, tgt = dict(st["shares"]), w
    else:
        sh = to_lots(tgt, px, nav)
    real = lot_weights(sh, px, nav)                # 湊成整張以後的實際權重,規則以這個為準
    errs = rules.check(real, set(F.C.columns), bench)
    if errs:
        raise RuntimeError(f"規則檢查沒過,停止(不產生交易書):{errs}")
    od = orders(sh, st, px, tgt)
    tgt = real
    facts = report.facts(F, d, tgt, info, bench, od, nav, prices, p)
    out = ROOT / "out" / str(d.date())
    out.mkdir(parents=True, exist_ok=True)
    pd.Series(tgt).rename("weight").to_csv(out / "target.csv", encoding="utf-8-sig")
    od.to_csv(out / "orders.csv", index=False, encoding="utf-8-sig")
    (out / "facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
    text, usage = report.write(facts, model)
    (out / "report.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"\n輸出到 {out}" + (f";LLM 用量 {usage}" if usage else ""))
    if "--commit" in args and st["history"] and st["history"][-1]["date"] == str(d.date()):
        print(f"[warn] {d.date()} 已經寫回過,這次不重複寫回")
    elif "--commit" in args:
        # 先假設照參考價成交;拿到官方成交回報後改成讀回報
        for r in od.itertuples():
            n = r.shares if r.side == "買" else -r.shares
            st["cash"] -= n * r.price_ref * (1 + (0.001425 if n > 0 else -0.004425))
            st["shares"][r.symbol] = st["shares"].get(r.symbol, 0) + n
            if st["shares"][r.symbol] <= 0:
                del st["shares"][r.symbol]
        st["sat"] = new_sat
        st["history"].append({"date": str(d.date()), "nav": nav, "run": str(date.today())})
        STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已寫回 {STATE}")
    return {"date": str(d.date()), "nav": nav, "orders": len(od), "holdings": len(sh),
            "cash": real[rules.CASH], "bear": info["bear"], "changes": info["changes"],
            "flagged": flagged, "out": str(out)}


if __name__ == "__main__":
    main()
