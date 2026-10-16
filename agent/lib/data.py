import pandas as pd


class YFinanceProvider:
    """免費資料來源(Yahoo Finance 非官方介面,有延遲,僅供參考)。"""
    live = True

    def get(self, symbol: str, period: str = "1y") -> pd.DataFrame:
        import yfinance as yf
        df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
        if df is None or df.empty:
            raise RuntimeError(f"no data for {symbol}")
        # 一律轉 float:pandas 3 不允許把推估的小數成交量寫進 int 欄位
        return df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"]).astype(float)


class CsvProvider:
    """測試用:從 CSV 讀(date,open,high,low,close)。"""
    live = False

    def __init__(self, frames: dict):
        self.frames = frames

    def get(self, symbol: str, period: str = "1y") -> pd.DataFrame:
        return self.frames[symbol]


def twse_channel(symbol: str) -> str:
    code, _, suffix = symbol.upper().partition(".")
    return f"{'otc' if suffix == 'TWO' else 'tse'}_{code.lower()}.tw"


def _num(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def parse_twse(item: dict):
    """把證交所 MIS 回應的一筆轉成今天的 K 棒。
    沒有最新成交價時(例如漲跌停鎖死)依序用買一、賣一(略過 0 元市價單);都沒有就回 None,
    交給 Yahoo 的盤中價,不要退回昨收(會變成 +0%)。"""
    price = _num(item.get("z"))
    for side in ("b", "a"):
        if price is None:
            price = next((p for p in map(_num, (item.get(side) or "").split("_")) if p), None)
    d = item.get("d")
    if price is None or not d:
        return None
    vol = _num(item.get("v")) or 0.0
    return {
        "date": pd.Timestamp(f"{d[:4]}-{d[4:6]}-{d[6:8]}"),
        "Open": _num(item.get("o")) or price,
        "High": max(_num(item.get("h")) or price, price),
        "Low": min(_num(item.get("l")) or price, price),
        "Close": price,
        "Volume": vol * 1000,  # MIS 的量是「張」,yfinance 是「股」
        "prev_close": _num(item.get("y")),
    }


def merge_bar(df: pd.DataFrame, bar: dict) -> pd.DataFrame:
    day = bar["date"]
    if df.index.tz is not None:
        day = day.tz_localize(df.index.tz)
    row = {k: bar[k] for k in ("Open", "High", "Low", "Close", "Volume")}
    last = df.index[-1]
    if last.date() == day.date():
        df = df.astype(float)
        for k, v in row.items():
            df.loc[last, k] = v
        return df
    if day <= last:
        return df
    rows, idx = [], []
    prev_day = day - pd.offsets.BDay(1)
    pc = bar.get("prev_close")
    if pc and last < prev_day and abs(float(df["Close"].iloc[-1]) / pc - 1) > 1e-6:
        # Yahoo 偶爾缺前一天的 K 棒;用證交所的昨收補一根(量用近 20 日均量,不影響量能判斷)
        print(f"[warn] 前一交易日資料缺漏,用證交所昨收 {pc} 補上", flush=True)
        rows.append({"Open": pc, "High": pc, "Low": pc, "Close": pc,
                     "Volume": float(df["Volume"].iloc[-20:].mean())})
        idx.append(prev_day)
    rows.append(row)
    idx.append(day)
    return pd.concat([df, pd.DataFrame(rows, index=pd.DatetimeIndex(idx, name=df.index.name))])


class TwseLiveProvider:
    """台股今天這根 K 棒改用證交所即時報價(延遲比 Yahoo 小),其餘歷史仍用 base。"""
    live = True
    URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch="

    def __init__(self, base, fetch=None):
        self.base = base
        self.fetch = fetch or self._fetch

    def _fetch(self, symbol):
        import json
        import urllib.request
        req = urllib.request.Request(self.URL + twse_channel(symbol), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            arr = json.loads(r.read().decode("utf-8")).get("msgArray") or []
        return arr[0] if arr else None

    def get(self, symbol: str, period: str = "1y") -> pd.DataFrame:
        df = self.base.get(symbol, period=period)
        if not symbol.upper().endswith((".TW", ".TWO")):
            return df
        try:
            item = self.fetch(symbol)
            bar = parse_twse(item) if item else None
        except Exception as e:
            print(f"[warn] twse {symbol}: {e}", flush=True)
            return df
        return merge_bar(df, bar) if bar else df
