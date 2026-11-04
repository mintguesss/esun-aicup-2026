"""新聞與重大訊息風險檢查:讓 LLM 判斷持股/候選股有沒有重大利空。

資料:
  - 鉅亨網台股新聞(每則標有相關股票代號,附全文;取最近 3 天)
  - 公開資訊觀測站「每日重大訊息」(上市:證交所 OpenAPI t187ap04_L;上櫃:櫃買 OpenAPI mopsfin_t187ap04_O)
用途:
  - 只當「排除名單」:有重大利空的股票,衛星不新買、已持有的出場。不會因為好消息加碼。
  - 新聞沒有歷史資料可以回測,所以只做風險過濾,不當選股訊號。
  - 沒有 API 金鑰、超過花費上限或 LLM 失敗:回傳空名單(照原規則跑)。

用法: python -m agent.news            印出最近新聞與重大訊息對應到的股票
"""
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request

URL = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit=30&page={}"
MOPS_TW = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
MOPS_OT = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"
MOPS_WEB = "https://mopsov.twse.com.tw/mops/web/ajax_t05st02"
MOPS_FAILED = []        # 最近一次 mops() 沒抓到的來源(上市/上櫃),D-Plan 要照實寫出

SYSTEM = """你是投資組合的風險檢查員。輸入是幾檔台股最近幾天的新聞(標題與內文摘錄)和公開資訊觀測站的重大訊息。
只找「重大利空」:掏空/舞弊/檢調搜索、財報大幅虧損或大幅下修財測、主要客戶流失、停工/重大事故、被處置或可能下市、
重大訴訟敗訴、大股東大量拋售、會計師出具保留意見、跳票或債務違約。
一般的股價下跌、法人賣超、分析師看法分歧、目標價小幅調整、產業雜音、例行公告(董事會、股東會、法說會、取得資產)都不算。
reason 要寫出依據的是哪一則新聞或公告(一句話)。
只輸出 JSON,格式:{"flagged": [{"code": "2330", "reason": "一句話"}]};沒有就輸出 {"flagged": []}。"""


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for k in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            if k == 2:
                raise
            time.sleep(3)


def _clean(s, n):
    s = re.sub(r"<[^>]+>", "", html.unescape(s or ""))
    return re.sub(r"\s+", " ", s).strip()[:n]


def fetch(pages=4, days=3):
    """鉅亨網新聞:回傳 [{time, title, text, codes, id}],最近 days 天。"""
    out, cutoff = [], time.time() - days * 86400
    for pg in range(1, pages + 1):
        items = _get(URL.format(pg))["items"]["data"]
        for x in items:
            if x["publishAt"] < cutoff:
                return out
            codes = [m.get("code") for m in (x.get("market") or []) if m.get("code")]
            # 大盤回顧、盤中速報會標一堆股票,和個股無關,跳過
            if len(codes) > 3 or x["title"].startswith("盤中速報") or "台股盤後" in x["title"]:
                continue
            out.append({"time": time.strftime("%m-%d %H:%M", time.localtime(x["publishAt"])), "id": x.get("newsId"),
                        "title": x["title"], "text": _clean(x.get("content") or x.get("summary"), 300), "codes": codes})
        time.sleep(0.5)
    return out


def _roc(s):
    s = str(s)
    return f"{int(s[:-4]) + 1911}-{s[-4:-2]}-{s[-2:]}" if len(s) >= 7 else s


def mops_web(typek="sii", days=2):
    """公開資訊觀測站網頁版的重大訊息(今天和昨天;sii 上市、otc 上櫃),格式和 mops() 相同。"""
    from datetime import date, timedelta
    out = []
    # 每一列的欄位名稱帶列號:第 i 列是 h{i}1 代號、h{i}2 日期、h{i}4 主旨、h{i}8 說明
    row = re.compile(r"name='h(?P<i>\d+)1' value='([^']*)'.*?name='h(?P=i)2' value='(\d{8})'.*?"
                     r"name='h(?P=i)4' value='([^']*)'.*?name='h(?P=i)8' value='([^']*)'", re.S)
    for k in range(days):
        d = date.today() - timedelta(days=k)
        body = urllib.parse.urlencode({"encodeURIComponent": 1, "step": 1, "step00": 0, "firstin": 1, "off": 1, "TYPEK": typek,
                                       "year": d.year - 1911, "month": f"{d.month:02d}", "day": f"{d.day:02d}"}).encode()
        req = urllib.request.Request(MOPS_WEB, body, {"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            page = r.read().decode("utf-8", "replace")
        for _, c, day, subj, text in row.findall(page):
            out.append({"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "code": c.strip(), "subject": _clean(subj, 120), "text": _clean(text, 200)})
        time.sleep(1)
    if not out:
        raise ValueError("網頁版沒有解析到任何重大訊息")
    return out


def mops():
    """公開資訊觀測站每日重大訊息(上市 + 上櫃):[{date, code, subject, text}],最新的在前。
    OpenAPI 會落後一天,所以一律併入網頁版的最新訊息;某市場兩邊都抓不到才記進 MOPS_FAILED。"""
    out = []
    MOPS_FAILED.clear()
    for url, ck, typek, label in [(MOPS_TW, "公司代號", "sii", "上市"), (MOPS_OT, "SecuritiesCompanyCode", "otc", "上櫃")]:
        api_ok = web_ok = True
        try:
            for r in _get(url):
                subj = next((v for k, v in r.items() if k.strip() == "主旨"), "")
                out.append({"date": _roc(r.get("發言日期", "")), "code": str(r.get(ck, "")).strip(),
                            "subject": _clean(subj, 120), "text": _clean(r.get("說明"), 200)})
        except Exception as e:
            api_ok = False
            print(f"[warn] 重大訊息抓取失敗({url.split('/')[-1]}):{type(e).__name__}")
        try:
            out += mops_web(typek)
        except Exception as e:
            web_ok = False
            print(f"[warn] 網頁版{label}重大訊息失敗:{type(e).__name__}")
        if not api_ok and not web_ok:
            MOPS_FAILED.append(label)
        elif not web_ok:
            MOPS_FAILED.append(f"{label}最新")
    uniq = {(a["date"], a["code"], a["subject"]): a for a in out}
    return sorted(uniq.values(), key=lambda a: a["date"], reverse=True)


def by_stock(news, symbols):
    """{symbol: [「時間 標題」...]},只留指定的股票。"""
    code2sym = {s.split(".")[0]: s for s in symbols}
    out = {}
    for n in news:
        for c in n["codes"]:
            if c in code2sym:
                out.setdefault(code2sym[c], []).append(f"{n['time']} {n['title']}")
    return out


def details(news, announcements, symbols, per_stock=5):
    """{symbol: {"news": [...], "mops": [...]}},給 LLM 判斷用(標題 + 內文摘錄 + 重大訊息)。"""
    code2sym = {s.split(".")[0]: s for s in symbols}
    out = {}
    for n in news:
        for c in n["codes"]:
            if c in code2sym:
                d = out.setdefault(code2sym[c], {"news": [], "mops": []})
                if len(d["news"]) < per_stock:
                    d["news"].append({"time": n["time"], "title": n["title"], "text": n["text"]})
    for a in announcements:
        if a["code"] in code2sym:
            d = out.setdefault(code2sym[a["code"]], {"news": [], "mops": []})
            if len(d["mops"]) < per_stock:
                d["mops"].append({"date": a["date"], "subject": a["subject"], "text": a["text"]})
    return out


def risk_check(detail, names, model="haiku"):
    """detail:details() 的結果(舊版的 {symbol: [標題]} 也可以)。回傳 ({symbol: 原因}, 用量)。失敗回空 dict。"""
    if not detail or not model:
        return {}, None
    payload = {f"{names.get(s, s)} {s.split('.')[0]}": d for s, d in detail.items()}
    try:
        from . import llm
        text, u = llm.call("news", model, SYSTEM, json.dumps(payload, ensure_ascii=False), max_tokens=4000)
        data = json.loads(text[text.index("{"): text.rindex("}") + 1])
        code2sym = {s.split(".")[0]: s for s in detail}
        flagged = {code2sym[x["code"]]: x.get("reason", "") for x in data.get("flagged", []) if x.get("code") in code2sym}
        return flagged, u
    except Exception as e:
        print(f"[warn] 新聞風險檢查沒做,不排除任何股票:{type(e).__name__}: {e}", flush=True)
        return {}, None


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    from . import universe
    uni = universe.load()
    syms = [r["symbol"] for r in uni]
    names = {r["symbol"]: r["name"] for r in uni}
    n, m = fetch(), mops()
    d = details(n, m, syms)
    size = len(json.dumps(d, ensure_ascii=False))
    print(f"最近 3 天 {len(n)} 則個股新聞、{len(m)} 則重大訊息;對應到股票池 {len(d)} 檔,送給 LLM 約 {size:,} 字")
    for s, v in sorted(d.items(), key=lambda kv: -len(kv[1]["news"]) - len(kv[1]["mops"]))[:12]:
        ex = (v["mops"][0]["subject"] if v["mops"] else v["news"][0]["title"])[:50]
        print(f"  {names.get(s, s)} {s}:新聞 {len(v['news'])}、重大訊息 {len(v['mops'])};例:{ex}")


if __name__ == "__main__":
    main()
