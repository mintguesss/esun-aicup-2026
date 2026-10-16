"""新聞風險檢查:抓鉅亨網台股新聞(每則標有相關股票代號),讓 LLM 判斷持股/候選股有沒有重大利空。

  - 只當「排除名單」用:有重大利空的股票,衛星不新買、已持有的出場。不會因為新聞加碼。
  - 新聞沒有歷史資料可以回測,所以只做風險過濾,不當選股訊號。
  - 沒有 API 金鑰或 LLM 失敗時:回傳空名單(照原規則跑),新聞標題仍會放進報告。

用法: python -m agent.news            印出最近新聞對應到的股票
"""
import json
import sys
import time
import urllib.request

from . import report

URL = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit=30&page={}"

SYSTEM = """你是投資組合的風險檢查員。輸入是幾檔台股最近幾天的新聞標題。
只找「重大利空」:掏空/舞弊/檢調搜索、財報大幅虧損或大幅下修財測、主要客戶流失、停工/重大事故、被處置或可能下市、
重大訴訟敗訴、大股東大量拋售。一般的股價下跌、法人賣超、分析師看法分歧、產業雜音都不算。
只輸出 JSON,格式:{"flagged": [{"code": "2330", "reason": "一句話"}]};沒有就輸出 {"flagged": []}。"""


def fetch(pages=4, days=3):
    """回傳 [{time, title, codes}],最近 days 天。"""
    out, cutoff = [], time.time() - days * 86400
    for pg in range(1, pages + 1):
        req = urllib.request.Request(URL.format(pg), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            items = json.loads(r.read().decode("utf-8"))["items"]["data"]
        for x in items:
            if x["publishAt"] < cutoff:
                return out
            codes = [m.get("code") for m in (x.get("market") or []) if m.get("code")]
            # 大盤回顧、盤中速報會標一堆股票,和個股無關,跳過
            if len(codes) > 3 or x["title"].startswith("盤中速報") or "台股盤後" in x["title"]:
                continue
            out.append({"time": time.strftime("%m-%d %H:%M", time.localtime(x["publishAt"])),
                        "title": x["title"], "codes": codes})
        time.sleep(0.5)
    return out


def by_stock(news, symbols):
    """{symbol: [標題...]},只留指定的股票。"""
    code2sym = {s.split(".")[0]: s for s in symbols}
    out = {}
    for n in news:
        for c in n["codes"]:
            if c in code2sym:
                out.setdefault(code2sym[c], []).append(f"{n['time']} {n['title']}")
    return out


def risk_check(headlines, names, model="haiku"):
    """回傳 ({symbol: 原因}, 用量)。失敗回空 dict。"""
    if not headlines or not model:
        return {}, None
    payload = {f"{names.get(s, s)} {s.split('.')[0]}": h[:8] for s, h in headlines.items()}
    try:
        import anthropic
        client = anthropic.Anthropic()
        r = client.messages.create(
            model=report.MODELS.get(model, model), max_tokens=4000, system=SYSTEM,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
        if r.stop_reason == "refusal":
            raise RuntimeError("refusal")
        text = "".join(b.text for b in r.content if b.type == "text")
        data = json.loads(text[text.index("{"): text.rindex("}") + 1])
        code2sym = {s.split(".")[0]: s for s in headlines}
        flagged = {code2sym[x["code"]]: x.get("reason", "") for x in data.get("flagged", []) if x.get("code") in code2sym}
        pin, pout = report.PRICE.get(model, (0, 0))
        usd = (r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6
        return flagged, {"model": r.model, "usd": round(usd, 5)}
    except Exception as e:
        print(f"[warn] 新聞風險檢查失敗,不排除任何股票:{type(e).__name__}: {e}", flush=True)
        return {}, None


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    from . import universe
    uni = universe.load()
    news = fetch()
    hs = by_stock(news, [r["symbol"] for r in uni])
    names = {r["symbol"]: r["name"] for r in uni}
    print(f"最近 3 天 {len(news)} 則台股新聞,對應到股票池 {len(hs)} 檔")
    for s, h in sorted(hs.items(), key=lambda kv: -len(kv[1]))[:15]:
        print(f"  {names.get(s, s)} {s}:{len(h)} 則,例:{h[0]}")


if __name__ == "__main__":
    main()
