"""統計頁的資料:用每天的平台資料包重建每檔股票開賽以來的進出與損益。

平台沒有成交明細,所以:
  - 當天股數變動 = 今天結算持股 − 前一天結算持股
  - 成交價 = 當天官方成交均價(比賽規則就是以當日均價成交)
  - 手續費與稅 = 現金實際變動和「股數變動 × 均價」的差額,依成交金額比例分給當天有交易的股票
這樣每檔損益加總會剛好等於平台淨值的變化。成本用平均成本法,出清時算已實現損益。
"""
import json
import time
from datetime import date, timedelta
from pathlib import Path

from . import universe
from .dplan import FIRST_DAY
from .paths import DATA, ROOT

NAV0 = 1_000_000_000
VWAP = DATA / "vwap"
_cache = {"key": None, "data": None}
_bench = {"t": 0.0, "data": {}}


def packs():
    """每個結算日最新的一份平台資料包,依結算日排序。"""
    best = {}
    for f in (ROOT / "inbox").glob("DataPack_*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        d = j.get("as_of_date")
        if j.get("_note") or not d or not j.get("account"):
            continue
        if d not in best or j.get("generated_at", "") > best[d].get("generated_at", ""):
            best[d] = j
    return [best[d] for d in sorted(best)]


def vwap(day):
    """當天官方成交均價 {代號: 均價},抓過就存檔(盤後資料不會再變)。"""
    f = VWAP / f"{day}.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    from .rehearsal import official_vwap
    v = official_vwap(day)
    if v:
        VWAP.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(v), encoding="utf-8")
    return v


def bench():
    """0050、00981A 的每日收盤(Yahoo,1 小時快取){代號: {日期: 收盤}}。"""
    if _bench["data"] and time.time() - _bench["t"] < 3600:
        return _bench["data"]
    out = {}
    try:
        import yfinance as yf
        start = str(date.fromisoformat(FIRST_DAY) - timedelta(days=14))
        df = yf.download(["0050.TW", "00981A.TW"], start=start, progress=False, auto_adjust=False, group_by="ticker")
        for s in ("0050.TW", "00981A.TW"):
            d = df[s].dropna(subset=["Close"])
            d = d[d["Volume"] > 0]
            out[s.split(".")[0]] = {str(i.date()): float(c) for i, c in d["Close"].items()}
    except Exception as e:
        print(f"[warn] 基準收盤失敗:{e}", flush=True)
    _bench.update(t=time.time(), data=out)
    return out


def settled():
    """只用平台結算資料算的部分;資料包沒變就用快取。"""
    ps = packs()
    key = tuple((p["as_of_date"], p.get("generated_at")) for p in ps)
    if _cache["key"] == key:
        return _cache["data"]
    names = {r["symbol"].split(".")[0]: r["name"] for r in universe.load()}
    st, trades, days, other = {}, [], [], 0.0
    prev_sh, prev_px, prev_cash, prev_nav = {}, {}, float(NAV0), float(NAV0)
    for p in ps:
        d = p["as_of_date"]
        sh = {h["code"]: int(h["shares"]) for h in p["holdings"] if h.get("shares")}
        px = {h["code"]: float(h["close_price"]) for h in p["holdings"]}
        cash, nav = float(p["account"]["cash"]), float(p["account"]["nav_tradable"])
        codes = set(sh) | set(prev_sh)
        delta = {c: sh.get(c, 0) - prev_sh.get(c, 0) for c in codes}
        delta = {c: n for c, n in delta.items() if n}
        vw = vwap(d) if delta else {}
        tv = {c: n * vw.get(c, px.get(c) or prev_px.get(c)) for c, n in delta.items()}
        gross = sum(abs(v) for v in tv.values())
        fee_all = (prev_cash - cash) - sum(tv.values())
        if not gross:
            other += fee_all                     # 沒交易的日子現金也可能變動(例如費用),分不到個股就另外記
        for c in codes:
            s = st.setdefault(c, {"code": c, "name": names.get(c, c), "shares": 0, "cost": 0.0, "realized": 0.0,
                                  "fees": 0.0, "bought": 0.0, "pnl": 0.0, "days": 0, "first": None, "exit": None,
                                  "buys": 0, "sells": 0, "close": None, "daily": {}})
            n, v = delta.get(c, 0), tv.get(c, 0.0)
            fee = fee_all * abs(v) / gross if gross else 0.0
            day_pnl = sh.get(c, 0) * px.get(c, 0) - prev_sh.get(c, 0) * prev_px.get(c, 0) - v - fee
            s["pnl"] += day_pnl
            s["daily"][d] = round(day_pnl)
            if n > 0:
                s["cost"] += v + fee
                s["bought"] += v + fee
                s["buys"] += 1
                s["first"] = s["first"] or d
                s["exit"] = None
            elif n < 0:
                avg = s["cost"] / prev_sh[c]
                s["realized"] += -v - fee - avg * -n
                s["cost"] -= avg * -n
                s["sells"] += 1
                if not sh.get(c):
                    s["exit"], s["cost"] = d, 0.0
            s["fees"] += fee
            s["shares"] = sh.get(c, 0)
            s["close"] = px.get(c, s["close"])
            if s["shares"]:
                s["days"] += 1
            if n:
                trades.append({"date": d, "code": c, "name": s["name"], "side": "買" if n > 0 else "賣", "shares": abs(n),
                               "price": round(abs(v) / abs(n), 2), "amount": round(abs(v)), "fee": round(fee)})
        days.append({"date": d, "nav": nav, "ret": nav / prev_nav - 1, "cum": nav / NAV0 - 1, "cash": cash / nav,
                     "turnover": gross / prev_nav, "fees": fee_all, "n": len(sh), "trades": len(delta)})
        prev_sh, prev_px, prev_cash, prev_nav = sh, px, cash, nav
    _cache.update(key=key, data={"stocks": st, "trades": trades, "days": days, "other": other})
    return _cache["data"]


def build(live=None):
    """統計頁要的全部資料。live 是即時儀表板的 snapshot,有的話把今天盤中的漲跌加進去。"""
    base = settled()
    days = [dict(x) for x in base["days"]]
    as_of = days[-1]["date"] if days else None
    today = {}
    if live and live.get("as_of") == as_of and live.get("session", "") > (as_of or ""):
        today = {r["code"]: r for r in live["rows"]}
    nav = (live or {}).get("nav") if today else (days[-1]["nav"] if days else NAV0)
    stocks, base_st = [], dict(base["stocks"])
    for c, q in today.items():                      # 今天才新買進的股票,平台還沒有它的結算資料
        if c not in base_st:
            base_st[c] = {"code": c, "name": q["name"], "shares": 0, "cost": 0.0, "realized": 0.0, "fees": 0.0,
                          "bought": -q["pnl"] + q["shares"] * q["price"], "pnl": 0.0, "days": 0, "first": live["session"],
                          "exit": None, "buys": 1, "sells": 0, "close": q["close"], "daily": {}}
    for s in base_st.values():
        r = {k: v for k, v in s.items() if k != "daily"}
        q = today.get(s["code"])
        price = q["price"] if q else s["close"]
        r["today"] = q["pnl"] if q else 0.0
        if q and q.get("prev_shares") is not None and q["shares"] != s["shares"]:   # 今天有委託:持股用估算成交後的
            r["shares"] = q["shares"]
            r["exit"] = r["exit"] if q["shares"] else live["session"]
        r["price"], r["value"] = price, r["shares"] * price
        r["unrealized"] = r["value"] - s["cost"] if r["shares"] and s["shares"] else 0.0
        r["pnl"] = s["pnl"] + r["today"]
        r["avg"] = s["cost"] / s["shares"] if s["shares"] and r["shares"] else None
        r["ret"] = r["pnl"] / s["bought"] if s["bought"] else 0.0
        r["weight"] = r["value"] / nav if nav else 0.0
        r["contrib"] = r["pnl"] / NAV0
        r["daily"] = s["daily"]
        stocks.append(r)
    stocks.sort(key=lambda r: -r["pnl"])

    # 基準與平台名次併進每日序列
    b = bench()
    rk = {x["as_of"]: x for x in json.loads((DATA / "rank.json").read_text(encoding="utf-8"))} if (DATA / "rank.json").exists() else {}
    for code, key in (("0050", "bench"), ("00981A", "etf")):
        c = b.get(code, {})
        pre = [v for k, v in sorted(c.items()) if k < FIRST_DAY]
        for x in days:
            x[key] = c[x["date"]] / pre[-1] - 1 if pre and x["date"] in c else None
    for x in days:
        r = rk.get(x["date"], {})
        for k in ("rank", "total", "student_rank", "student_total", "median", "top", "student_median", "student_top"):
            x[k] = r.get(k)

    if today:                                       # 盤中:把今天用即時價估的那一天接在最後
        days.append({"date": live["session"], "nav": nav, "ret": live["day"], "cum": nav / NAV0 - 1,
                     "cash": live["cash"] / nav, "turnover": 0.0, "fees": 0.0, "n": len(today), "trades": 0,
                     "bench": live.get("bench_cum"), "etf": live.get("etf_cum"), "live": True})
    navs = [NAV0] + [x["nav"] for x in days]
    peak, mdd = navs[0], 0.0
    for v in navs:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    rets = [x["ret"] for x in days]
    sd = (sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / (len(rets) - 1)) ** .5 if len(rets) > 1 else None
    held = [s for s in stocks if s["shares"]]
    summary = {
        "as_of": as_of, "days": len(days), "nav": nav, "cum": nav / NAV0 - 1,
        "realized": sum(s["realized"] for s in stocks), "unrealized": sum(s["unrealized"] for s in stocks),
        "today": sum(s["today"] for s in stocks), "fees": sum(x["fees"] for x in days), "other": base["other"],
        "mdd": mdd, "vol": sd, "win_days": sum(r > 0 for r in rets),
        "best": max(days, key=lambda x: x["ret"]) if days else None,
        "worst": min(days, key=lambda x: x["ret"]) if days else None,
        "stocks": len(stocks), "held": len(held), "winners": sum(s["pnl"] > 0 for s in stocks),
        "turnover": sum(x["turnover"] for x in days),
        "live": bool(today), "session": (live or {}).get("session"),
    }
    return {"summary": summary, "days": days, "stocks": stocks, "trades": base["trades"][::-1]}


if __name__ == "__main__":
    import sys
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    d = build()
    print(json.dumps(d["summary"], ensure_ascii=False, indent=1, default=str))
    for s in d["stocks"]:
        print(f"{s['code']} {s['name']:6} {s['shares']:>9,} 天 {s['days']} 損益 {s['pnl']/1e4:+8.1f}萬 已實現 {s['realized']/1e4:+7.1f} 報酬 {s['ret']*100:+.2f}%")
    print("check", sum(s["pnl"] for s in d["stocks"]) - d["summary"]["other"] + NAV0, d["summary"]["nav"])
