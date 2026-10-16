"""研究用的另類資料(只用來回測與產生訊號,存在 cache/,不上 GitHub;下載可中斷、重跑會接續)。

  月營收:公開資訊觀測站 t21sc03(每月一檔,上市 sii / 上櫃 otc),每月 10 日前公布
  三大法人:證交所 T86(上市)、櫃買 dailyTrade(上櫃),每日一檔

    python -m agent.altdata revenue     下載 10 年月營收 → cache/revenue.pkl
    python -m agent.altdata flows       下載 10 年每日投信/外資買賣超 → cache/flows.pkl
"""
import json
import re
import sys
import threading
import time
import urllib.request
from datetime import date

import pandas as pd

from . import prices as P
from . import universe
from .paths import CACHE

REV_URL = "https://mopsov.twse.com.tw/nas/t21/{mk}/t21sc03_{y}_{m}_0.html"
T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86?date={d}&selectType=ALLBUT0999&response=json"
TPEX_URL = "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={d}&response=json"
RAW = CACHE / "alt"


def _get(url, enc="utf-8", tries=4, wait=3):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for k in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode(enc, errors="replace")
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(wait * (k + 1))


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return None


# ------------------------------------------------------------------ 月營收
def revenue(start=(2016, 1)):
    """回傳 DataFrame(index = 資料月份(月底), columns = 4 碼代號, 值 = 當月營收 千元)。"""
    RAW.mkdir(parents=True, exist_ok=True)
    rows = {}
    y, m = start
    today = date.today()
    while (y, m) < (today.year, today.month):
        for mk in ("sii", "otc"):
            f = RAW / f"rev_{mk}_{y}_{m:02d}.html"
            recent = (today.year * 12 + today.month) - (y * 12 + m) <= 2     # 最近兩個月:可能還沒公布完,每次重抓
            if recent and f.exists() and time.time() - f.stat().st_mtime > 6 * 3600:
                f.unlink()
            if not f.exists():
                try:
                    f.write_text(_get(REV_URL.format(mk=mk, y=y - 1911, m=m), enc="big5"), encoding="utf-8")
                except Exception as e:
                    print(f"[warn] 營收 {mk} {y}-{m}: {e}")
                    continue
                time.sleep(0.5)
            html = f.read_text(encoding="utf-8")
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
                cells = [re.sub(r"<[^>]+>|&nbsp;", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
                if len(cells) >= 3 and re.fullmatch(r"[0-9]{4}", cells[0]) and _num(cells[2]) is not None:
                    rows.setdefault(pd.Timestamp(y, m, 1) + pd.offsets.MonthEnd(0), {})[cells[0]] = _num(cells[2])
        m += 1
        if m > 12:
            y, m = y + 1, 1
    df = pd.DataFrame(rows).T.sort_index()
    pd.to_pickle(df, CACHE / "revenue.pkl")
    return df


# ------------------------------------------------------------------ 三大法人
def _flows_one(kind, days, codes):
    out = {}
    for d in days:
        f = RAW / f"{kind}_{d:%Y%m%d}.json"
        if not f.exists():
            url = T86_URL.format(d=f"{d:%Y%m%d}") if kind == "t86" else TPEX_URL.format(d=f"{d:%Y/%m/%d}".replace("/", "%2F"))
            try:
                txt = _get(url)
                json.loads(txt)
                f.write_text(txt, encoding="utf-8")
            except Exception as e:
                print(f"[warn] {kind} {d.date()}: {type(e).__name__}", flush=True)
                time.sleep(10)
                continue
            time.sleep(3.2 if kind == "t86" else 1.2)       # 證交所限制下載頻率,太快會被暫時封鎖
        j = json.loads(f.read_text(encoding="utf-8"))
        if kind == "t86":
            fields, data = j.get("fields", []), j.get("data", [])
            if not data:
                continue
            fi = {k: i for i, k in enumerate(fields)}
            it, fo = fi.get("投信買賣超股數"), fi.get("外陸資買賣超股數(不含外資自營商)")
        else:
            t = (j.get("tables") or [{}])[0]
            data, it, fo = t.get("data", []), 13, 4      # 上櫃:4 = 外資(不含自營)買賣超、13 = 投信買賣超
        for r in data:
            c = str(r[0]).strip()
            if c in codes:
                out[(d, c)] = (_num(r[it]) if it is not None else None, _num(r[fo]) if fo is not None else None)
    return out


def flows(start="2016-01-01"):
    """回傳 dict:{"trust": DataFrame(日期 × 代號, 投信買賣超股數), "foreign": 同上(外資)}。"""
    RAW.mkdir(parents=True, exist_ok=True)
    cal = P.calendar(P.load())
    cal = cal[cal >= pd.Timestamp(start)]
    uni = universe.load()
    tw = {r["symbol"].split(".")[0] for r in uni if r["symbol"].endswith(".TW")}
    ot = {r["symbol"].split(".")[0] for r in uni if r["symbol"].endswith(".TWO")}
    res = {}
    th = [threading.Thread(target=lambda k=k, c=c: res.update({k: _flows_one(k, cal, c)})) for k, c in (("t86", tw), ("tpex", ot))]
    for t in th:
        t.start()
    for t in th:
        t.join()
    allr = {**res.get("t86", {}), **res.get("tpex", {})}
    s = pd.Series(allr)
    trust = pd.Series({k: v[0] for k, v in allr.items()}).unstack()
    foreign = pd.Series({k: v[1] for k, v in allr.items()}).unstack()
    out = {"trust": trust.sort_index(), "foreign": foreign.sort_index()}
    pd.to_pickle(out, CACHE / "flows.pkl")
    return out


FINMIND = ("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInstitutionalInvestorsBuySell"
           "&data_id={c}&start_date=2016-01-01&end_date={end}")


def flows_finmind():
    """改用 FinMind 公開 API(一次一檔、10 年;不用金鑰,每小時約 300 次上限)。證交所逐日下載太慢會被限速。"""
    RAW.mkdir(parents=True, exist_ok=True)
    codes = [r["symbol"].split(".")[0] for r in universe.load()]
    trust, foreign = {}, {}
    for i, c in enumerate(codes):
        f = RAW / f"finmind_{c}.json"
        if not f.exists():
            txt = _get(FINMIND.format(c=c, end=date.today()), tries=4, wait=20)
            if json.loads(txt).get("msg") != "success":
                print(f"[warn] FinMind {c}: {json.loads(txt).get('msg')}", flush=True)
                time.sleep(60)
                continue
            f.write_text(txt, encoding="utf-8")
            time.sleep(1.5)
        for x in json.loads(f.read_text(encoding="utf-8"))["data"]:
            net = (x.get("buy") or 0) - (x.get("sell") or 0)
            if x["name"] == "Investment_Trust":
                trust[(x["date"], c)] = net
            elif x["name"] == "Foreign_Investor":
                foreign[(x["date"], c)] = net
        if (i + 1) % 25 == 0:
            print(f"  {i + 1}/{len(codes)}", flush=True)
    out = {"trust": pd.Series(trust).unstack().sort_index(), "foreign": pd.Series(foreign).unstack().sort_index()}
    for k in out:
        out[k].index = pd.to_datetime(out[k].index)
    pd.to_pickle(out, CACHE / "flows.pkl")
    return out


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    what = sys.argv[1] if len(sys.argv) > 1 else "revenue"
    t0 = time.time()
    if what == "revenue":
        df = revenue()
        print(f"月營收:{df.shape[0]} 個月 × {df.shape[1]} 檔,{time.time() - t0:.0f} 秒")
    else:
        out = flows_finmind()
        print(f"法人:{out['trust'].shape},{time.time() - t0:.0f} 秒")


if __name__ == "__main__":
    main()
