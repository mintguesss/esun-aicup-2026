"""150 檔 + 基準(0050、加權指數)的日K,Yahoo 已還原權息,存到 cache/prices.pkl。

用法: python -m agent.prices [--period 10y]
"""
import sys
import time

import pandas as pd

from . import universe
from .paths import CACHE

BENCH = ["0050.TW", "^TWII"]
FILE = CACHE / "prices.pkl"


def download(tickers, period="10y", chunk=60):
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
            if len(d):
                d = d[["Open", "High", "Low", "Close", "Volume"]].astype(float)
                d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
                out[t] = d
        print(f"  {min(i + chunk, len(tickers))}/{len(tickers)} 取得 {len(out)} 檔", flush=True)
        time.sleep(1)
    return out


def load():
    return pd.read_pickle(FILE)


def calendar(prices):
    """交易日曆:已上市的股票裡過半有成交的日子。不用單一檔(Yahoo 偶爾缺某檔某天,例如 0050 缺 2026-10-15)。
    只算成交量 > 0 的 K 棒:颱風假休市時 Yahoo 仍會吐一根成交量 0 的 K 棒(2026-10-23),不能當交易日。"""
    data = [d for s, d in prices.items() if s not in BENCH]
    idx = [d.index[d["Volume"].fillna(0) > 0] for d in data]
    days = idx[0]
    for ix in idx[1:]:
        days = days.union(ix)
    have = pd.Series(0, index=days)
    listed = pd.Series(0, index=days)
    for d, ix in zip(data, idx):
        have[ix] += 1
        listed[days >= d.index[0]] += 1
    return days[have >= 0.5 * listed]


def panel(prices, field="Close", syms=None):
    """{sym: df} → 寬表(日期 × 股票)。"""
    cal = calendar(prices)
    syms = syms or [s for s in prices if s not in BENCH]
    return pd.DataFrame({s: prices[s][field] for s in syms if s in prices}).reindex(cal)


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    period = sys.argv[sys.argv.index("--period") + 1] if "--period" in sys.argv else "10y"
    syms = universe.symbols()
    print(f"下載 {len(syms)} 檔 + 基準,期間 {period}…", flush=True)
    data = download(syms + BENCH, period=period)
    missing = [s for s in syms if s not in data]
    if missing:
        print(f"[warn] 抓不到:{missing}")
    CACHE.mkdir(exist_ok=True)
    pd.to_pickle(data, FILE)
    print(f"完成:{len(data)} 檔,最新日期 {max(d.index[-1] for d in data.values()).date()},存到 {FILE}")


if __name__ == "__main__":
    main()
