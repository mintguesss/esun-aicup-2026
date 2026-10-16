"""每週報告:彙整上一週每天的 D-Plan 與資料包,由 LLM 寫成週報(複賽簡報素材,也是 Agent 自主運作的紀錄)。

    python -m agent.weekly            補寫所有「已結束、還沒寫」的週報 → docs/weekly/<年>-W<週>.md
    python -m agent.weekly --force    重寫最近一週

沒有 LLM 或超過花費上限時,用程式產生的表格版週報。
"""
import json
import sys
from datetime import date

from .paths import ROOT

OUT = ROOT / "docs" / "weekly"
MODEL = "sonnet"

SYSTEM = """你是台股主動型 ETF「主動台股動能精選」的基金經理人,要寫給投資人看的每週報告(繁體中文,600~900 字,Markdown)。
只能使用輸入的數據,不可編造任何數字、新聞或事件;數字照抄。
結構:
## 本週摘要(淨值變化、市場環境、整體操作一句話)
## 本週操作(新進、出場的股票與規則依據;沒有換股就說明維持)
## 持股與風險(持股結構、現金比、新聞/重大訊息排除、規則檢查)
## 下週觀察重點(只能根據數據,例如接近出場條件的持股、市場是否接近修正期門檻)"""


def weeks_with_plans():
    """{(年, 週): [當週每天的 D-Plan 路徑]},依交易日分組(ISO 週)。"""
    out = {}
    for f in sorted((ROOT / "out").glob("20*/D-Plan_*.json")):
        d = date.fromisoformat(f.parent.name)
        out.setdefault(d.isocalendar()[:2], []).append(f)
    return out


def facts(plans):
    days = []
    for f in plans:
        doc = json.loads(f.read_text(encoding="utf-8"))
        acct = next((o for o in doc["observations"] if o.get("topic") == "account"), None)
        mkt = next((o for o in doc["observations"] if o.get("topic") == "tw_market"), None)
        news = next((o for o in doc["observations"] if o.get("topic") == "news"), None)
        days.append({
            "交易日": doc["trade_date"],
            "前日淨值": acct["values"].get("nav_tradable") if acct else None,
            "前日現金比%": acct["values"].get("cash_ratio_pct") if acct else None,
            "市場": mkt["statement"] if mkt else None,
            "市場研判": doc["market_view"]["regime"], "姿態": doc["market_view"]["stance"],
            "決策": [f"{d['ticker']} {d['action']} 目標 {d['target_weight']:.2%}" for d in doc["decisions"]],
            "續抱檔數": len(doc["no_trade_decisions"]),
            "委託筆數": len(doc["orders"]),
            "新聞": news["statement"] if news else None,
            "決策理由": {i["inf_id"]: i.get("conclusion", "") + ":" + i["logic"][:120]
                       for i in doc["inferences"] if i.get("conclusion") and "續抱" not in i["conclusion"]},
        })
    return days


def template(week, days):
    lines = [f"# 週報 {week[0]}-W{week[1]:02d}", "", "| 交易日 | 前日淨值 | 現金比 | 研判 | 委託 | 決策 |", "|---|---:|---:|---|---:|---|"]
    for d in days:
        lines.append(f"| {d['交易日']} | {d['前日淨值'] or 0:,.0f} | {d['前日現金比%'] or 0:.1f}% | {d['市場研判']} | "
                     f"{d['委託筆數']} | {'、'.join(d['決策'][:6]) or '維持'} |")
    return "\n".join(lines) + "\n"


def write(week, plans, model=MODEL):
    days = facts(plans)
    text = None
    if model:
        try:
            from . import llm
            text, u = llm.call("weekly", model, SYSTEM, json.dumps({"週": f"{week[0]}-W{week[1]:02d}", "每日": days},
                                                                    ensure_ascii=False), effort="low")
            text = f"# 週報 {week[0]}-W{week[1]:02d}(Agent 自動撰寫)\n\n" + text.strip() + "\n\n---\n\n" + template(week, days)
        except Exception as e:
            print(f"[warn] 週報改用表格版:{type(e).__name__}: {e}")
    text = text or template(week, days)
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / f"{week[0]}-W{week[1]:02d}.md"
    f.write_text(text, encoding="utf-8")
    return f


def maybe_write(force=False):
    """補寫已結束、還沒寫的週報;回傳寫好的檔案 list。"""
    this_week = date.today().isocalendar()[:2]
    done = []
    weeks = weeks_with_plans()
    for wk, plans in sorted(weeks.items()):
        f = OUT / f"{wk[0]}-W{wk[1]:02d}.md"
        if (wk < this_week and not f.exists()) or (force and wk == max(weeks)):
            done.append(write(wk, plans))
    return done


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    for f in maybe_write(force="--force" in sys.argv):
        print(f"→ {f}")


if __name__ == "__main__":
    main()
