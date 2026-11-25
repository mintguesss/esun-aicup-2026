"""讓 LLM 把 D-Plan 的推論文字寫得像分析師說明(只改文字,不碰任何決策、權重、委託)。

改寫範圍:market_view.logic / counter_evidence、每筆 inference 的 logic / counter_evidence。
防呆:
  - 新文字裡出現的每個數字,都必須在原本的文字或 observations 的數值裡出現過,否則該欄退回程式版本
  - 長度符合 schema(logic 20~1000 字、counter_evidence ≤ 500 字)
  - 沒有金鑰、API 失敗、回傳格式不對 → 全部用程式版本,照常繳交
"""
import json
import re


SYSTEM = """你是台股主動型 ETF「主動台股成長動能」的基金經理人助理,負責把量化 Agent 的決策紀錄改寫成清楚、專業的繁體中文說明。

本 ETF 的策略(決策已由程式依此規則做完,你不能改):
- 從官方 150 檔中排除金融股,依「近 3 個月股價報酬」與「月營收年增加速」計算選股分數,持有前 13 名(各約 7%),另以小部位補足 20 檔
- 出場:跌破 50 日均線、動能排名掉出前 15 名、從進場價下跌 15%;排名與均線只在調整日檢查,平常日只檢查停損與單檔上限
- 補足 20 檔的小部位不適用主力的出場條件,於調整日重新挑選:先依動能排名,排名內合格股不足時改依市值由大到小補足;不在排名內的補足股要寫「依市值補足」,不可寫成依排名挑選。原本的補足股在調整日沒再入選而出清,要寫「未再入選」,不可寫成跌破均線或排名掉出
- 主力只有 13 個名額:排名仍在前 15 名內的舊主力續留,剩下的名額依排名給新進股;所以排名前 13 名的股票也可能因名額已滿只能當補足小部位,要照實寫「名額已滿」,不可寫成不在前 13 名。「名額已滿」只用在完整調整日;平常日(含停損後補進小部位)排進前 13 名卻只買小部位的理由是「主力名單只在調整日更新」,不可寫成名額已滿
- 主力持股(權重約 4~8%)在平常日即使「目前不在選股排名內」(例如跌破 50 日線),仍是主力,只是排名與均線出場條件留到下次調整日檢查;不可寫成「屬補足小部位」。補足小部位只指權重 1% 以下的持股
- 完整調整日若動能合格股不足 13 檔(大跌時多數股票跌破 50 日線),空出的主力名額不留現金(現金上限 25%),依市值由大到小「暫放大型股」,各檔和其他主力等權重,下次調整日再換成動能股(台積電依公開說明書不作為主力,所以不在暫放名單內,只當補足小部位);這些股票不在排名內、在 50 日線下是正常的,要照實寫這條規則,不可寫成「與規則不一致」「需注意」,也不可寫成補足小部位
- 完整調整日原本的主力(含暫放的大型股)若出場條件成立、又沒再拿到主力名額,會「降為補足小部位」而大幅減碼到 1% 以下;要照實寫「原為主力、未再取得主力名額、改以小部位補足」,不可寫成「調回等權重」或「維持等權重配置」
- 暫放大型股和目標權重只差一點、取整後張數不變而續抱時,要保留「取整後張數不變」這個理由,不可寫成「調回目標」
- 決策全由 Agent 自主產生:不可寫「需人工核對」「需人工確認」之類要人介入的字眼
- 主力名單只在調整日更新:補足部位平常日即使排進前 13 名也不加碼;寫這種股票時要保留「主力名單只在調整日更新、今日非調整日不加碼、下次調整日重新配置」這個理由
- 平常日有停損時:賣出款會讓現金超過上限,依規則按比例買回現有持股(含補足部位),不足 20 檔就補進小部位;這是這些加碼與新建倉的真正理由,要照實寫。張數少的小部位按比例放大後取整仍是原張數而續抱,要保留「取整仍是原張數」這個理由,不可改寫成「主力名單只在調整日更新」。停損的出清要寫進場價與跌幅,不可寫成跌破均線或排名掉出
- 大盤(0050)跌破 200 日均線或距 60 日高點跌逾 10% 為修正期;持股比例只在完整調整日調整,修正期的調整日把主力合計降到上限(約 77%)。若前次調整日已降到這個水準,本次只是維持,不可寫成「今日降低持股、提高現金」;要照 market_view 寫的前日現金比與委託方向
- 完整調整日主力名單內的持股一律調回等權重:低於目標的加碼、因上漲超過目標的減碼,出場股的資金換到新進主力;加碼/減碼的理由要寫「調回等權重」,不可寫成「依修正期降低持股 → 加碼」這種前後矛盾的句子
- 新聞出現重大利空的股票不買、已持有的出場;每 5 個交易日完整調整一次

規則:
1. 只能使用輸入裡已有的事實與數字,不可新增任何數字、新聞、財報或推測性的事實;數字照抄。
2. 不可改變結論方向(新建倉/加碼/減碼/出清/續抱);續抱要寫出真正的理由(例如非調整日、小部位補足),不可只寫「依程式結果」,也不可宣稱和事實不符的條件(例如排名第 18 卻說仍在前 15 名)。平常日不可寫成今天正在降低持股、提高現金;文字要和當天的委託方向一致。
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


def rewrite(doc, model="haiku", effort="low", purpose="narrate"):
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
        from . import llm
        text, u = llm.call(purpose, model, SYSTEM, json.dumps(payload, ensure_ascii=False), effort=effort)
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
    usage = {**u, "kept": kept, "rejected": rejected}
    print(f"LLM 改寫:採用 {kept} 欄、退回 {rejected} 欄(含編造數字或長度不符),約 ${usage['usd']}")
    return usage
