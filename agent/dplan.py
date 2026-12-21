"""產生每日繳交的 D-Plan(official/D-Plan撰寫指南_v4.3.md、D-Plan.schema_v4.3.json)。

    python -m agent.dplan inbox/資料包.json             產生 out/<trade_date>/D-Plan_<team>_<trade_date>.json
    python -m agent.dplan inbox/資料包.json --commit    同上,並把衛星股進場紀錄寫回 data/state.json
    python -m agent.dplan --check out/.../D-Plan_X.json 只做檢核(schema + 自我檢查)

流程:
  資料包(前日結算持股、淨值)+ 交易所前日收盤價(官方 OpenAPI)+ 歷史日K(Yahoo)
  → strategy.decide()(和回測同一套規則)→ 目標股數
  → 每檔寫成 decision(有異動)或 no_trade_decision(續抱)
  → 委託股數 = floor(target_weight × 前日淨值 ÷ 前日收盤價 ÷ 1000) × 1000 − 現有股數(官方演算法)
  我們先決定「要幾張」,再把 target_weight 設成 (張數 + 0.5) × 1000 × 收盤價 ÷ 淨值,
  官方公式算回來剛好是同樣的張數(小部位也能保證至少 1 張)。
"""
import hashlib
import json
import math
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import news, rules
from . import prices as P
from . import strategy as S
from . import universe
from .lib.names import code
from .paths import DATA, ROOT

TZ = timezone(timedelta(hours=8))
SCHEMA = ROOT / "official" / "D-Plan.schema_v4.3.json"
STATE = DATA / "state.json"
TWSE_DAILY = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_DAILY = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
NEWS_URL = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock"
FLOW_TOL = 0.015
NARRATE_REBALANCE_MODEL = "haiku"    # 完整調整日改寫推論用的模型(省額度,和平常日相同)       # 官方 hold 容差 2% NAV,我們只在 1.5% 內宣告 hold


def now():
    return datetime.now(TZ).replace(microsecond=0).isoformat()


def ts(d, hm="13:30:00"):
    return f"{pd.Timestamp(d).date()}T{hm}+08:00"


# ------------------------------------------------------------------ 輸入
def load_datapack(path):
    dp = json.loads(Path(path).read_text(encoding="utf-8"))
    if dp.get("doc_type") != "DataPack":
        raise ValueError(f"{path} 不是資料包(doc_type={dp.get('doc_type')})")
    if "prev_settlement" in dp.get("missing", []) or dp.get("account") is None:
        raise RuntimeError("資料包缺前一交易日結算(missing 含 prev_settlement),請等結算完成後重新下載")
    return dp


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for k in range(4):                     # 交易所 API 偶爾傳到一半斷線,重試
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            if k == 3:
                raise
            print(f"[warn] 下載失敗,重試({k + 1}/3):{type(e).__name__}", flush=True)
            time.sleep(5 * (k + 1))


def _roc(s):
    s = str(s)
    return f"{int(s[:-4]) + 1911}-{s[-4:-2]}-{s[-2:]}"


TWSE_DAY = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?date={}&response=json"
TPEX_DAY = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={}&response=json"


def _get_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for k in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            if k == 3:
                raise
            print(f"[warn] 下載失敗,重試({k + 1}/3):{type(e).__name__}", flush=True)
            time.sleep(5 * (k + 1))


def _px(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if v > 0 else None
    except ValueError:
        return None


def official_bars(day):
    """交易所某一天的日K {代號: {Open, High, Low, Close, Volume}}(證交所、櫃買中心盤後資料)。"""
    import csv
    import io
    d = pd.Timestamp(day)
    out = {}
    def add(c, o, h, l, cl, v):
        o, h, l, cl, v = _px(o), _px(h), _px(l), _px(cl), _px(v)
        if cl and v:
            out[c.strip()] = {"Open": o or cl, "High": h or cl, "Low": l or cl, "Close": cl, "Volume": v}
    try:
        for r in list(csv.reader(io.StringIO(_get_text(TWSE_DAY.format(d.strftime("%Y%m%d"))))))[1:]:
            if len(r) >= 9 and _roc(r[0]) == str(d.date()):      # 這個網址可能回傳最新一天,不是指定的日期
                add(r[1], r[5], r[6], r[7], r[8], r[3])
    except Exception as e:
        print(f"[warn] 證交所日K失敗:{type(e).__name__}")
    try:
        j = json.loads(_get_text(TPEX_DAY.format(d.strftime("%Y/%m/%d").replace("/", "%2F"))))
        for t in j.get("tables", []):
            for r in t.get("data", []):
                if len(r) >= 9:
                    add(r[0], r[4], r[5], r[6], r[2], r[8])
    except Exception as e:
        print(f"[warn] 櫃買中心日K失敗:{type(e).__name__}")
    return out


def fill_official_bars(prices, day):
    """Yahoo 偶爾整批缺某天(2026-11-04 的收盤價全是 NaN):缺的那根用交易所官方日K補上,就地修改 prices。"""
    ts = pd.Timestamp(day)
    lack = [s for s, df in prices.items() if ts not in df.index and df.index[-1] < ts]
    if not lack:
        return 0
    bars = official_bars(day)
    n = 0
    for s in lack:
        b = bars.get(s.split(".")[0])
        if b:
            prices[s] = pd.concat([prices[s], pd.DataFrame([b], index=[ts])[prices[s].columns]])
            n += 1
    print(f"[warn] Yahoo 缺 {day} 的日K {len(lack)} 檔,用交易所官方資料補上 {n} 檔", flush=True)
    return n


def official_closes(day=None):
    """交易所某一天的收盤價 {代號: (價, 日期)}。
    主要來源:證交所/櫃買中心網站的「盤後資訊」(可指定日期、收盤後就更新);
    證交所 OpenAPI 晚上常常還是前一天的資料,只當備援。"""
    import csv
    import io
    out = {}
    if day is not None:
        d = pd.Timestamp(day)
        try:
            rows = list(csv.reader(io.StringIO(_get_text(TWSE_DAY.format(d.strftime("%Y%m%d"))))))
            for r in rows[1:]:
                if len(r) >= 9 and _px(r[8]):
                    out[r[1].strip()] = (_px(r[8]), _roc(r[0]))
        except Exception as e:
            print(f"[warn] 證交所盤後資料失敗:{type(e).__name__}")
        try:
            j = json.loads(_get_text(TPEX_DAY.format(d.strftime("%Y/%m/%d").replace("/", "%2F"))))
            for t in j.get("tables", []):
                for r in t.get("data", []):
                    if len(r) >= 3 and _px(r[2]):
                        out[r[0].strip()] = (_px(r[2]), str(d.date()))
        except Exception as e:
            print(f"[warn] 櫃買中心盤後資料失敗:{type(e).__name__}")
    # 備援:OpenAPI(最新一日)
    for url, ck, pk in [(TWSE_DAILY, "Code", "ClosingPrice"), (TPEX_DAILY, "SecuritiesCompanyCode", "Close")]:
        try:
            for r in _get(url):
                c, v = r.get(ck), _px(r.get(pk))
                if v and c not in out:
                    out[c] = (v, _roc(r["Date"]))
        except Exception as e:
            print(f"[warn] OpenAPI 備援失敗:{type(e).__name__}")
    return out


def sync_entries(state, dp, vwap=None):
    """把前幾天新進主力的進場價改成實際成交價(和回測一致);訊號日收盤和成交均價可能差很多,會誤觸停損。
    state["sat"] 裡有 fill_date 的是還沒校正的;資料包結算日到了 fill_date 才查得到均價,查不到就下次再試。"""
    as_of = dp.get("as_of_date")
    todo = {s: v for s, v in state.get("sat", {}).items() if v.get("fill_date") and as_of and v["fill_date"] <= as_of}
    px = {}
    for day in {v["fill_date"] for v in todo.values()}:
        if vwap is None:
            from .rehearsal import official_vwap as vwap
        px[day] = vwap(day)
    for s, v in todo.items():
        p = px[v["fill_date"]].get(s.split(".")[0])
        if p:
            v["entry"] = float(p)
            del v["fill_date"]
        else:
            print(f"[warn] 查不到 {s} 在 {v['fill_date']} 的成交均價,進場價暫用訊號日收盤")
    return state


def code_version():
    """當天程式碼(含參數)的 sha256 前 12 碼;同時把程式碼打包留存到 archive/(資格審查要能拿出這一版)。"""
    import zipfile
    files = sorted((ROOT / "agent").rglob("*.py"))
    h = hashlib.sha256()
    for f in files:
        h.update(f.relative_to(ROOT).as_posix().encode())
        h.update(f.read_bytes())
    v = h.hexdigest()[:12]
    arc = ROOT / "archive" / f"code_{v}.zip"
    if not arc.exists():
        arc.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(arc, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f, f.relative_to(ROOT).as_posix())
    return f"sha256:{v}"


# ------------------------------------------------------------------ 換算
def target_lots(tgt, close, nav, prefer=None, cash_min=0.005):
    """目標權重 → 目標張數。有權重的至少 1 張;錢不夠時從超出目標最多的一張一張減。
    prefer:{代號: 現有張數};目標和現有只差 1 張以內就維持現有,避免為了湊整來回小額買賣。"""
    lots = {}
    for s, w in tgt.items():
        if s == rules.CASH or w <= 0:
            continue
        x = w * nav / close[s] / 1000
        n = max(1, int(x))
        if prefer and prefer.get(s) and abs(prefer[s] - x) < 1:
            n = prefer[s]
        lots[s] = n
    budget = nav * (1 - cash_min)
    while sum(n * 1000 * close[s] for s, n in lots.items()) > budget:
        s = max((x for x in lots if lots[x] > 1), key=lambda x: lots[x] * 1000 * close[x] / nav - tgt[x])
        lots[s] -= 1
    return lots


def weight_for(lots, close, nav):
    """讓官方公式 floor(w×nav/close/1000) 剛好等於 lots 的 target_weight。"""
    # 只多加 0.01 張(之前加半張,1 張就佔 0.5% 的貴股票會讓 target_weight 和實際權重差很多,抽檢會覺得不一致)
    for extra in (0.01, 0.05, 0.2, 0.5):
        w = round((lots + extra) * 1000 * close / nav, 8)
        if math.floor(w * nav / close / 1000) == lots:
            return w
    raise AssertionError((lots, close, nav))


def derive(decisions, holdings, close, nav):
    """官方演算法:目標股數 = floor(tw × nav ÷ close ÷ 1000) × 1000;委託 = 目標 − 現有。"""
    out = []
    for dc in decisions:
        t = dc["ticker"]
        target = math.floor(dc["target_weight"] * nav / close[t] / 1000) * 1000
        diff = target - holdings.get(t, 0)
        if diff:
            out.append({"ticker": t, "side": "BUY" if diff > 0 else "SELL", "shares": abs(diff),
                        "decision_ref": dc["decision_id"],
                        "derivation_detail": f"floor({dc['target_weight']}×{nav:,.0f}/{close[t]}/1000)×1000="
                                             f"{target:,};現持 {holdings.get(t, 0):,} → {'BUY' if diff > 0 else 'SELL'} "
                                             f"{abs(diff):,}"})
    return out


# ------------------------------------------------------------------ 產生
def build(dp, prices, uni, p=S.AGGRESSIVE, state=None, model=None, fetch_news=True, closes=None):
    """回傳 (D-Plan dict, 給報告/推播用的摘要)。"""
    t_start = now()
    trade_date = dp["trade_date"]
    acct = dp["account"]
    nav = float(acct["nav_tradable"])
    holdings = {h["code"]: int(h["shares"]) for h in (dp["holdings"] or []) if h["shares"] > 0}
    F = S.build(prices, uni, p.trail_ma)
    # 訊號日 = 交易日的前一個交易日(資料包 as_of_date;第一天為 null → 用日K最後一天)
    d = F.C.index[F.C.index < pd.Timestamp(trade_date)][-1]
    if dp.get("as_of_date") and pd.Timestamp(dp["as_of_date"]) != d:
        raise RuntimeError(f"日K最後一天 {d.date()} 和資料包 as_of_date {dp['as_of_date']} 不一致,資料可能還沒更新")
    sym = {r["symbol"].split(".")[0]: r["symbol"] for r in uni}
    name = {r["symbol"]: r["name"] for r in uni}
    # 官方前日收盤價:持股用資料包的 close_price,其他用交易所 OpenAPI
    closes = closes if closes is not None else official_closes(d)
    close = {}
    for c, s in sym.items():
        if c in closes and closes[c][1] == str(d.date()):
            close[s] = closes[c][0]
    for h in dp["holdings"] or []:
        if h.get("close_price"):
            close[sym.get(h["code"], h["code"])] = float(h["close_price"])
    missing_px = [s for s in sym.values() if s not in close]
    if len(missing_px) > 15:
        raise RuntimeError(f"{len(missing_px)} 檔沒有 {d.date()} 的官方收盤價(交易所資料可能還沒更新),停止產生 D-Plan")
    hold_sym = {sym[c]: n for c, n in holdings.items()}
    unknown = [c for c in holdings if c not in sym]
    if unknown:
        raise RuntimeError(f"持股 {unknown} 不在官方 150 檔")
    state = state or {"sat": {}, "history": []}
    if dp.get("as_of_date"):
        # 以平台結算為準:前一天委託若作廢或沒交,沒買到的衛星股不算持有
        state = {**state, "sat": {s: v for s, v in state.get("sat", {}).items() if code(s) in holdings}}
    # 現在的實際權重(資料包的權重,分母 nav_tradable)
    w = {s: n * close[s] / nav for s, n in hold_sym.items()}
    w[rules.CASH] = float(acct["cash"]) / nav
    # 新聞風險
    heads, detail, flagged, nusage, mops_failed = {}, {}, {}, None, []
    watch = set(state.get("sat", {})) | set(S.pick_score(F, p).loc[d].dropna().nlargest(30).index) | set(hold_sym)
    if fetch_news:
        try:
            items = news.fetch()
            heads = news.by_stock(items, watch)
            detail = news.details(items, news.mops(), watch)
            mops_failed = list(news.MOPS_FAILED)
        except Exception as e:
            print(f"[warn] 抓新聞失敗:{e}")
        flagged, nusage = news.risk_check(detail, F.names, model)
    n_mops = sum(len(v["mops"]) for v in detail.values())
    # 同一天重做(例如重新分享資料包)時,不把這天先前寫進 history 的那筆算進去
    n_days = len([h for h in state.get("history", []) if h["trade_date"] < trade_date])
    rebalance = not hold_sym or n_days % 5 == 0 or bool(set(flagged) & set(state.get("sat", {})))
    tgt, forced, new_state, info = S.decide(F, d, {"sat": state.get("sat", {})}, w, p,
                                            rebalance=rebalance, exclude=flagged)
    # 沒有官方收盤價的股票不能下單(交易所資料缺漏):從目標裡拿掉
    if tgt is not None:
        for s in [s for s in tgt if s != rules.CASH and s not in close]:
            print(f"[warn] {s} 沒有官方前日收盤價,不下單")
            tgt.pop(s)
    cur_lots = {s: n // 1000 for s, n in hold_sym.items()}
    if tgt is None:
        lots = dict(cur_lots)
    else:
        cmin = max(p.cash_min, p.cash_min_first) if not hold_sym else p.cash_min
        lots = target_lots(tgt, close, nav, prefer=cur_lots, cash_min=cmin)
    # ---------------- L0 sources
    sources, obs, infs, decs, nodecs = [], [], [], [], []
    def src(authority, url, as_of, nm, **kw):
        sources.append({"source_id": f"S{len(sources) + 1}", "authority": authority, "url": url,
                        "name": nm, "content_as_of": as_of, **kw})
        return sources[-1]["source_id"]
    fetched = now()
    s_twse = src("twse", TWSE_DAY.format(d.strftime("%Y%m%d")), ts(d), f"TWSE 盤後資訊:上市個股日收盤行情({d.date()})",
                 fetched_at=fetched)
    s_tpex = src("tpex", TPEX_DAY.format(d.strftime("%Y/%m/%d").replace("/", "%2F")), ts(d),
                 f"TPEx 盤後資訊:上櫃個股日收盤行情({d.date()})", fetched_at=fetched)
    s_yf = src("vendor", "https://finance.yahoo.com/quote/0050.TW/history",
               ts(d), f"Yahoo Finance 日K(已還原權息,150 檔 + 0050),計算股價報酬、均線與市場環境", fetched_at=fetched)
    s_dp = src("other", "https://esun-ai-challenge.tw", dp["generated_at"],
               dp.get("_note") or f"玉山 AI 競技場資料包(前日結算持股與淨值,as_of {dp.get('as_of_date')})")
    s_news = src("media", NEWS_URL, fetched, "鉅亨網台股新聞(近 3 日標題與內文,依標註股票代號篩選)",
                 fetched_at=fetched) if heads else None
    s_mops = src("mops", news.MOPS_TW, fetched, "公開資訊觀測站每日重大訊息(上市 t187ap04_L、上櫃 mopsfin_t187ap04_O)",
                 fetched_at=fetched) if n_mops else None
    s_rev = src("mops", "https://mopsov.twse.com.tw/mops/web/t21sc04_ifrs", fetched,
                "公開資訊觀測站 每月營業收入彙總表(上市/上櫃;M 月營收於 M+1 月 11 日起使用)", fetched_at=fetched)
    px_src = lambda s: s_tpex if s.endswith(".TWO") else s_twse
    # ---------------- L1 observations
    def ob(refs, statement, values, topic=None):
        o = {"obs_id": f"O{len(obs) + 1}", "source_ref": refs, "statement": statement[:500],
             "values": {k: round(float(v), 6) for k, v in values.items()}}
        if topic:
            o["topic"] = topic
        obs.append(o)
        return o["obs_id"]
    idx = prices["0050.TW"]["Close"].reindex(F.C.index).ffill().loc[:d]
    i1, ma200, hi60 = idx.iloc[-1] / idx.iloc[-2] - 1, idx.iloc[-200:].mean(), idx.iloc[-60:].max()
    o_mkt = ob([s_yf], f"0050 收 {idx.iloc[-1]:.2f}({i1:+.2%}),相對 200 日均線 {idx.iloc[-1] / ma200 - 1:+.1%},"
                       f"距 60 日高點 {idx.iloc[-1] / hi60 - 1:+.1%},近 20 日 {idx.iloc[-1] / idx.iloc[-21] - 1:+.1%}",
               {"etf0050_close": idx.iloc[-1], "etf0050_chg_pct": i1 * 100,
                "vs_ma200_pct": (idx.iloc[-1] / ma200 - 1) * 100, "vs_high60_pct": (idx.iloc[-1] / hi60 - 1) * 100,
                "chg20_pct": (idx.iloc[-1] / idx.iloc[-21] - 1) * 100}, "tw_market")
    o_sched = ob([s_dp], f"本日為 Agent 執行的第 {n_days + 1} 個交易日;依規則每 5 個交易日完整調整一次,本日"
                         + ("為完整調整日" if rebalance else "為平常日(只處理停損與單檔超標)")
                         + (";0050 未觸發修正期條件" if not info["bear"] else ";0050 已觸發修正期條件"),
                 {"run_day_index": n_days + 1, "is_rebalance_day": int(rebalance), "is_correction": int(info["bear"])}, "schedule")
    o_acct = ob([s_dp], f"前日結算可交易淨值 {nav:,.0f} 元、現金 {float(acct['cash']):,.0f} 元"
                        f"(現金比 {w[rules.CASH]:.2%})、持股 {len(hold_sym)} 檔",
                {"nav_tradable": nav, "cash": float(acct["cash"]), "cash_ratio_pct": w[rules.CASH] * 100,
                 "holdings_count": len(hold_sym)}, "account")
    # 動能排名只在「可以買的股票」裡排(排除金融股與新聞利空股),和選股時的排名一致
    sc = S.pick_score(F, p).loc[d].dropna()
    sc = sc[[s for s in sc.index if F.industry.get(s) not in p.exclude_ind and s not in flagged]]
    rank = sc.rank(ascending=False, method="first")
    C = F.C.loc[:d]
    ma50 = C.iloc[-50:].mean()
    o_news = None
    if heads or n_mops:
        o_news = ob([x for x in (s_news, s_mops) if x],
                    f"近 3 日新聞涵蓋持股與候選股 {len(heads)} 檔、重大訊息 {n_mops} 則"
                    + (f"({'、'.join(mops_failed)}重大訊息今日無法取得,未納入)" if mops_failed else "") + ";判定有重大利空:"
                    + ("、".join(f"{name.get(s, s)} {code(s)}({flagged[s][:150]})" for s in flagged) if flagged else "無"),
                    {"stocks_with_news": len(heads), "mops_count": n_mops, "flagged_count": len(flagged)}, "news")
    stock_obs = {}
    def stock_ob(s):
        if s in stock_obs:
            return stock_obs[s]
        c = C[s]
        r126 = c.iloc[-1] / c.iloc[-127] - 1 if len(c.dropna()) > 127 else float("nan")
        hi = F.C[s].loc[:d].iloc[-252:].max()
        vals = {"close": close[s], "chg20_pct": (c.iloc[-1] / c.iloc[-21] - 1) * 100,
                "vs_ma50_pct": (c.iloc[-1] / ma50[s] - 1) * 100}
        txt = f"{name.get(s, s)} {code(s)} 收 {close[s]},近 20 日 {vals['chg20_pct']:+.1f}%,相對 50 日均線 {vals['vs_ma50_pct']:+.1f}%"
        if r126 == r126:
            vals["ret126_pct"], vals["vs_high252_pct"] = r126 * 100, (c.iloc[-1] / hi - 1) * 100
            txt += f",半年報酬 {r126:+.1%},距 52 週高點 {c.iloc[-1] / hi - 1:+.1%}"
        ry, ra = F.scores.get("_rev_yoy3"), F.scores.get("_rev_accel")
        if ry is not None and pd.notna(ry.at[d, s]):
            vals["rev_yoy3_pct"] = ry.at[d, s] * 100
            txt += f";近 3 個月營收年增 {ry.at[d, s]:+.1%}"
            if pd.notna(ra.at[d, s]):
                vals["rev_accel_pt"] = ra.at[d, s] * 100
                txt += f"(較 3 個月前{'加速' if ra.at[d, s] > 0 else '放緩'} {abs(ra.at[d, s]) * 100:.1f} 個百分點)"
        if s in rank:
            vals["momentum_rank"], vals["eligible_count"] = rank[s], len(sc)
            txt += f";選股分數({S.describe(p)})排名 {int(rank[s])}/{len(sc)}(可投資的非金融股)"
        else:
            txt += ";不在選股排名內(跌破 50 日線、資料不足一年或屬金融股)"
        entry = state.get("sat", {}).get(s, {}).get("entry")
        if entry:
            vals["entry_price"], vals["vs_entry_pct"] = entry, (close[s] / entry - 1) * 100
            txt += f";進場價 {entry:.2f},相對進場價 {close[s] / entry - 1:+.1%}"
        if s in hold_sym:
            vals["shares_held"], vals["weight_pct"] = hold_sym[s], w[s] * 100
            txt += f";持有 {hold_sym[s]:,} 股(權重 {w[s]:.2%})"
        stock_obs[s] = ob([px_src(s), s_yf] + ([s_rev] if "rev_yoy3_pct" in vals else []) + ([s_dp] if s in hold_sym else []),
                          txt, vals, "stock")
        return stock_obs[s]
    # ---------------- L3 決策(先決定每檔要做什麼,再補推論)
    bear = info["bear"]
    changes = info.get("changes", {})
    sat_now = new_state["sat"]
    core = set()
    plan = []          # (s, action, lots)
    for s in sorted(set(lots) | set(hold_sym), key=lambda s: (-lots.get(s, 0) * close.get(s, 0), s)):
        cur, new = cur_lots.get(s, 0), lots.get(s, 0)
        if cur == new:
            plan.append((s, None, new))
        elif cur == 0:
            plan.append((s, "BUY", new))
        elif new == 0:
            plan.append((s, "SELL_ALL", 0))
        else:
            plan.append((s, "ADD" if new > cur else "TRIM", new))
    if len(obs) + len(plan) > 100 or len(plan) > 60:
        raise RuntimeError(f"檔數太多({len(plan)}),超過 D-Plan 上限")
    left_days = 5 - n_days % 5
    # 平常日的停損:賣出款會讓現金超過上限,rules.fix 會按比例買回現有持股、不足 20 檔時補進小部位
    stopped = [s for s, y in changes.items() if str(y).startswith("停損")]
    stop_names = "、".join(name.get(s, s) for s in stopped)
    buyback = (f"今日{stop_names}停損賣出後現金會超過上限,依規則把多的現金按比例買回現有持股"
               if stopped and not rebalance else "")
    def role(s):
        if s in sat_now:
            return "sat"
        return "fill" if lots.get(s, 0) and s not in sat_now else "exit"
    for s, action, new in plan:
        o = stock_ob(s)
        refs = [o, o_mkt] + ([o_news] if o_news and s in flagged else [])
        r = role(s)
        cv = obs[int(o[1:]) - 1]["values"]
        why = changes.get(s, "")
        nw = weight_for(new, close[s], nav) if new else 0.0        # 和 decision 的 target_weight 一致
        if s in flagged:
            logic = (f"新聞風險檢查判定 {name.get(s, s)} 有重大利空({flagged[s][:150]}),依本 ETF 規則「新聞出現重大利空的股票"
                     f"不買、已持有的出場」→ {'出清' if action == 'SELL_ALL' else '不新買進'}")
        elif r == "sat" and str(why).startswith("新進:合格股不足"):
            # strategy.target 第 4 步:動能合格股不足 n_sat 檔時,空出的主力名額不留現金(現金上限 25%),
            # 依市值由大到小暫放大型股,下次調整日再換成動能股
            was = (f"原為權重 {cv.get('weight_pct', 0):.2f}% 的補足小部位;" if lots.get(s, 0) and action == "ADD" else "")
            logic = (f"{name.get(s, s)} 不在選股排名內(今日動能合格股只有 {len(rank)} 檔,不足主力 {p.n_sat} 個名額);{was}"
                     f"依本 ETF 規則,完整調整日主力名額若合格股不足,空出的名額不留現金(現金上限 25%),"
                     f"改依市值由大到小暫放大型股,"
                     + (f"修正期主力合計約 {p.sat_w_bear:.0%}、各檔等權重," if bear else "主力各檔等權重,")
                     + f"下次調整日再依動能排名重新挑選;一樣適用 {-p.stop:.0%} 停損"
                     + (f";目前權重 {cv.get('weight_pct', 0):.2f}%,依官方公式取整後張數不變 → 維持部位" if action is None
                        else f" → {'新建倉' if action == 'BUY' else '調整至'}約 {nw:.1%}"))
        elif r == "fill" and rebalance and s in state.get("sat", {}):
            # 原本是主力(含合格股不足時暫放的大型股),本次調整日出場條件成立、也沒再拿到主力名額,降為補足小部位
            logic = (f"{name.get(s, s)} 原為主力持股(權重 {cv.get('weight_pct', 0):.2f}%),本次完整調整日檢查出場條件:"
                     f"{why or '已不在主力名單內'};主力 {p.n_sat} 個名額依規則重新分配(先給動能合格股,"
                     f"今日合格股 {len(rank)} 檔,其餘名額依市值由大到小暫放大型股),{name.get(s, s)} 未再取得主力名額;"
                     f"依本 ETF 規則改以小部位(約 {nw:.2%})補足持股至 20 檔,不承擔主要報酬來源"
                     + (f" → 減碼至約 {nw:.2%}" if action else " → 維持部位"))
        elif r == "sat" and action == "BUY":
            logic = (f"{name.get(s, s)} 選股分數排名第 {int(rank.get(s, 0))} 名({S.describe(p)}的綜合排名),"
                     f"收盤在 50 日均線之上,屬非金融股,符合本 ETF「持有選股分數前 {p.n_sat} 名」的進場條件 → 新建倉約 {nw:.1%}")
        elif r == "sat" and not rebalance:
            # 平常日只檢查停損與上限;排名、均線留到調整日(照實寫出目前的排名與均線,不宣稱符合)
            rk = f"選股分數排名第 {int(rank[s])} 名" if s in rank else "目前不在選股排名內"
            gain = close[s] / sat_now[s]["entry"] - 1 if sat_now[s].get("entry") else None
            logic = (f"今日非調整日(本 ETF 每 5 個交易日完整調整一次,{left_days} 個交易日後),依規則平常日只檢查 "
                     f"{-p.stop:.0%} 停損與單檔上限;{name.get(s, s)} 為主力持股(權重 {cv.get('weight_pct', 0):.2f}%,非補足小部位),"
                     + (f"相對進場價 {gain:+.1%}、" if gain is not None else "")
                     + f"未觸及停損,權重未超標;目前{rk}、相對 {p.trail_ma} 日均線 {cv.get('vs_ma50_pct', 0):+.1f}%,"
                     f"排名與均線出場條件於下次調整日重新檢查"
                     + (f";{why}" if why else "") + (f";{buyback}" if buyback and action == "ADD" else "")
                     + (f" → 調整至約 {nw:.1%}" if action else " → 維持部位"))
        elif r == "sat":
            # 調整日:主力名單內的持股一律調回等權重(低於目標加碼、因上漲超過目標減碼),不是因為修正期再降持股
            cw = cv.get("weight_pct", 0)
            eq = (f";完整調整日依規則把主力各檔調回等權重約 {nw:.1%}"
                  + (f"(修正期主力合計約 {p.sat_w_bear:.0%})" if bear else "")
                  + f",目前權重 {cw:.2f}%" + ("低於目標 → 加碼" if action == "ADD" else "高於目標 → 減碼" if action == "TRIM" else "")
                  if action in ("ADD", "TRIM") else "")
            logic = (f"{name.get(s, s)} 選股分數排名第 {int(rank.get(s, 0)) if s in rank else '—'} 名,仍在前 {p.sat_keep_rank} 名內、"
                     f"收盤高於 {p.trail_ma} 日均線、未觸及 {-p.stop:.0%} 停損,符合續抱條件"
                     + (f";{why}" if why else "") + eq + (f" → 調整至約 {nw:.1%}" if action else " → 維持部位"))
        elif r == "fill":
            rk = f"選股分數排名第 {int(rank[s])} 名" if s in rank else "目前不在選股排名內"
            # 平常日排名會變動,補足檔可能暫時排進前 n_sat 名;主力名單只在調整日更新
            if s in rank and rank[s] <= p.n_sat and not rebalance:
                pos = f"雖已排進前 {p.n_sat} 名,但主力名單只在調整日更新,目前仍是補足部位"
            elif s in rank and rank[s] <= p.n_sat:
                # 排名仍在前 sat_keep_rank 名內的舊主力續留,佔掉名額;剩下的名額給排名更前的新進股
                pos = (f"雖排進前 {p.n_sat} 名,但主力 {p.n_sat} 個名額已由排名仍在前 {p.sat_keep_rank} 名內續留的持股"
                       f"與排名更前的新進股填滿,未取得主力名額")
            else:
                pos = f"不屬主力前 {p.n_sat} 名"
            if s == rules.TSMC:
                # strategy._core 把台積電放在核心(本版權重 0),所以不會被挑進主力,也不會暫放進空出的主力名額
                pos += ";依公開說明書,本 ETF 不以台積電作為主力持股(維持 Active Share),合格股不足時暫放的大型股也不含台積電"
            because = ""
            if buyback and action == "BUY":
                because = f"今日{stop_names}停損賣出後持股不足 20 檔;"
            elif buyback and action == "ADD":
                because = f"{buyback},小部位一併放大;"
            elif buyback and action is None:
                because = (f"{buyback},但此檔目前只有 {lots.get(s, 0):,} 張,按比例放大後依官方公式取整仍是原張數,"
                           f"所以不加碼;")
            # fill_order:先照動能排名挑,排名內的不夠才依市值由大到小補(照實寫出這檔是哪一種)
            how = ("動能排名內的合格股不足,依規則改依市值由大到小補足" if s not in rank
                   else "依動能排名挑選")
            logic = (f"{name.get(s, s)} {rk},{pos};{because}依本 ETF 規則以小部位(約 {nw:.2%})補足持股至 20 檔"
                     f"(比賽下限),不承擔主要報酬來源,不適用主力的排名與均線出場條件,"
                     + (f"本次調整日重新挑選補足部位:{how}" if rebalance
                        else f"於下次調整日({left_days} 個交易日後)重新挑選")
                     + (f" → 調整至約 {nw:.2%}" if action else " → 維持部位"))
        elif s in stopped:
            logic = (f"{name.get(s, s)} 進場價 {cv['entry_price']:.2f}、收盤 {close[s]},相對進場價 {cv['vs_entry_pct']:+.1f}%,"
                     f"已達本 ETF {-p.stop:.0%} 停損;停損每天檢查,平常日也執行 → 出清")
        elif rebalance and not why and s not in state.get("sat", {}):
            # 原本是補足小部位:不適用主力的出場條件,只是調整日重新挑選時沒有再入選
            logic = (f"{name.get(s, s)} 原為補足 20 檔的小部位(權重 {cv.get('weight_pct', 0):.2f}%),不適用主力的排名與均線出場條件;"
                     f"本次完整調整日重新挑選補足部位(先依動能排名、不足再依市值),{name.get(s, s)} 未再入選 → 出清")
        else:
            logic = (f"{name.get(s, s)} 觸發出場條件:{why or '已不在動能名單與補足名單內'};"
                     f"依本 ETF 規則(跌破 {p.trail_ma} 日線、排名掉出前 {p.sat_keep_rank} 或跌 {-p.stop:.0%} 停損即出場)→ 出清")
        counter = None
        if r == "sat" and cv.get("chg20_pct", 0) > 25:
            counter = f"近 20 日已上漲 {cv['chg20_pct']:.1f}%,短線波動風險偏高;以 {p.stop:.0%} 停損與 50 日線出場控管"
        elif r == "exit" and cv.get("ret126_pct", 0) > 30:
            counter = f"半年報酬仍有 {cv['ret126_pct']:.1f}%,出場後若反彈將錯過;依紀律執行"
        if bear and r == "sat" and rebalance:
            counter = (counter + ";" if counter else "") + "市場處於修正期,衛星部位已依規則降低"
        infs.append({"inf_id": f"I{len(infs) + 1}", "premise_refs": refs, "logic": logic[:1000],
                     "conclusion": {"BUY": "新建倉", "ADD": "加碼", "TRIM": "減碼", "SELL_ALL": "出清", None: "續抱"}[action]
                                   + f" {code(s)}", "counter_evidence": counter})
        iid = infs[-1]["inf_id"]
        if action is None:
            if s in hold_sym:
                nodecs.append({"ticker": code(s), "reason_refs": [iid], "reason": logic[:300]})
            continue
        tw = 0.0 if action == "SELL_ALL" else weight_for(new, close[s], nav)
        decs.append({"decision_id": f"D{len(decs) + 1}", "ticker": code(s), "action": action, "target_weight": tw,
                     "inference_refs": [iid],
                     "risk_check": (f"依官方公式取整後為 {new:,} 張、實際約 {new * 1000 * close[s] / nav:.2%},"
                                    f"≤ 個股上限 10%" if action != "SELL_ALL" else "出清後不再持有")[:300]})
    hold_code = {code(s): n for s, n in hold_sym.items()}
    close_code = {code(s): v for s, v in close.items()}
    orders = derive(decs, hold_code, close_code, nav)
    # ---------------- L2M market_view(依委託後的實際數字宣告)
    buy = sum(o["shares"] * close_code[o["ticker"]] for o in orders if o["side"] == "BUY")
    sell = sum(o["shares"] * close_code[o["ticker"]] for o in orders if o["side"] == "SELL")
    fee = buy * rules_fee_buy() + sell * rules_fee_sell()
    cash_after = float(acct["cash"]) - buy + sell - fee
    cash_ratio = cash_after / nav
    flow = (buy - sell) / nav
    intent = "hold" if abs(flow) <= FLOW_TOL else ("increase" if flow > 0 else "reduce")
    lo, hi = max(0.0, round(cash_ratio - 0.02, 4)), min(0.25, round(cash_ratio + 0.02, 4))
    regime = "risk_off" if bear else ("neutral" if i1 <= -0.02 else "risk_on")
    stance = "defensive" if bear else "aggressive"
    mv_logic = (f"0050 相對 200 日均線 {idx.iloc[-1] / ma200 - 1:+.1%}、距 60 日高點 {idx.iloc[-1] / hi60 - 1:+.1%}(O1)。"
                + ("已觸發本 ETF 的修正期條件(跌破 200 日線或距 60 日高點跌逾 10%)," if bear else "未觸發修正期條件,")
                + ((f"修正期動能持股合計上限約 {p.sat_w_bear:.0%},其餘保留現金"
                    + (f"(前日現金比 {float(acct['cash']) / nav:.2%},本次{'再降低持股' if flow < -FLOW_TOL else '維持同一持股水準'};"
                       f"主力各檔調回等權重,出場股的資金換到新進主力)。")
                    if bear else
                    f"維持動能持股合計約 {p.sat_w:.0%} 的積極配置。") + "今日為每 5 個交易日一次的完整調整日。"
                   if rebalance else "持股比例只在完整調整日調整。今日非調整日,不因此加減碼,只處理停損與超標。"
                   + (f"{buyback},不足 20 檔的部分補進小部位。" if buyback else ""))
                + f"委託後預估現金比 {cash_ratio:.2%}、淨買超 {flow:+.2%} NAV。")
    mv_counter = None
    if not bear and i1 <= -0.02:
        mv_counter = f"0050 前日下跌 {i1:.2%},短線波動加大;本 ETF 依規則不因單日波動改變配置"
    elif bear and idx.iloc[-1] / idx.iloc[-21] - 1 > 0.05:
        mv_counter = "修正期中但近 20 日已反彈超過 5%,若站回 200 日線將恢復積極配置"
    market_view = {"basis_refs": [o_mkt, o_acct, o_sched], "logic": mv_logic[:1000], "regime": regime, "stance": stance,
                   "posture": {"net_exposure_intent": intent, "target_cash_pct_range": [lo, hi]},
                   "counter_evidence": mv_counter}
    plan_doc = {
        "schema_version": "4.3", "doc_type": "D-Plan", "team_id": dp["team_id"], "trade_date": trade_date,
        "sources": sources, "observations": obs, "market_view": market_view, "inferences": infs,
        "decisions": decs, "no_trade_decisions": nodecs, "orders": orders,
    }
    # LLM 改寫推論文字(只改文字;數字有編造就退回程式版本)
    # 完整調整日(換股理由最多、最可能被抽檢)用 Sonnet 寫,平常日用 Haiku
    from . import narrate, review
    nmodel = (NARRATE_REBALANCE_MODEL if rebalance else model) if model else None
    wusage = narrate.rewrite(plan_doc, nmodel) if nmodel else None
    # 送出前自我審查(只產生警告)
    issues, rusage = review.review(plan_doc, model) if model else ([], None)
    calls = [u for u in (nusage, wusage, rusage) if u]
    models = list(dict.fromkeys(u["model"] for u in calls))
    meta = {"model_provider": "anthropic" if calls else "other",
            "model_version": " + ".join(models)[:60] if calls else "rule-engine (no LLM call today)",
            "run_started_at": t_start, "run_completed_at": now(), "code_version": code_version()}
    if calls:
        meta["tool_use_count"] = len(calls)
        meta["input_tokens"] = sum(u["input_tokens"] for u in calls)
        meta["output_tokens"] = sum(u["output_tokens"] for u in calls)
    plan_doc["agent_metadata"] = meta
    summary = {"trade_date": trade_date, "as_of": str(d.date()), "nav": nav, "orders": len(orders),
               "holdings_after": sum(1 for v in lots.values() if v > 0), "cash_after": cash_ratio,
               "flow": flow, "bear": bear, "rebalance": rebalance, "flagged": flagged, "changes": changes,
               "missing_px": missing_px, "new_state": new_state, "lots": lots, "close": close,
               "review": issues, "llm_usd": round(sum(u["usd"] for u in calls), 5),
               "headlines": {s: h[:5] for s, h in heads.items() if lots.get(s)},
               "n_mops": n_mops, "mops_failed": mops_failed, "team_id": dp["team_id"], "datapack_as_of": dp.get("as_of_date")}
    return plan_doc, summary


def rules_fee_buy():
    return 0.001425


def rules_fee_sell():
    return 0.001425 + 0.003


# ------------------------------------------------------------------ 檢核
def check(doc, dp=None):
    """回傳 (錯誤 list, 警告 list)。錯誤 = 官方會退件或會違規;警告 = 建議看一下。"""
    import jsonschema
    errs, warns = [], []
    if SCHEMA.exists():
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        for e in jsonschema.Draft202012Validator(schema).iter_errors(doc):
            errs.append(f"schema:{'/'.join(map(str, e.path))} {e.message}")
    else:   # 官方 schema 屬主辦單位,公開版不附
        warns.append(f"找不到 {SCHEMA.name},略過 schema 檢核")
    if errs:
        return errs, warns
    ids = {k: [x[f] for x in doc[k]] for k, f in
           [("sources", "source_id"), ("observations", "obs_id"), ("inferences", "inf_id"), ("decisions", "decision_id")]}
    for k, pre in [("sources", "S"), ("observations", "O"), ("inferences", "I"), ("decisions", "D")]:
        if ids[k] != [f"{pre}{i + 1}" for i in range(len(ids[k]))]:
            errs.append(f"{k} 編號必須從 1 連續遞增:{ids[k]}")
    S_, O_, I_, D_ = (set(ids[k]) for k in ("sources", "observations", "inferences", "decisions"))
    for o in doc["observations"]:
        errs += [f"{o['obs_id']} 引用不存在的 {r}" for r in o["source_ref"] if r not in S_]
    errs += [f"market_view 引用不存在的 {r}" for r in doc["market_view"]["basis_refs"] if r not in O_]
    for i in doc["inferences"]:
        errs += [f"{i['inf_id']} 引用不存在的 {r}" for r in i["premise_refs"] if r not in O_]
    for d in doc["decisions"]:
        errs += [f"{d['decision_id']} 引用不存在的 {r}" for r in d["inference_refs"] if r not in I_]
    for n in doc["no_trade_decisions"]:
        errs += [f"續抱 {n['ticker']} 引用不存在的 {r}" for r in n["reason_refs"] if r not in I_]
    for o in doc["orders"]:
        if o["decision_ref"] not in D_:
            errs.append(f"委託 {o['ticker']} 引用不存在的 {o['decision_ref']}")
    dt = [d["ticker"] for d in doc["decisions"]]
    nt = [n["ticker"] for n in doc["no_trade_decisions"]]
    if len(set(dt)) != len(dt) or len(set(nt)) != len(nt) or set(dt) & set(nt):
        errs.append("同一檔股票在 decisions / no_trade_decisions 重複出現")
    if dp is not None:
        if doc["team_id"] != dp["team_id"] or doc["trade_date"] != dp["trade_date"]:
            errs.append("team_id / trade_date 和資料包不一致")
        held = {h["code"]: int(h["shares"]) for h in dp["holdings"] or [] if h["shares"] > 0}
        miss = set(held) - set(dt) - set(nt)
        if miss:
            errs.append(f"昨日持股沒有交代(decisions 或 no_trade_decisions 都沒有):{sorted(miss)}")
        for d in doc["decisions"]:
            a, cur = d["action"], held.get(d["ticker"], 0)
            if (a == "BUY") != (cur == 0) or (a == "SELL_ALL" and d["target_weight"] != 0):
                errs.append(f"{d['decision_id']} action={a} 和現有持股 {cur} 不符")
        for o in doc["orders"]:
            if o["side"] == "SELL" and o["shares"] > held.get(o["ticker"], 0):
                errs.append(f"{o['ticker']} 賣出 {o['shares']} 股超過持股 {held.get(o['ticker'], 0)}")
    return errs, warns


def post_trade_check(doc, dp, close, uni_codes):
    """用前日收盤價估算委託後的持股,檢查比賽規則。close:{代號: 價}。"""
    nav = float(dp["account"]["nav_tradable"])
    held = {h["code"]: int(h["shares"]) for h in dp["holdings"] or [] if h["shares"] > 0}
    cash = float(dp["account"]["cash"])
    for o in doc["orders"]:
        n = o["shares"] if o["side"] == "BUY" else -o["shares"]
        held[o["ticker"]] = held.get(o["ticker"], 0) + n
        cash -= n * close[o["ticker"]] * (1 + (rules_fee_buy() if n > 0 else -rules_fee_sell()))
    w = {c + (".TW" if c + ".TW" in uni_codes else ".TWO"): n * close[c] / nav for c, n in held.items() if n > 0}
    w[rules.CASH] = cash / nav
    w = {k: v / sum(w.values()) for k, v in w.items()}
    errs = rules.check(w, uni_codes)
    lo, hi = doc["market_view"]["posture"]["target_cash_pct_range"]
    if not lo - 1e-9 <= w[rules.CASH] <= hi + 1e-9:
        errs.append(f"委託後現金比 {w[rules.CASH]:.2%} 不在宣告區間 [{lo}, {hi}]")
    buy = sum(o["shares"] * close[o["ticker"]] for o in doc["orders"] if o["side"] == "BUY")
    sell = sum(o["shares"] * close[o["ticker"]] for o in doc["orders"] if o["side"] == "SELL")
    flow, intent = (buy - sell) / nav, doc["market_view"]["posture"]["net_exposure_intent"]
    if (intent == "increase" and flow <= 0) or (intent == "reduce" and flow >= 0) or (intent == "hold" and abs(flow) > 0.02):
        errs.append(f"淨曝險宣告 {intent} 和委託淨流向 {flow:+.2%} 不一致")
    if w[rules.CASH] < 0.01:
        errs.append(f"委託後現金比 {w[rules.CASH]:.2%} 太低,當日均價高於前日收盤時可能變負數")
    return errs, w


TEAM_FILE = DATA / "team.json"
FIRST_DAY = "2026-10-27"          # 10/26 光復節補假


def team_id():
    if TEAM_FILE.exists():
        return json.loads(TEAM_FILE.read_text(encoding="utf-8"))["team_id"]
    raise RuntimeError("還沒設定隊伍編號:python -m agent.dplan --set-team TEAM_XXXXX")


def synth_day1(team, trade_date=FIRST_DAY):
    """第一個交易日的資料包是已知的(規格書 3.2(a):全現金 10 億、0 檔),可以提前產生 D-Plan。"""
    return {"schema_version": "3.0", "doc_type": "DataPack", "team_id": team, "trade_date": trade_date,
            "as_of_date": None, "generated_at": now(), "missing": [],
            "prev_day_orders": {"outcome": "none", "void_reasons": [], "excluded_codes": []},
            "account": {"cash": 1e9, "cash_ratio_tradable": 1.0, "nav_tradable": 1e9, "aum": 1e9,
                        "receivable_cash": 0.0, "holdings_count": 0},
            "holdings": [], "compliance": {"violations": 0, "notices": 0, "incidents": []},
            "_note": "Agent 依規格書 3.2(a) 推定的第一天資料包(非平台下載)"}


def day1(team=None, trade_date=FIRST_DAY, no_fetch=False):
    """提前產生第一天的 D-Plan。回傳 (檔案, 摘要)。推定的資料包存在 inbox/,檔名註明「推定」。"""
    team = team or team_id()
    dp = synth_day1(team, trade_date)
    (ROOT / "inbox").mkdir(exist_ok=True)
    f = ROOT / "inbox" / f"DataPack_{team}_{trade_date}_推定.json"
    f.write_text(json.dumps(dp, ensure_ascii=False, indent=1), encoding="utf-8")
    return main([str(f), "--commit"] + (["--no-fetch"] if no_fetch else []))


def find_datapack(dirs=None, after=None):
    """在 inbox/ 和「下載」資料夾找最新的資料包(doc_type = DataPack)。after:只要 trade_date 晚於這天的。"""
    dirs = dirs or [ROOT / "inbox", Path.home() / "Downloads"]
    best = None
    for dd in dirs:
        if not dd.exists():
            continue
        for f in sorted(dd.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:40]:
            try:
                j = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if j.get("_note"):                       # Agent 自己推定的第一天資料包,不當作平台下載的
                continue
            if j.get("doc_type") == "DataPack" and (after is None or j.get("trade_date", "") > after):
                if best is None or (j["trade_date"], j.get("generated_at", "")) > (best[1]["trade_date"], best[1].get("generated_at", "")):
                    best = (f, j)
    if best and best[0].parent != ROOT / "inbox":           # 複製一份到 inbox/ 留存
        (ROOT / "inbox").mkdir(exist_ok=True)
        dst = ROOT / "inbox" / f"DataPack_{best[1]['team_id']}_{best[1]['trade_date']}.json"
        dst.write_bytes(best[0].read_bytes())
        return dst
    return best[0] if best else None


def main(argv=None):
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "--set-team":
        TEAM_FILE.write_text(json.dumps({"team_id": args[1]}), encoding="utf-8")
        print(f"隊伍編號設為 {args[1]}")
        return
    if args and args[0] == "--day1":
        return day1(args[1] if len(args) > 1 and not args[1].startswith("--") else None, no_fetch="--no-fetch" in args)
    if not args or args[0].startswith("--") and args[0] != "--check":
        f = find_datapack()
        if f is None:
            raise SystemExit("找不到資料包:請到玉山 AI 競技場「文件繳交」頁下載資料包(存到「下載」資料夾或 inbox/)")
        print(f"使用資料包:{f}")
        args = [str(f)] + args
    if "--check" in args:
        doc = json.loads(Path(args[args.index("--check") + 1]).read_text(encoding="utf-8"))
        errs, _ = check(doc)
        print("檢核通過" if not errs else "\n".join(errs))
        return
    dp = load_datapack(args[0])
    model = args[args.index("--llm") + 1] if "--llm" in args else None
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"sat": {}, "history": []}
    # 同一天重做:從這天第一次產生「之前」的主力名單算起,否則上次判定停損的股票會被當成補足部位
    if state.get("before", {}).get("trade_date") == dp["trade_date"]:
        state["sat"] = state["before"]["sat"]
    sync_entries(state, dp)
    if "--no-fetch" not in args:
        P.main()
        try:
            from . import altdata
            altdata.revenue()                     # 月營收(最近兩個月每次重抓)
        except Exception as e:
            print(f"[warn] 月營收更新失敗,用上次的資料:{e}")
    prices, uni = P.load(), universe.load()
    if dp.get("as_of_date") and fill_official_bars(prices, dp["as_of_date"]):
        pd.to_pickle(prices, P.FILE)              # 之後的靜態報表等也要讀到補上的日K
    doc, sm = build(dp, prices, uni, S.AGGRESSIVE, state, model, fetch_news="--no-news" not in args)
    errs, _ = check(doc, dp)
    perrs, w = post_trade_check(doc, dp, {code(s): v for s, v in sm["close"].items()}, {r["symbol"] for r in uni})
    # 主動投資比率:委託後前 15 大 vs 30 檔主動型 ETF 前 15 大(競賽辦法六(十三))
    from . import activeshare
    try:
        aerrs, awarns, worst = activeshare.check({code(s): v for s, v in w.items() if s != rules.CASH})
    except Exception as e:
        aerrs, awarns, worst = [], [f"Active Share 檢查失敗:{type(e).__name__}"], (None, None)
    perrs += aerrs
    for x in awarns:
        print(f"[warn] {x}")
    if worst[0]:
        print(f"Active Share 最低:和 {worst[0]} {worst[1]:.1%}(下限 15%)")
    sm["active_share_min"] = worst
    out = ROOT / "out" / dp["trade_date"]
    out.mkdir(parents=True, exist_ok=True)
    f = out / f"D-Plan_{dp['team_id']}_{dp['trade_date']}.json"
    f.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"交易日 {sm['trade_date']}(訊號日 {sm['as_of']}):{'完整調整日' if sm['rebalance'] else '平常日'}"
          f"{'、修正期' if sm['bear'] else ''};委託 {sm['orders']} 筆,委託後 {sm['holdings_after']} 檔、"
          f"預估現金 {sm['cash_after']:.2%}、淨買超 {sm['flow']:+.2%}")
    if sm["missing_px"]:
        print(f"[warn] 沒有官方前日收盤價:{sm['missing_px']}")
    if errs or perrs:
        f.rename(f.with_name(f.stem + "_檢核未通過_不要上傳.json"))
        print("❌ 檢核沒過,不要上傳:\n  " + "\n  ".join(errs + perrs))
        raise RuntimeError("D-Plan 檢核沒過:" + ";".join(errs + perrs)[:300])
    print(f"✓ 檢核通過 → {f}")
    for i in sm.get("review", []):
        print(f"[審查 {i.get('severity', '?')}] {i.get('where', '')}:{i['problem']}")
    if sm.get("llm_usd"):
        print(f"今天 LLM 花費 ${sm['llm_usd']}")
    # 當天摘要(儀表板用)+ 更新儀表板
    keep = ("trade_date", "as_of", "nav", "orders", "holdings_after", "cash_after", "flow", "bear", "rebalance",
            "flagged", "changes", "review", "llm_usd", "headlines", "n_mops", "mops_failed", "team_id", "datapack_as_of", "lots", "close")
    run = {k: sm[k] for k in keep if k in sm}
    run.update({"file": f.name, "generated_at": now(), "sat": sm["new_state"]["sat"],
                "active_share_min": list(sm.get("active_share_min") or [])})
    (out / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if "--commit" in args:
        if state.get("history") and state["history"][-1]["trade_date"] == dp["trade_date"]:
            state["history"].pop()
        state["before"] = {"trade_date": dp["trade_date"], "sat": state.get("sat", {})}
        for s, v in sm["new_state"]["sat"].items():
            if s not in state["before"]["sat"]:
                v["fill_date"] = dp["trade_date"]         # 成交後的下一次用實際均價校正(sync_entries)
        state["sat"] = sm["new_state"]["sat"]
        state.setdefault("history", []).append({"trade_date": dp["trade_date"], "nav": sm["nav"],
                                                "orders": sm["orders"], "file": f.name})
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已寫回 {STATE}")
    try:
        from . import dashboard
        dashboard.build()
    except Exception as e:
        print(f"[warn] 儀表板更新失敗(不影響繳交):{type(e).__name__}: {e}")
    return f, sm


if __name__ == "__main__":
    main()
