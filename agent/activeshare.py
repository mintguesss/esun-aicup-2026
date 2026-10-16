"""主動投資比率(Active Share)檢查:競賽辦法六(十三)。

我們的前 15 大持股 vs 每一檔主動型 ETF(official/主動型ETF列表_v1.pdf,30 檔)的前 15 大持股:
    Active Share = 1/2 × Σ|W(我們) − W(ETF)|
不得小於 15%;連續 2 個交易日小於 15% 主辦方可直接取消資格。

官方沒有寫權重要不要在前 15 大內重新正規化,所以兩種都算、取較低者(較保守):
  raw  = 直接用佔淨值比例
  norm = 前 15 大各自重新加總成 100%
持股資料:MoneyDJ 各 ETF「持股明細」頁(投信每日公告),快取在 cache/active_etf_<日期>.json。

    python -m agent.activeshare            抓最新持股並用 out/ 最近一份 D-Plan 的委託後持股試算
"""
import json
import re
import sys
import time
import urllib.request
from datetime import date

from .paths import CACHE, ROOT

PDF = ROOT / "official" / "主動型ETF列表_v1.pdf"
URL = "https://www.moneydj.com/ETF/X/Basic/Basic0007.xdjhtm?etfid={}.TW"
LIMIT, WARN = 0.15, 0.20
ROW = re.compile(r">([^<>]+)\(([0-9A-Z]{4,6})\.(TW|TWO)\)</a></td><td class=\"col06\">([0-9.]+)</td>")


def etf_list():
    from pypdf import PdfReader
    text = "\n".join(p.extract_text() or "" for p in PdfReader(str(PDF)).pages)
    return list(dict.fromkeys(re.findall(r"\b(00[0-9]{3}A)\b", text)))


def parse(html):
    """持股明細表 → {代號: 佔淨值比例},依權重由大到小。只取台股(.TW/.TWO)。"""
    i = html.find("持股明細")
    rows = ROW.findall(html[i:] if i >= 0 else html)
    out = {}
    for _, code, _, w in rows:
        out[code] = out.get(code, 0) + float(w) / 100
    m = re.search(r"持股明細.*?資料日期：([0-9/]+)", html, re.S)
    return dict(sorted(out.items(), key=lambda kv: -kv[1])), (m.group(1).replace("/", "-") if m else None)


def fetch(etfs=None, use_cache=True):
    """{ETF: {"date": 資料日期, "w": {代號: 權重}}}。抓不到的 ETF 不列入(並印警告)。"""
    f = CACHE / f"active_etf_{date.today()}.json"
    if use_cache and f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    out = {}
    for e in etfs or etf_list():
        try:
            req = urllib.request.Request(URL.format(e), headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                w, d = parse(r.read().decode("utf-8", errors="ignore"))
            out[e] = {"date": d, "w": w}
        except Exception as ex:
            print(f"[warn] {e} 持股抓取失敗:{type(ex).__name__}")
        time.sleep(0.5)
    CACHE.mkdir(exist_ok=True)
    f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def active_share(ours, theirs, n=15, listed=10):
    """ours / theirs:{代號: 佔淨值比例}。回傳 (raw, norm)。
    資料來源只列前 listed 大:對方第 listed+1 ~ n 名未知,保守假設剛好是我們持有、但不在對方名單內的股票,
    權重最多等於對方第 listed 名(這樣算出的 Active Share 只會偏低)。"""
    a = dict(sorted(ours.items(), key=lambda kv: -kv[1])[:n])
    b = dict(sorted(theirs.items(), key=lambda kv: -kv[1])[:n])
    if len(b) >= listed and len(b) < n:
        cap = min(b.values())
        for k in [k for k in a if k not in b][:n - len(b)]:
            b[k] = min(a[k], cap)
    keys = set(a) | set(b)
    raw = 0.5 * sum(abs(a.get(k, 0) - b.get(k, 0)) for k in keys)
    sa, sb = sum(a.values()) or 1, sum(b.values()) or 1
    norm = 0.5 * sum(abs(a.get(k, 0) / sa - b.get(k, 0) / sb) for k in keys)
    return raw, norm


def check(ours, holdings=None):
    """ours:{4 碼代號: 權重}。回傳 (錯誤 list, 警告 list, 最低的 (ETF, AS))。"""
    holdings = holdings if holdings is not None else fetch()
    errs, warns, worst = [], [], (None, 1.0)
    if not holdings:
        return errs, ["抓不到主動型 ETF 持股,今天沒有檢查 Active Share"], worst
    for e, h in holdings.items():
        if not h["w"]:
            continue
        a = min(active_share(ours, h["w"]))
        if a < worst[1]:
            worst = (e, a)
        if a < LIMIT:
            errs.append(f"和 {e} 的 Active Share {a:.1%} < 15%(連續 2 天會被取消資格)")
        elif a < WARN:
            warns.append(f"和 {e} 的 Active Share {a:.1%},接近 15% 下限")
    return errs, warns, worst


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    h = fetch(use_cache=False)
    print(f"抓到 {len(h)} 檔主動型 ETF 持股:" + "、".join(f"{e}({v['date']},{len(v['w'])} 檔台股)" for e, v in h.items()))
    plans = sorted((ROOT / "out").glob("*/D-Plan_*.json"))
    if not plans:
        return
    doc = json.loads(plans[-1].read_text(encoding="utf-8"))
    ours = {}
    for o in doc["orders"]:
        ours[o["ticker"]] = ours.get(o["ticker"], 0) + (1 if o["side"] == "BUY" else -1) * o["shares"]
    print(f"(用 {plans[-1].name} 的委託試算需要價格,請改用 dplan 的檢核結果)")


if __name__ == "__main__":
    main()
