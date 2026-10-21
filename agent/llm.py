"""所有 LLM 呼叫都經過這裡:記帳 + 花費上限。帳戶裡只有 4 美元,超過上限就自動停用 LLM(程式照常繳交)。

  - 記帳:data/llm_usage.json(每次呼叫的時間、用途、模型、token、美元),會跟著備份到 GitHub
  - 上限:整個比賽 TOTAL_CAP、每天 DAILY_CAP;超過就丟 BudgetExceeded,呼叫端改用程式產生的文字
  - 累計花費跨過上限的 50% / 75% / 90% 時推播一次

    python -m agent.llm            看用量(每天、每種用途、剩多少)
    python -m agent.llm --ping     用最便宜的方式確認金鑰能用(約 0.0001 美元)
"""
import json
import os
import sys
from datetime import date, datetime

from .paths import DATA

FILE = DATA / "llm_usage.json"
TOTAL_CAP = 3.00          # 帳戶 4 美元,留 1 美元緩衝
DAILY_CAP = 0.15
ALERTS = (0.5, 0.75, 0.9)
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
PRICE = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}


class BudgetExceeded(RuntimeError):
    pass


def available():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _load():
    if FILE.exists():
        return json.loads(FILE.read_text(encoding="utf-8"))
    return {"calls": [], "alerted": []}


def _save(led):
    DATA.mkdir(exist_ok=True)
    FILE.write_text(json.dumps(led, ensure_ascii=False, indent=1), encoding="utf-8")


def spent(led=None, day=None):
    led = led or _load()
    return sum(c["usd"] for c in led["calls"] if day is None or c["ts"][:10] == str(day))


def model_id(model):
    return MODELS.get(model, model)


def estimate(model, in_tokens, out_tokens):
    pin, pout = PRICE.get(model_id(model), (4.0, 20.0))
    return (in_tokens * pin + out_tokens * pout) / 1e6


def call(purpose, model, system, user, effort="low", max_tokens=16000):
    """呼叫 Claude,回傳 (文字, 用量 dict)。超過上限、沒金鑰、拒答都丟例外,呼叫端要接住並改用備案。"""
    if not available():
        raise BudgetExceeded("沒有設定 ANTHROPIC_API_KEY(填在專案根目錄的 .env)")
    led = _load()
    total, today = spent(led), spent(led, date.today())
    # 預估這次最多花多少(輸入用字數粗估、輸出抓上限的 1/4),加上去會超過就不呼叫
    worst = estimate(model, (len(system) + len(user)) * 1.5, max_tokens / 4)
    if total + worst > TOTAL_CAP:
        raise BudgetExceeded(f"累計 ${total:.3f},再呼叫會超過總上限 ${TOTAL_CAP}")
    if today + worst > DAILY_CAP:
        raise BudgetExceeded(f"今天已花 ${today:.3f},再呼叫會超過每日上限 ${DAILY_CAP}")
    import anthropic
    client = anthropic.Anthropic()
    r = client.messages.create(model=model_id(model), max_tokens=max_tokens, system=system,
                               output_config={"effort": effort},
                               messages=[{"role": "user", "content": user}])
    pin, pout = PRICE.get(r.model, PRICE.get(model_id(model), (4.0, 20.0)))
    usd = (r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6
    u = {"ts": datetime.now().replace(microsecond=0).isoformat(), "purpose": purpose, "model": r.model,
         "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens, "usd": round(usd, 6)}
    led["calls"].append(u)
    _alert(led)
    _save(led)
    if r.stop_reason == "refusal":
        raise RuntimeError("模型拒答")
    text = "".join(b.text for b in r.content if b.type == "text")
    return text, u


def _alert(led):
    total = spent(led)
    for a in ALERTS:
        if total >= TOTAL_CAP * a and a not in led["alerted"]:
            led["alerted"].append(a)
            try:
                from .daily import push
                push(f"LLM 累計花費 ${total:.2f},已達上限 ${TOTAL_CAP} 的 {a:.0%}(帳戶共 $4)。"
                     f"超過上限會自動停用 LLM,繳交不受影響。✅ 不用做任何事。", "AI CUP 用量提醒")
            except Exception:
                pass


def report():
    led = _load()
    total = spent(led)
    lines = [f"LLM 累計 ${total:.4f} / 上限 ${TOTAL_CAP}(剩 ${TOTAL_CAP - total:.4f});"
             f"今天 ${spent(led, date.today()):.4f} / 每日上限 ${DAILY_CAP};共 {len(led['calls'])} 次呼叫"]
    by_day, by_purpose = {}, {}
    for c in led["calls"]:
        by_day[c["ts"][:10]] = by_day.get(c["ts"][:10], 0) + c["usd"]
        k = f"{c['purpose']}({c['model']})"
        by_purpose[k] = by_purpose.get(k, 0) + c["usd"]
    if by_day:
        lines.append("每天:" + "、".join(f"{d} ${v:.4f}" for d, v in sorted(by_day.items())[-10:]))
        lines.append("用途:" + "、".join(f"{k} ${v:.4f}" for k, v in sorted(by_purpose.items(), key=lambda kv: -kv[1])))
    return "\n".join(lines)


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    if "--ping" in sys.argv:
        text, u = call("ping", "haiku", "只回答 OK。", "測試", max_tokens=1000)
        print(f"金鑰可用:{u['model']},回覆「{text.strip()[:20]}」,花費 ${u['usd']:.6f}")
    print(report())


if __name__ == "__main__":
    main()
