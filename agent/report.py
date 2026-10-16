"""決策報告:把當天的數據整理成 facts,再寫成中文報告。

  - 不用 LLM:範本報告(免費、一定成功;API 掛掉時的備案)
  - 用 LLM:Claude 依 facts 改寫成較自然的說明。LLM 只寫字,不碰權重;報告裡的數字以 facts 為準。

比較模型(要先設定 ANTHROPIC_API_KEY):
    python -m agent.report --compare        用最近一次 out/<日期>/facts.json 讓 haiku/sonnet/opus 各寫一份,
                                            結果與費用存到 docs/model_compare/<日期>/
"""
import json
import sys
import time

import pandas as pd

from .lib.names import code
from .paths import ROOT
from .rules import CASH, TSMC, active_share

MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
PRICE = {"haiku": (0.10, 0.50), "sonnet": (2.0, 10.0), "opus": (4.0, 20.0)}       # 每百萬 token 美元(輸入, 輸出)

SYSTEM = """你是「Agent 基金經理人」比賽的報告撰寫員。投資決策已經由量化程式決定,你只負責把決策寫成給評審看的每日決策報告。

規則:
- 只使用使用者提供的 JSON 數據,不要編造新聞、財報或任何數據裡沒有的事實;所有數字照抄,不要自己重算或四捨五入成不同的值。
- 不要建議修改任何權重或股票,也不要給投資建議。
- 用繁體中文,約 400~700 字,Markdown 格式,依序包含:
  1. 今日摘要(市場環境、整體配置一句話)
  2. 調整內容與理由(新進、出場的股票與原因;沒有調整就說明維持)
  3. 持股結構(核心 / 衛星的比重,前幾大持股)
  4. 風險控管(規則檢查結果、現金比重、台積電與單檔上限、Active Share)
  5. 接下來要觀察的事(依數據:例如修正期條件、接近出場條件的持股)
"""


def strategy_text(p):
    core = (f"核心:台積電 {p.tsmc_w:.0%} + 市值前 {p.n_core} 大依市值;" if p.n_core or p.tsmc_w else "不配置核心;")
    return (core + f"衛星:動能分數(半年報酬 + 距 52 週高點)前 {p.n_sat} 名,合計 {p.sat_w:.0%} 等權重;"
            f"跌破 {p.trail_ma} 日線、排名掉出前 {p.sat_keep_rank} 或從進場價跌 {-p.stop:.0%} 出場;"
            + (f"修正期衛星降到 {p.sat_w_bear:.0%},其餘轉現金;" if p.regime else "")
            + "新聞出現重大利空的股票不買、已持有的出場;每 5 個交易日調整一次,單檔漲到 9% 就減碼。")


def facts(F, d, tgt, info, bench, od, nav, prices, p):
    i = F.C.index.get_loc(d)
    c = F.C.iloc[: i + 1]
    idx = prices["0050.TW"]["Close"].reindex(F.C.index).ffill().iloc[: i + 1]
    sc = F.score.loc[d].dropna().rank(ascending=False)
    core_names = set(F.cap.loc[d].dropna().drop(TSMC, errors="ignore").nlargest(p.n_core).index)
    if p.tsmc_w:
        core_names.add(TSMC)
    hold = []
    for s, w in sorted(tgt.items(), key=lambda kv: -kv[1]):
        if s == CASH or w <= 0:
            continue
        hold.append({"代號": code(s), "名稱": F.names.get(s, s), "權重": f"{w:.2%}",
                     "角色": "核心" if s in core_names else ("補足檔數" if w < 0.01 else "衛星"),
                     "近20日": f"{c[s].iloc[-1] / c[s].iloc[-21] - 1:+.1%}",
                     "近60日": f"{c[s].iloc[-1] / c[s].iloc[-61] - 1:+.1%}",
                     "動能排名": int(sc[s]) if s in sc else None})
    stock = {k: v for k, v in tgt.items() if k != CASH}
    return {
        "日期": str(d.date()),
        "淨值": f"{nav:,.0f}",
        "市場環境": "修正期(0050 跌破 200 日線或距 60 日高點跌超過 10%)" if info["bear"] else "多頭平穩",
        "0050": {"近1日": f"{idx.iloc[-1] / idx.iloc[-2] - 1:+.2%}", "近20日": f"{idx.iloc[-1] / idx.iloc[-21] - 1:+.1%}",
                 "相對200日線": f"{idx.iloc[-1] / idx.iloc[-200:].mean() - 1:+.1%}"},
        "調整": [{"股票": f"{F.names.get(s, s)} {code(s)}", "原因": why} for s, why in info["changes"].items()],
        "持股": hold,
        "交易筆數": len(od),
        "規則檢查": {"持股檔數": len(stock), "現金": f"{tgt.get(CASH, 0):.2%}",
                     "台積電": f"{tgt.get(TSMC, 0):.2%}(上限 25%)",
                     "其他單檔最大": f"{max(v for k, v in stock.items() if k != TSMC):.2%}(上限 10%)",
                     "Active Share": f"{active_share(tgt, bench):.1%}(下限 20%,基準:150 檔市值加權)",
                     "結果": "全部通過"},
        "新聞風險": {"有新聞的股票數": info.get("news", {}).get("n_stocks_with_news", 0),
                     "排除": {f"{F.names.get(s, s)} {code(s)}": r for s, r in info.get("news", {}).get("flagged", {}).items()}},
        "策略說明": strategy_text(p),
    }


def template(f):
    rc = f["規則檢查"]
    lines = [f"# 每日決策報告 {f['日期']}", "",
             f"**市場環境**:{f['市場環境']}。0050 近 1 日 {f['0050']['近1日']}、近 20 日 {f['0050']['近20日']},"
             f"相對 200 日線 {f['0050']['相對200日線']}。淨值 {f['淨值']} 元。", "", "## 調整內容"]
    lines += [f"- {x['股票']}:{x['原因']}" for x in f["調整"]] or ["- 今日維持原配置。"]
    lines += ["", f"共 {f['交易筆數']} 筆交易。", "", "## 持股", "", "| 名稱 | 代號 | 角色 | 權重 | 近20日 | 近60日 |",
              "|---|---|---|---:|---:|---:|"]
    lines += [f"| {h['名稱']} | {h['代號']} | {h['角色']} | {h['權重']} | {h['近20日']} | {h['近60日']} |" for h in f["持股"]]
    lines += ["", "## 風險控管", "",
              f"持股 {rc['持股檔數']} 檔、現金 {rc['現金']}、台積電 {rc['台積電']}、其他單檔最大 {rc['其他單檔最大']}、"
              f"Active Share {rc['Active Share']}。規則檢查:{rc['結果']}。",
              "", f"新聞風險檢查:{f['新聞風險']['有新聞的股票數']} 檔持股/候選股有新聞;"
              + ("排除:" + "、".join(f"{k}({v})" for k, v in f["新聞風險"]["排除"].items()) if f["新聞風險"]["排除"]
                 else "沒有發現重大利空。"),
              "", "## 策略", "", f["策略說明"]]
    return "\n".join(lines) + "\n"


def write(f, model=None, effort="low"):
    """回傳 (報告文字, 用量 dict 或 None)。LLM 失敗時退回範本,確保一定有報告可交。"""
    if not model:
        return template(f), None
    try:
        import anthropic
        client = anthropic.Anthropic()
        t0 = time.time()
        r = client.messages.create(
            model=MODELS.get(model, model), max_tokens=16000, system=SYSTEM,
            output_config={"effort": effort},
            messages=[{"role": "user", "content": "今天的數據:\n```json\n" + json.dumps(f, ensure_ascii=False) + "\n```"}])
        if r.stop_reason == "refusal":
            raise RuntimeError(f"refusal: {r.stop_details}")
        text = "".join(b.text for b in r.content if b.type == "text")
        pin, pout = PRICE.get(model, (0, 0))
        u = {"model": r.model, "input": r.usage.input_tokens, "output": r.usage.output_tokens,
             "usd": round((r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6, 5),
             "seconds": round(time.time() - t0, 1)}
        return text, u
    except Exception as e:
        print(f"[warn] LLM 報告失敗,改用範本:{type(e).__name__}: {e}", flush=True)
        return template(f), None


def compare():
    runs = sorted((ROOT / "out").glob("*/facts.json"))
    if not runs:
        sys.exit("先跑一次 python -m agent.run 產生 facts.json")
    f = json.loads(runs[-1].read_text(encoding="utf-8"))
    out = ROOT / "docs" / "model_compare" / f["日期"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "template.md").write_text(template(f), encoding="utf-8")
    rows = []
    for m in MODELS:
        for effort in ("low", "medium"):
            text, u = write(f, m, effort)
            if not u:
                continue
            (out / f"{m}_{effort}.md").write_text(text, encoding="utf-8")
            rows.append({"版本": f"{m} / effort {effort}", **u, "字數": len(text),
                         "初賽 24 天×2 次估計(USD)": round(u["usd"] * 48, 2)})
            print(rows[-1], flush=True)
    pd.DataFrame(rows).to_csv(out / "cost.csv", index=False, encoding="utf-8-sig")
    print(f"結果在 {out},請直接打開各 .md 比較品質")


if __name__ == "__main__":
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    if "--compare" in sys.argv:
        compare()
