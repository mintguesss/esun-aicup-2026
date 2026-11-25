"""送出前的自我審查:讓 LLM 以「主辦方抽檢員」的角度挑 D-Plan 的毛病(只產生警告,不擋繳交)。

規則檢查器(dplan.check / post_trade_check)抓得到格式、數字、規則;這裡抓的是文字層面的問題:
推論和事實矛盾、和公開說明書宣告的理念不一致、出場理由前後不一、市場判斷和委託方向說不通等。
"""
import json

from . import prospectus

SYSTEM = """你是「AI CUP 玉山 Agent 基金經理人」比賽的抽檢員,負責找出參賽隊伍 D-Plan(每日決策報告)的問題。
主辦方會抽檢:①交易決策與推論是否一致 ②決策是否符合該隊公開說明書宣告的投資主題與理念 ③推論是否只根據列出的事實。

請檢查輸入的 D-Plan,找出:
- 推論(inferences)的文字和它引用的事實(observations)矛盾,或使用了事實裡沒有的資訊
- 決策動作(BUY/ADD/TRIM/SELL_ALL/續抱)和推論結論不一致
- 決策明顯偏離公開說明書的主題或理念
- market_view 的判斷和當天的委託方向說不通

引用公開說明書裡的策略規則(例如動能前 13 名、50 日均線出場、每 5 個交易日調整、修正期條件)是允許的,不算「事實裡沒有的資訊」。
本 ETF 的規則:非調整日只檢查停損與單檔上限,排名掉出、跌破均線的出場只在調整日執行;補足 20 檔的小部位(權重 1% 以下)不適用主力的出場條件,調整日重新挑選:先依動能排名,排名內合格股不足時依市值由大到小補足(所以補足股可能不在排名內、在 50 日線下),原本的補足股沒再入選就出清;主力名單只在調整日更新,補足部位平常日即使排進前 13 名也不加碼。
平常日有停損時,賣出款會讓現金超過上限,依規則按比例買回現有持股(含補足部位),不足 20 檔就補進小部位,這些加碼與新建倉不算矛盾;現金要連賣出款一起算。張數少的小部位(例如 1~5 張)按比例放大後取整仍是原張數,所以同一天有的補足股加碼、有的續抱不算矛盾。
修正期的完整調整日把主力合計降到上限約 77%;前次調整日已降到這個水準時,本次維持同一持股水準,主力各檔調回等權重(低於目標加碼、高於目標減碼,排名在前 15 名內的續留主力也調回等權重),出場股的資金換到新進主力,所以修正期的調整日同時有加碼、減碼、新建倉都不算矛盾;要看的是委託後現金比是否維持修正期水準,以及文字有沒有寫成「今日降低持股」卻實際沒降。
完整調整日若動能合格股(在排名內、50 日線之上)不足 13 檔,空出的主力名額不留現金(現金上限 25%),依市值由大到小暫放大型股、和其他主力等權重(原本是補足小部位的大型股也會因此加碼到主力權重),下次調整日再換成動能股(台積電依公開說明書不作為主力,所以暫放的大型股不含台積電,這不算矛盾);這些主力不在排名內、在 50 日線下不算矛盾,推論有寫出這條規則即可。
完整調整日原本的主力(含暫放的大型股)若出場條件成立(例如跌破 50 日線)、又沒在重新分配時拿到主力名額,會降為補足小部位、大幅減碼到 1% 以下,這不算矛盾,推論有寫出「未再取得主力名額、改以小部位補足」即可;和目標權重只差一兩張、取整後張數不變而續抱也不算矛盾。
主力只有 13 個名額,排名仍在前 15 名內的舊主力續留佔名額,剩下的才依排名給新進股;所以排名前 13 名的新股因名額已滿而只買補足小部位,不算矛盾。
主力持股在平常日掉出排名或跌破 50 日線時照規則續抱(出場留到調整日),停損後的按比例買回也會加碼它們,這不算矛盾;但文字若把權重數%的主力寫成「補足小部位」就是問題。
依這些規則續抱不算矛盾;推論如果宣稱「仍在前 N 名」「高於均線」卻和事實不符,才是問題。
不要挑格式、編號、數字精度、文風的毛病(另有程式檢查)。沒有問題就回空陣列。
只輸出 JSON:{"issues": [{"severity": "high" 或 "low", "where": "I3 或 D2 或 market_view", "problem": "一句話"}]}"""


def strategy_rules():
    from . import strategy as S
    from .report import strategy_text
    return strategy_text(S.AGGRESSIVE)


def review(doc, model="haiku"):
    """回傳 (問題 list, 用量);沒有 LLM 或失敗時回 ([], None)。"""
    if not model:
        return [], None
    name, theme, idea = prospectus.content()
    compact = {
        "公開說明書": {"名稱": name, "主題": theme, "理念": idea, "完整規則": strategy_rules()},
        "observations": {o["obs_id"]: o["statement"] for o in doc["observations"]},
        "market_view": {k: doc["market_view"][k] for k in ("logic", "regime", "stance", "posture", "counter_evidence")},
        "inferences": {i["inf_id"]: {"refs": i["premise_refs"], "logic": i["logic"], "conclusion": i.get("conclusion")}
                       for i in doc["inferences"]},
        "decisions": [{k: d[k] for k in ("decision_id", "ticker", "action", "target_weight", "inference_refs")}
                      for d in doc["decisions"]],
        "no_trade_decisions": [{k: n[k] for k in ("ticker", "reason_refs")} for n in doc["no_trade_decisions"]],
        "orders": [{k: o[k] for k in ("ticker", "side", "shares", "decision_ref")} for o in doc["orders"]],
    }
    try:
        from . import llm
        text, u = llm.call("review", model, SYSTEM, json.dumps(compact, ensure_ascii=False), max_tokens=8000)
        issues = json.loads(text[text.index("{"): text.rindex("}") + 1]).get("issues", [])
        issues = [i for i in issues if isinstance(i, dict) and i.get("problem")]
        return issues, u
    except Exception as e:
        print(f"[warn] 自我審查沒做:{type(e).__name__}: {e}")
        return [], None
