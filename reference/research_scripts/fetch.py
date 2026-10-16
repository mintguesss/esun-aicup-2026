"""下載研究用資料(10 年日K,已還原權息)到 research/cache/。
股票池:S&P 500 現有成分股 + 台股上市成交值前 150 + 上櫃前 50 + 觀察清單。
注意:用「現在」的成分股回頭測,會有存活者偏差(過去下市、被剔除的股票不在裡面),結果會偏樂觀。
用法: python -m research.fetch
"""
import json
import sys
import time
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "research" / "cache"
BENCH = ["SPY", "QQQ", "SOXX", "^TWII", "0050.TW"]


def sp500():
    t = pd.read_html(CACHE / "sp500.html")[0]
    return sorted(t["Symbol"].str.replace(".", "-", regex=False).tolist())


def tw_top(n_twse=150, n_tpex=50):
    tw = json.loads((CACHE / "twse_all.json").read_text(encoding="utf-8"))
    tw = [r for r in tw if len(r["Code"]) == 4 and not r["Code"].startswith("0")]
    tw.sort(key=lambda r: -float(r["TradeValue"] or 0))
    ot = json.loads((CACHE / "tpex_all.json").read_text(encoding="utf-8"))
    ot = [r for r in ot if len(r["SecuritiesCompanyCode"]) == 4 and not r["SecuritiesCompanyCode"].startswith("0")]
    ot.sort(key=lambda r: -float((r["TransactionAmount"] or "0").replace(",", "") or 0))
    names = {r["Code"] + ".TW": r["Name"] for r in tw[:n_twse]}
    names.update({r["SecuritiesCompanyCode"] + ".TWO": r["CompanyName"] for r in ot[:n_tpex]})
    return names


def download(tickers, period="10y", chunk=80):
    import yfinance as yf
    out = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        df = yf.download(part, period=period, interval="1d", auto_adjust=True, group_by="ticker",
                         threads=True, progress=False)
        for t in part:
            try:
                d = df[t].dropna(subset=["Close"])
            except KeyError:
                continue
            if len(d) > 250:
                out[t] = d[["Open", "High", "Low", "Close", "Volume"]].astype(float)
        print(f"  {min(i + chunk, len(tickers))}/{len(tickers)} 取得 {len(out)} 檔", flush=True)
        time.sleep(1)
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    wl = cfg["watchlist"]
    us = sorted(set(sp500()) | set(wl["us"]))
    twn = tw_top()
    tw = sorted(set(twn) | set(wl["tw"]))
    print(f"美股 {len(us)} 檔、台股 {len(tw)} 檔,下載 10 年日K…", flush=True)
    data = download(us + tw + BENCH)
    pd.to_pickle(data, CACHE / "prices.pkl")
    (CACHE / "tw_names.json").write_text(json.dumps(twn, ensure_ascii=False), encoding="utf-8")
    print(f"完成:{len(data)} 檔,存到 {CACHE / 'prices.pkl'}")


if __name__ == "__main__":
    main()
