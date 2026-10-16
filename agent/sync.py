"""以平台為準:把平台上的實際持股、現金匯入 data/state.json,蓋掉我們自己假設的成交結果。

官方格式還不知道,先吃一個簡單的 CSV(之後依平台的匯出格式或 API 改 parse()):
    symbol,shares
    2330,15000
    6213.TW,120000
    CASH,123456789

    python -m agent.sync holdings.csv                 匯入正式帳戶(data/state.json)
    python -m agent.sync holdings.csv --state data/paper_state.json

衛星股的進場價(停損用)沿用原本 state 的紀錄;新出現的股票用最近收盤價當進場價。
"""
import csv
import json
import sys

from . import universe
from .paths import ROOT


def parse(path):
    syms = {s.split(".")[0]: s for s in universe.symbols()}
    shares, cash = {}, None
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            k, v = row["symbol"].strip(), float(str(row["shares"]).replace(",", ""))
            if k.upper() == "CASH":
                cash = v
            elif v > 0:
                s = syms.get(k.split(".")[0])
                if not s:
                    raise ValueError(f"{k} 不在股票池")
                shares[s] = int(v)
    if cash is None:
        raise ValueError("CSV 少了 CASH 這一列")
    return shares, cash


def apply(state, shares, cash):
    diff = {s: shares.get(s, 0) - state["shares"].get(s, 0)
            for s in set(shares) | set(state["shares"]) if shares.get(s, 0) != state["shares"].get(s, 0)}
    state["shares"], state["cash"] = shares, cash
    state["sat"] = {s: v for s, v in state.get("sat", {}).items() if s in shares}
    return diff


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    args = sys.argv[1:]
    path = ROOT / (args[args.index("--state") + 1] if "--state" in args else "data/state.json")
    st = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"shares": {}, "sat": {}, "history": []}
    shares, cash = parse(args[0])
    diff = apply(st, shares, cash)
    path.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已匯入 {len(shares)} 檔、現金 {cash:,.0f} → {path}")
    if diff:
        print("和原本紀錄不同(股數差):", diff)


if __name__ == "__main__":
    main()
