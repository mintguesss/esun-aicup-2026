"""比賽股票池:官方公布的 150 檔(2026-07-31 市值,上市前 100 + 上櫃前 50)。

清單來源:official/投資組合及交易標的_150檔個股清單_v1.pdf(只能投資這 150 檔)。
市值(排序、補足檔數用)= 最新收盤價 × 已發行普通股數,資料來自證交所 / 櫃買中心 OpenAPI。

用法: python -m agent.universe          依官方清單重建 data/universe.json(市值用最新資料)
     python -m agent.universe --rank   不看官方清單,用最新市值自己排(官方清單公布前的做法)
"""
import re
import json
import sys
import time
import urllib.request
from datetime import date

from .paths import DATA, ROOT

TWSE_PROFILE = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TWSE_DAILY = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_DAILY = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
FILE = DATA / "universe.json"
OFFICIAL_PDF = ROOT / "official" / "投資組合及交易標的_150檔個股清單_v1.pdf"
FINANCE = "17"                    # 證交所產業別:金融保險業
# 櫃買 OpenAPI 沒有產業別;上櫃前 50 大裡的金融股手動標(其餘上櫃股 industry = None)
TPEX_INDUSTRY = {"6023": FINANCE}  # 元大期


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for k in range(4):                     # 交易所 API 偶爾傳到一半斷線,重試
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            if k == 3:
                raise
            print(f"[warn] 下載失敗,重試({k + 1}/3):{type(e).__name__}", flush=True)
            time.sleep(5 * (k + 1))


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return 0.0


def _common(code):
    return len(code) == 4 and code.isdigit() and not code.startswith("0")


def rank(twse_profile, twse_daily, tpex_daily, n_twse=100, n_tpex=50):
    """回傳 [{symbol, name, market, cap, industry}],依市值由大到小(上市在前、上櫃在後)。"""
    shares = {r["公司代號"]: _num(r["已發行普通股數或TDR原股發行股數"]) for r in twse_profile}
    abbr = {r["公司代號"]: r["公司簡稱"] for r in twse_profile}
    ind = {r["公司代號"]: r.get("產業別") for r in twse_profile}
    tw = []
    for r in twse_daily:
        c = r["Code"]
        cap = _num(r["ClosingPrice"]) * shares.get(c, 0)
        if _common(c) and cap > 0:
            tw.append({"symbol": f"{c}.TW", "name": abbr.get(c, r["Name"]), "market": "上市", "cap": cap,
                       "industry": ind.get(c)})
    ot = []
    for r in tpex_daily:
        c = r["SecuritiesCompanyCode"]
        cap = _num(r["Close"]) * _num(r["Capitals"])
        if _common(c) and cap > 0:
            ot.append({"symbol": f"{c}.TWO", "name": r["CompanyName"], "market": "上櫃", "cap": cap,
                       "industry": TPEX_INDUSTRY.get(c)})
    tw.sort(key=lambda r: -r["cap"])
    ot.sort(key=lambda r: -r["cap"])
    return tw[:n_twse] + ot[:n_tpex]


def fetch():
    return rank(_get(TWSE_PROFILE), _get(TWSE_DAILY), _get(TPEX_DAILY))


def parse_official(text):
    """官方清單 PDF 的文字 → (上市代號 list, 上櫃代號 list)。"""
    i = text.index("上櫃")
    codes = lambda t: [c for c in re.findall(r"(?<![0-9])([0-9]{4})(?![0-9])", t) if not c.startswith("0")]
    tw, ot = codes(text[:i]), codes(text[i:])
    tw = [c for c in tw if c not in ("2026",)]
    return list(dict.fromkeys(tw)), list(dict.fromkeys(ot))


def official():
    from pypdf import PdfReader
    text = "\n".join(p.extract_text() or "" for p in PdfReader(str(OFFICIAL_PDF)).pages)
    tw, ot = parse_official(text)
    if (len(tw), len(ot)) != (100, 50):
        raise ValueError(f"官方清單解析結果 上市 {len(tw)} / 上櫃 {len(ot)},應為 100 / 50")
    allr = {r["symbol"]: r for r in rank(_get(TWSE_PROFILE), _get(TWSE_DAILY), _get(TPEX_DAILY),
                                         n_twse=10000, n_tpex=10000)}
    rows = []
    for c, suf, mk in [(c, "TW", "上市") for c in tw] + [(c, "TWO", "上櫃") for c in ot]:
        r = allr.get(f"{c}.{suf}")
        if r is None:
            raise ValueError(f"{c}.{suf} 查不到最新市值")
        rows.append(r)
    rows.sort(key=lambda r: (r["market"] != "上市", -r["cap"]))
    return rows


def load():
    """讀 data/universe.json;回傳 list[dict]。"""
    return json.loads(FILE.read_text(encoding="utf-8"))["stocks"]


def asof():
    """data/universe.json 的市值是哪一天抓的(市值用的是這天之前最後一個收盤價)。"""
    try:
        return json.loads(FILE.read_text(encoding="utf-8")).get("asof")
    except Exception:
        return None


def symbols():
    return [r["symbol"] for r in load()]


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    own = "--rank" in sys.argv
    rows = fetch() if own else official()
    DATA.mkdir(exist_ok=True)
    src = "TWSE/TPEx OpenAPI 市值排名" if own else "官方 150 檔清單(2026-07-31 基準);市值為最新收盤"
    FILE.write_text(json.dumps({"asof": date.today().isoformat(), "source": src,
                                "stocks": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(r["cap"] for r in rows)
    print(f"股票池 {len(rows)} 檔(上市 {sum(r['market'] == '上市' for r in rows)}、"
          f"上櫃 {sum(r['market'] == '上櫃' for r in rows)}),總市值 {total / 1e12:.1f} 兆")
    for r in rows[:10]:
        print(f"  {r['symbol']:<10}{r['name']:<8}{r['cap'] / total * 100:5.1f}%")
    print(f"寫入 {FILE}")


if __name__ == "__main__":
    main()
