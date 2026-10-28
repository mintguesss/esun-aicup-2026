"""即時儀表板(家裡電腦常駐,手機/平板用 Tailscale 連):盤中用證交所即時報價估算淨值、今天漲跌、和 0050 比。

    pythonw -m agent.live          # 只聽 127.0.0.1:8790,由 `tailscale serve` 轉給 tailnet 裡的裝置

估算方式:最新一份平台資料包的持股 × 即時價 + 現金。當天委託以當日均價成交,成交本身不改變淨值,
所以用前一天結算的持股估算就很接近;平台名次只有後台看得到,記在 data/rank.json(使用者截圖給 Claude 校正)。
"""
import json
import sys
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import daily
from . import universe
from .dplan import FIRST_DAY
from .paths import DATA, ROOT

PORT = 8790
LIVE = DATA / "live"
CACHE_S = 15                      # 報價快取:證交所 MIS 有流量限制,多台裝置同時看也只查一次
_lock = threading.Lock()
_cache = {"t": 0.0, "data": None}


def settlement():
    """最新一份平台資料包(as_of_date 最新):(as_of, 現金, 淨值, {代號: (股數, 收盤)})。第一天之前回傳全現金。"""
    best = None
    for f in (ROOT / "inbox").glob("*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if j.get("doc_type") != "DataPack" or j.get("_note") or not j.get("as_of_date") or not j.get("account"):
            continue
        if best is None or j["as_of_date"] > best["as_of_date"]:
            best = j
    if best is None:
        return None, 1e9, 1e9, {}
    a = best["account"]
    hold = {h["code"]: (h["shares"], float(h["close_price"])) for h in best["holdings"] if h.get("shares")}
    return best["as_of_date"], float(a["cash"]), float(a["nav_tradable"]), hold


def bench_base():
    """0050 在第一個交易日前最後一個收盤(Yahoo 快取)。"""
    from . import prices as P
    c = P.load()["0050.TW"]["Close"]
    return float(c[c.index < FIRST_DAY].iloc[-1])


_BASE = None
_NAMES = None


def snapshot():
    global _BASE, _NAMES
    with _lock:
        if _cache["data"] and time.time() - _cache["t"] < CACHE_S:
            return _cache["data"]
        if _NAMES is None:
            _NAMES = {r["symbol"].split(".")[0]: r["name"] for r in universe.load()}
        if _BASE is None:
            _BASE = bench_base()
        as_of, cash, nav0, hold = settlement()
        q = daily._mis_quotes(list(hold) + ["0050"])
        rows, mv = [], 0.0
        for c, (n, close) in hold.items():
            px = q.get(c, (close, close))[0]
            mv += n * px
            rows.append({"code": c, "name": _NAMES.get(c, c), "shares": n, "price": px, "close": close,
                         "chg": px / close - 1, "pnl": n * (px - close), "live": c in q})
        nav = cash + mv
        for r in rows:
            r["weight"] = r["shares"] * r["price"] / nav
        rows.sort(key=lambda r: -r["weight"])
        b = q.get("0050")
        rk = json.loads((DATA / "rank.json").read_text(encoding="utf-8")) if (DATA / "rank.json").exists() else []
        now = datetime.now()
        d = {"time": now.strftime("%m/%d %H:%M:%S"), "as_of": as_of, "nav": nav, "nav0": nav0, "cash": cash,
             "day": nav / nav0 - 1, "cum": nav / 1e9 - 1,
             "bench_day": b[0] / b[1] - 1 if b else None, "bench_cum": b[0] / _BASE - 1 if b else None,
             "rows": rows, "missing": sum(1 for r in rows if not r["live"]), "rank": rk[-1] if rk else None,
             "trading": daily.trading(now.date()), "series": series(now.date())}
        _cache.update(t=time.time(), data=d)
        return d


def series(day):
    f = LIVE / f"{day}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def sampler():
    """交易日 09:00~13:35 每分鐘記一筆(今天淨值漲跌、0050 漲跌),畫盤中走勢用;重開也接得上。"""
    while True:
        now = datetime.now()
        if daily.trading(now.date()) and (9, 0) <= (now.hour, now.minute) <= (13, 35):
            try:
                d = snapshot()
                LIVE.mkdir(parents=True, exist_ok=True)
                s = series(now.date())
                s.append([now.strftime("%H:%M"), round(d["day"], 6), round(d["bench_day"] or 0, 6)])
                (LIVE / f"{now.date()}.json").write_text(json.dumps(s), encoding="utf-8")
            except Exception as e:
                print(f"[warn] 取樣失敗:{e}", flush=True)
        time.sleep(60 - datetime.now().second)


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api"):
            try:
                body, ctype = json.dumps(snapshot(), ensure_ascii=False).encode("utf-8"), "application/json"
            except Exception as e:
                self.send_error(500, str(e))
                return
        else:
            body, ctype = PAGE.read_bytes(), "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


PAGE = Path(__file__).with_name("live.html")


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        print(f"埠 {PORT} 已在使用(已經在跑了)")
        return
    threading.Thread(target=sampler, daemon=True).start()
    print(f"即時儀表板:http://127.0.0.1:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
