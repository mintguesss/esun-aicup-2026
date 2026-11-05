"""開賽前實戰演練(10/19 ~ 10/23):用真實行情模擬平台結算,每天走完整的 D-Plan 流程。

每天收盤後(排程 AICUP-rehearsal):
  1. 結算:昨晚產生的委託,用「今天真實的成交均價」成交(證交所:成交金額 ÷ 成交股數;櫃買:均價),
     扣手續費 0.1425%、賣出證交稅 0.3%;現金變負數 = 當天交易作廢(和比賽規則一樣)
  2. 淨值 = 現金 + Σ 股數 × 今天收盤價
  3. 做一份和官方格式一樣的模擬資料包(trade_date = 下一個交易日)
  4. 照比賽流程產生 D-Plan(新聞、LLM、檢核)→ out/rehearsal/<交易日>/
  5. 推播:模擬淨值、和 0050 比、委託、檢核結果

帳戶:data/rehearsal.json(和正式帳戶 data/state.json 分開)。

    python -m agent.rehearsal            照今天的狀態跑一次
    python -m agent.rehearsal --status   只看目前的模擬淨值
"""
import csv
import io
import json
import sys
from datetime import date, datetime

import pandas as pd

from . import dplan, llm, rules
from . import prices as P
from . import strategy as S
from . import universe
from .paths import DATA, ROOT

STATE = DATA / "rehearsal.json"
OUT = ROOT / "out" / "rehearsal"
NAV0 = 1_000_000_000
FEE_BUY, FEE_SELL = 0.001425, 0.001425 + 0.003


def official_vwap(day):
    """當天各股成交均價 {代號: 均價}。"""
    d = pd.Timestamp(day)
    out = {}
    try:
        rows = list(csv.reader(io.StringIO(dplan._get_text(dplan.TWSE_DAY.format(d.strftime("%Y%m%d"))))))
        for r in rows[1:]:
            # 這個 API 不管 date 參數都回最新一天,要自己核對日期
            if len(r) >= 5 and dplan._roc(r[0]) == str(d.date()):
                sh, amt = dplan._px(r[3]), dplan._px(r[4])
                if sh and amt:
                    out[r[1].strip()] = amt / sh
    except Exception as e:
        print(f"[warn] 證交所均價失敗:{e}")
    try:
        j = json.loads(dplan._get_text(dplan.TPEX_DAY.format(d.strftime("%Y/%m/%d").replace("/", "%2F"))))
        for t in j.get("tables", []):
            for r in t.get("data", []):
                if len(r) >= 8 and dplan._px(r[7]):
                    out[r[0].strip()] = dplan._px(r[7])
    except Exception as e:
        print(f"[warn] 櫃買均價失敗:{e}")
    return out


def load():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"cash": NAV0, "shares": {}, "sat": {}, "history": [], "pending": None, "nav": {}, "log": []}


def save(st):
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def settle(st, day):
    """把 pending(交易日 = day)的委託用 day 的均價成交。回傳說明文字。"""
    pend = st.get("pending")
    if not pend or pend["trade_date"] != str(day):
        return None
    vwap = official_vwap(day)
    cash, shares = st["cash"], dict(st["shares"])
    skipped = []
    for o in sorted(pend["orders"], key=lambda o: o["side"] != "SELL"):       # 先賣後買(結算以淨額計)
        px = vwap.get(o["ticker"])
        if not px:
            skipped.append(o["ticker"])
            continue
        n = o["shares"]
        if o["side"] == "BUY":
            cash -= n * px * (1 + FEE_BUY)
            shares[o["ticker"]] = shares.get(o["ticker"], 0) + n
        else:
            n = min(n, shares.get(o["ticker"], 0))
            cash += n * px * (1 - FEE_SELL)
            shares[o["ticker"]] = shares.get(o["ticker"], 0) - n
            if shares[o["ticker"]] <= 0:
                shares.pop(o["ticker"])
    if cash < 0:
        st["pending"] = None
        return f"⚠ 現金變負數({cash:,.0f}),依規則 {day} 的交易全部作廢"
    st["cash"], st["shares"] = cash, shares
    st["sat"] = pend["sat"]
    st["history"].append({"trade_date": str(day), "orders": len(pend["orders"])})
    st["pending"] = None
    return f"{day} 成交 {len(pend['orders']) - len(skipped)} 筆(用當日均價)" + (f",缺均價未成交:{skipped}" if skipped else "")


def run():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    from .daily import push, push_file
    P.main()
    try:
        from . import altdata
        altdata.revenue()
    except Exception as e:
        print(f"[warn] 月營收更新失敗:{e}")
    prices, uni = P.load(), universe.load()
    cal = P.calendar(prices)
    d = cal[-1]
    st = load()
    note = settle(st, d.date())
    # 淨值(今天收盤)
    closes = dplan.official_closes(d)
    close = {c: v[0] for c, v in closes.items() if v[1] == str(d.date())}
    held = {c: n for c, n in st["shares"].items() if n > 0}
    nav = st["cash"] + sum(n * close.get(c, 0) for c, n in held.items())
    if held:
        st["nav"][str(d.date())] = nav
    # 下一個交易日的模擬資料包
    nxt = str((d + pd.offsets.BDay(1)).date())
    team = dplan.team_id()
    if not held and not st["history"]:
        dp = dplan.synth_day1(team, nxt)
        dp["_note"] = "開賽前演練:推定的第一天資料包"
    else:
        dp = {"schema_version": "3.0", "doc_type": "DataPack", "team_id": team, "trade_date": nxt,
              "as_of_date": str(d.date()), "generated_at": dplan.now(), "missing": [],
              "prev_day_orders": {"outcome": "executed", "void_reasons": [], "excluded_codes": []},
              "account": {"cash": st["cash"], "cash_ratio_tradable": st["cash"] / nav, "nav_tradable": nav, "aum": nav,
                          "receivable_cash": 0.0, "holdings_count": len(held)},
              "holdings": [{"code": c, "shares": n, "receivable_shares": 0, "close_price": close.get(c),
                            "tradable_weight": n * close.get(c, 0) / nav} for c, n in held.items()],
              "compliance": {"violations": 0, "notices": 0, "incidents": []},
              "_note": "開賽前演練:Agent 依真實均價與收盤價模擬的資料包"}
    model = "haiku" if llm.available() else None
    doc, sm = dplan.build(dp, prices, uni, S.AGGRESSIVE, {"sat": st["sat"], "history": st["history"]}, model,
                          fetch_news=True, closes=closes)
    errs, _ = dplan.check(doc, dp)
    perrs, w = dplan.post_trade_check(doc, dp, {c.split(".")[0]: v for c, v in sm["close"].items()},
                                      {r["symbol"] for r in uni})
    out = OUT / nxt
    out.mkdir(parents=True, exist_ok=True)
    f = out / f"D-Plan_{team}_{nxt}.json"
    f.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "datapack.json").write_text(json.dumps(dp, ensure_ascii=False, indent=1), encoding="utf-8")
    st["pending"] = {"trade_date": nxt, "orders": doc["orders"], "sat": sm["new_state"]["sat"]}
    st["log"].append({"date": str(d.date()), "nav": nav, "next": nxt, "orders": len(doc["orders"]),
                      "errors": errs + perrs, "review": sm.get("review", []), "llm_usd": sm.get("llm_usd", 0)})
    save(st)
    # 和 0050 比(從第一次成交日的前一天收盤起算)
    navs = pd.Series(st["nav"]).sort_index()
    lines = ["✅ 不用做任何事(開賽前演練,附件不用上傳)", f"演練 {d.date()} 收盤:" + (f"模擬淨值 {nav:,.0f}" if held else "尚未建倉(第一天的單明天成交)")]
    if note:
        lines.append(note)
    if len(navs) >= 1 and st["history"]:
        start = pd.Timestamp(st["history"][0]["trade_date"]) - pd.offsets.BDay(1)
        idx = prices["0050.TW"]["Close"]
        idx = idx.reindex(idx.index.union([start, d])).ffill()
        lines.append(f"演練以來 {nav / NAV0 - 1:+.2%}(0050 {idx[d] / idx[start] - 1:+.2%})")
    lines.append(f"產生 {nxt} 的 D-Plan:委託 {len(doc['orders'])} 筆、預估現金 {sm['cash_after']:.1%};"
                 + ("檢核全部通過" if not (errs or perrs) else "⚠ 檢核沒過:" + ";".join(errs + perrs)[:150]))
    high = [i for i in sm.get("review", []) if i.get("severity") == "high"]
    if high:
        lines.append("自我審查:" + ";".join(i["problem"][:40] for i in high[:2]))
    lines.append(f"LLM 今天 ${sm.get('llm_usd', 0):.3f},累計 ${llm.spent():.2f}")
    msg = "\n".join(lines)
    print(msg)
    push_file(f, msg, "AI CUP 演練") or push(msg, "AI CUP 演練")
    return msg


def status():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    st = load()
    for k, v in sorted(st["nav"].items()):
        print(f"{k}  {v:,.0f}  {v / NAV0 - 1:+.2%}")
    print("待成交:", (st.get("pending") or {}).get("trade_date"), len((st.get("pending") or {}).get("orders", [])), "筆")


if __name__ == "__main__":
    status() if "--status" in sys.argv else run()
