"""讓 LLM 把 D-Plan 的推論文字寫得像分析師說明(只改文字,不碰任何決策、權重、委託)。

改寫範圍:market_view.logic / counter_evidence、每筆 inference 的 logic / counter_evidence。
防呆:
  - 新文字裡出現的每個數字,都必須在原本的文字或 observations 的數值裡出現過,否則該欄退回程式版本
  - 長度符合 schema(logic 20~1000 字、counter_evidence ≤ 500 字)
  - 沒有金鑰、API 失敗、回傳格式不對 → 全部用程式版本,照常繳交
"""
import json
import re

from . import report

SYSTEM = """你是台股主動型 ETF「主動台股動能精選」的基金經理人助理,負責把量化 Agent 的決策紀錄改寫成清楚、專業的繁體中文說明。

本 ETF 的策略(決策已由程式依此規則做完,你不能改):
- 從官方 150 檔中排除金融股,依「半年報酬」與「距 52 週高點」計算動能分數,持有前 13 名(各約 7%),另以小部位補足 20 檔
- 出場:跌破 50 日均線、動能排名掉出前 15 名、從進場價下跌 15%
- 大盤(0050)跌破 200 日均線或距 60 日高點跌逾 10% 為修正期,降低持股、提高現金
- 新聞出現重大利空的股票不買、已持有的出場;每 5 個交易日完整調整一次

規則:
1. 只能使用輸入裡已有的事實與數字,不可新增任何數字、新聞、財報或推測性的事實;數字照抄。
2. 不可改變結論方向(新建倉/加碼/減碼/出清/續抱)。
3. logic 寫出「依據哪些事實 → 對應到策略哪一條規則 → 結論」,40~200 字。
4. counter_evidence 寫一個與結論相反的風險或訊號(只能根據輸入的事實);真的沒有就輸出 null。
5. 只輸出 JSON:{"market_view": {"logic": "...", "counter_evidence": "..." 或 null},
   "inferences": {"I1": {"logic": "...", "counter_evidence": "..." 或 null}, ...}}"""

NUM = re.compile(r"[-+]?\d[\d,]*\.?\d*")


def _nums(text):
    return {n.replace(",", "").rstrip(".").lstrip("+") for n in NUM.findall(text or "")}


def allowed_numbers(doc):
    ok = set()
    for o in doc["observations"]:
        ok |= _nums(o["statement"])
        for v in o["values"].values():
            for x in (v, round(v, 1), round(v, 2), abs(v), round(abs(v), 1), round(abs(v), 2)):
                ok |= {str(x), f"{x:g}", str(int(x)) if float(x).is_integer() else str(x)}
    ok |= _nums(doc["market_view"]["logic"]) | _nums(doc["market_view"].get("counter_evidence"))
    for i in doc["inferences"]:
        ok |= _nums(i["logic"]) | _nums(i.get("counter_evidence")) | _nums(i.get("conclusion"))
    ok |= {str(k) for k in range(0, 31)}                  # 小整數(名次、檔數、天數)
    ok |= {"50", "52", "60", "100", "126", "150", "200", "252"}
    return ok


def _valid(text, ok, lo, hi):
    if text is None:
        return lo == 0
    if not isinstance(text, str) or not lo <= len(text) <= hi:
        return False
    return all(n in ok or n.lstrip("-") in ok for n in _nums(text))


def rewrite(doc, model="haiku", effort="low"):
    """就地改寫 doc 的文字欄位;回傳用量 dict(沒用到 LLM 時為 None)。"""
    if not model:
        return None
    payload = {
        "trade_date": doc["trade_date"],
        "observations": {o["obs_id"]: o["statement"] for o in doc["observations"]},
        "market_view": {k: doc["market_view"][k] for k in ("basis_refs", "logic", "regime", "stance", "counter_evidence")},
        "inferences": {i["inf_id"]: {"premise_refs": i["premise_refs"], "logic": i["logic"],
                                     "conclusion": i.get("conclusion"), "counter_evidence": i["counter_evidence"]}
                       for i in doc["inferences"]},
    }
    try:
        import anthropic
        client = anthropic.Anthropic()
        r = client.messages.create(
            model=report.MODELS.get(model, model), max_tokens=16000, system=SYSTEM,
            output_config={"effort": effort},
            messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
        if r.stop_reason == "refusal":
            raise RuntimeError("refusal")
        text = "".join(b.text for b in r.content if b.type == "text")
        out = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except Exception as e:
        print(f"[warn] LLM 改寫失敗,用程式產生的文字:{type(e).__name__}: {e}")
        return None
    ok = allowed_numbers(doc)
    kept = rejected = 0
    mv = out.get("market_view") or {}
    if _valid(mv.get("logic"), ok, 20, 1000):
        doc["market_view"]["logic"], kept = mv["logic"], kept + 1
    else:
        rejected += 1
    if "counter_evidence" in mv and (mv["counter_evidence"] is None or _valid(mv["counter_evidence"], ok, 1, 500)):
        doc["market_view"]["counter_evidence"] = mv["counter_evidence"]
    for i in doc["inferences"]:
        new = (out.get("inferences") or {}).get(i["inf_id"]) or {}
        if _valid(new.get("logic"), ok, 20, 1000):
            i["logic"], kept = new["logic"], kept + 1
        else:
            rejected += 1
        if "counter_evidence" in new and (new["counter_evidence"] is None or _valid(new["counter_evidence"], ok, 1, 500)):
            i["counter_evidence"] = new["counter_evidence"]
    pin, pout = report.PRICE.get(model, (0, 0))
    usage = {"model": r.model, "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens,
             "usd": round((r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6, 5),
             "kept": kept, "rejected": rejected}
    print(f"LLM 改寫:採用 {kept} 欄、退回 {rejected} 欄(含編造數字或長度不符),約 ${usage['usd']}")
    return usage
