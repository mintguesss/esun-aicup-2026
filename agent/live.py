"""即時儀表板(家裡電腦常駐,手機/平板用 Tailscale 連):盤中用證交所即時報價估算淨值、今天漲跌、和 0050 比。

    pythonw -m agent.live          # 只聽 127.0.0.1:8790,由 `tailscale serve` 轉給 tailnet 裡的裝置

估算方式:最新一份平台資料包的持股 × 即時價 + 現金。平台收盤後才結算,所以當天有委託時先自己估:
用盤中成交量加權均價當成交價、扣掉實際交易成本(10/27 實測買進約 1.43%,賣出再加 0.3% 證交稅),
算出成交後的持股和現金再乘即時價;平台名次只有後台看得到,記在 data/rank.json(使用者截圖給 Claude 校正)。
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


ETF = "00981A"                     # 主動統一台股增長:同為主動式台股 ETF,拿來對照


def etf_base():
    """00981A 在第一個交易日前最後一個收盤(Yahoo 原始收盤,和 MIS 即時價同口徑),存檔後不再抓。"""
    f = DATA / "etf_base.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))["close"]
    import yfinance as yf
    d = yf.download(f"{ETF}.TW", end=FIRST_DAY, period="1mo", progress=False, auto_adjust=False)
    c = d["Close"].squeeze()
    c = c[d["Volume"].squeeze() > 0]                      # 颱風假那根成交量 0 的不算
    v = float(c.iloc[-1])
    f.write_text(json.dumps({"code": ETF, "date": str(c.index[-1].date()), "close": v}), encoding="utf-8")
    return v


_intra = {"t": 0.0, "data": None}


def intraday(codes, force=False):
    """今天的 5 分鐘線(Yahoo,約延遲幾分鐘):{代號: [(HH:MM, 收盤)]}。5 分鐘快取;今天還沒開盤就回傳空的。"""
    if not force and _intra["data"] is not None and time.time() - _intra["t"] < 300:
        return _intra["data"]
    import yfinance as yf
    sym = {r["symbol"].split(".")[0]: r["symbol"] for r in universe.load()}
    tick = {c: sym.get(c, f"{c}.TW") for c in codes}
    out, vw = {}, {}
    try:
        df = yf.download(list(tick.values()), period="1d", interval="5m", progress=False, auto_adjust=False,
                         group_by="ticker", threads=True)
        today = str(date.today())
        for c, s in tick.items():
            try:
                x = df[s][["Close", "Volume"]].dropna()
            except KeyError:
                continue
            x = x[[str(i.date()) == today for i in x.index]]
            out[c] = [(i.strftime("%H:%M"), round(float(v), 4)) for i, v in x["Close"].items()]
            if x["Volume"].sum() > 0:
                vw[c] = float((x["Close"] * x["Volume"]).sum() / x["Volume"].sum())
    except Exception as e:
        print(f"[warn] 盤中 5 分鐘線失敗:{e}", flush=True)
    _intra.update(t=time.time(), data=out, vwap=vw)
    return out


COST_BUY, COST_SELL = 0.01426, 0.01426 + 0.003      # 10/27 實測:成交金額以外的現金減少約 1.43%


def pending_orders(as_of, session):
    """今天(結算日之後的交易日)要成交、平台還沒結算的委託;沒有就回傳空的。"""
    if not as_of or str(session) <= as_of:
        return []
    f = dplan_file(session)
    return json.loads(f.read_text(encoding="utf-8")).get("orders", []) if f else []


def apply_orders(orders, hold, cash, px):
    """用估計成交價 px 把委託套到持股上:回傳(新持股 {代號: 股數}, 新現金, {代號: 今天現金流})。"""
    sh = {c: n for c, (n, _) in hold.items()}
    flow = {}
    for o in sorted(orders, key=lambda o: o["side"] != "SELL"):
        c, n, p = o["ticker"], int(o["shares"]), px.get(o["ticker"])
        if not p:
            continue
        if o["side"] == "SELL":
            n = min(n, sh.get(c, 0))
            v = n * p * (1 - COST_SELL)
            sh[c] = sh.get(c, 0) - n
        else:
            v = -n * p * (1 + COST_BUY)
            sh[c] = sh.get(c, 0) + n
        cash += v
        flow[c] = flow.get(c, 0.0) + v
    return sh, cash, flow


def intraday_series(intra, hold, cash, nav0, prev, live):
    """用 5 分鐘線重建今天的淨值走勢:[[HH:MM, 我們, 0050, 00981A], ...](漲跌,相對前一天結算)。"""
    times = sorted({hm for v in intra.values() for hm, _ in v})
    if not times:
        return []
    last = {c: prev.get(c) for c in list(hold) + ["0050", ETF]}
    by = {c: dict(v) for c, v in intra.items()}
    out = []
    for hm in times:
        for c in last:
            if hm in by.get(c, {}):
                last[c] = by[c][hm]
        nav = cash + sum(n * (last[c] or close) for c, (n, close) in hold.items())
        rel = lambda c: (last[c] / prev[c] - 1) if last.get(c) and prev.get(c) else 0
        out.append([hm, round(nav / nav0 - 1, 6), round(rel("0050"), 6), round(rel(ETF), 6)])
    # 最後補一點即時價(Yahoo 少了尾盤集合競價那段)
    hm = min(datetime.now().strftime("%H:%M"), "13:30")
    if live and hm > out[-1][0]:
        out.append([hm] + live)
    return out


_BASE = None
_EBASE = None
_NAMES = None


def snapshot(force=False):
    global _BASE, _EBASE, _NAMES
    with _lock:
        if not force and _cache["data"] and time.time() - _cache["t"] < CACHE_S:
            return _cache["data"]
        if _NAMES is None:
            _NAMES = {r["symbol"].split(".")[0]: r["name"] for r in universe.load()}
        if _BASE is None:
            _BASE = bench_base()
        if _EBASE is None:
            try:
                _EBASE = etf_base()
            except Exception as e:
                print(f"[warn] {ETF} 基準價失敗:{e}", flush=True)
        as_of, cash, nav0, hold = settlement()
        now = datetime.now()
        orders = pending_orders(as_of, last_session(now))
        codes = list(dict.fromkeys(list(hold) + [o["ticker"] for o in orders]))
        q = daily._mis_quotes(codes + ["0050", ETF])
        intra = intraday(codes + ["0050", ETF], force) if daily.trading(now.date()) else {}
        for c in codes:                                       # 新買進的股票沒有前一天結算價,用即時報價的昨收
            if c not in hold and c in q:
                hold[c] = (0, q[c][1])
        sh, flow, est = {c: n for c, (n, _) in hold.items()}, {}, None
        if orders:
            fill = {c: _intra.get("vwap", {}).get(c) or (q[c][0] if c in q else None) for c in codes}
            sh, cash, flow = apply_orders(orders, hold, cash, fill)
            est = {"orders": len(orders), "fill": {c: round(v, 2) for c, v in fill.items() if v}}
        rows, mv = [], 0.0
        for c, (n0, close) in hold.items():
            n = sh.get(c, 0)
            if not n and not n0:
                continue
            px = q.get(c, (close, close))[0]
            mv += n * px
            rows.append({"code": c, "name": _NAMES.get(c, c), "shares": n, "prev_shares": n0, "price": px,
                         "close": close, "chg": px / close - 1, "pnl": n * px - n0 * close + flow.get(c, 0.0),
                         "live": c in q})
        nav = cash + mv
        for r in rows:
            r["weight"] = r["shares"] * r["price"] / nav
        rows.sort(key=lambda r: -r["weight"])
        b, e = q.get("0050"), q.get(ETF)
        prev = {c: close for c, (n, close) in hold.items()}
        for c, v in (("0050", b), (ETF, e)):
            if v:
                prev[c] = v[1]
        for r in rows:
            r["spark"] = [p for _, p in intra.get(r["code"], [])] + [r["price"]]
        rk = json.loads((DATA / "rank.json").read_text(encoding="utf-8")) if (DATA / "rank.json").exists() else []
        d = {"time": now.strftime("%m/%d %H:%M:%S"), "as_of": as_of, "nav": nav, "nav0": nav0, "cash": cash,
             "day": nav / nav0 - 1, "cum": nav / 1e9 - 1,
             "bench_day": b[0] / b[1] - 1 if b else None, "bench_cum": b[0] / _BASE - 1 if b else None,
             "etf_day": e[0] / e[1] - 1 if e else None, "etf_cum": e[0] / _EBASE - 1 if e and _EBASE else None,
             "rows": rows, "missing": sum(1 for r in rows if not r["live"]), "rank": rk[-1] if rk else None, "est": est,
             "trading": daily.trading(now.date()), "session": str(last_session(now)),
             # 各項資料的時間:App 上顯示,看得出哪些是即時、哪些在等平台
             "updated": {"quote": now.strftime("%m/%d %H:%M:%S"),
                         "intraday": datetime.fromtimestamp(_intra["t"]).strftime("%m/%d %H:%M") if intra else None,
                         "settle": as_of, "rank": rk[-1].get("fetched") if rk else None}}
        after = {c: (sh.get(c, 0), close) for c, (_, close) in hold.items()}
        d["series"] = intraday_series(intra, after, cash, nav0, prev, [round(d["day"], 6), round(d["bench_day"] or 0, 6),
                                                                      round(d["etf_day"] or 0, 6)]) or series(now.date())
        _cache.update(t=time.time(), data=d)
        return d


def last_session(now):
    """即時價對應的交易日:交易日 09:00 後是今天,否則是上一個交易日。"""
    d = now.date()
    if daily.trading(d) and now.hour >= 9:
        return d
    d -= timedelta(days=1)
    while not daily.trading(d):
        d -= timedelta(days=1)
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
                s.append([now.strftime("%H:%M"), round(d["day"], 6), round(d["bench_day"] or 0, 6),
                          round(d["etf_day"] or 0, 6)])
                (LIVE / f"{now.date()}.json").write_text(json.dumps(s), encoding="utf-8")
            except Exception as e:
                print(f"[warn] 取樣失敗:{e}", flush=True)
        time.sleep(60 - datetime.now().second)


CHECK = DATA / "checklist.json"
_job = {"state": "idle", "msg": "", "trade_date": None}


def next_trade_date(now=None):
    """要準備的交易日:交易日 08:55 前是今天,之後是下一個交易日。"""
    now = now or datetime.now()
    d = now.date()
    if not (daily.trading(d) and (now.hour, now.minute) < (8, 55)):
        d += timedelta(days=1)
        while not daily.trading(d):
            d += timedelta(days=1)
    return d


def dplan_file(td):
    from .dplan import team_id
    p = ROOT / "out" / str(td) / f"D-Plan_{team_id()}_{td}.json"
    return p if p.exists() else None


def has_pack(td):
    for f in (ROOT / "inbox").glob(f"DataPack_*_{td}_*.json"):
        if "推定" not in f.name:
            return True
    return False


def tasks():
    """今天的待辦:哪些是電腦自己判斷完成,哪些要使用者打勾(存在 data/checklist.json,手機平板共用)。"""
    td = next_trade_date()
    open_at = td - timedelta(days=1)
    w = f"{open_at:%m/%d} 19:30 ~ {td:%m/%d} 08:55"
    marks = json.loads(CHECK.read_text(encoding="utf-8")).get(str(td), {}) if CHECK.exists() else {}
    first = str(td) == FIRST_DAY
    pack = has_pack(td) or first
    plan = dplan_file(td)
    items = [
        {"key": "pack", "when": f"{open_at:%m/%d} 19:00 後", "auto": True, "done": pack,
         "text": "第一天不用資料包(電腦已推定)" if first else "競技場「文件繳交」→「下載資料包」,在下面「上傳資料包」選那個檔案"},
        {"key": "plan", "when": "上傳後 3~5 分鐘", "auto": True, "done": bool(plan),
         "text": "電腦產生 D-Plan、跑完檢核(自動)"},
        {"key": "submit", "when": w, "auto": False, "done": bool(marks.get("submit")),
         "text": "下載 D-Plan → 競技場「每日上傳」→ 看到全數通過 → 按「送出繳交」"},
        {"key": "record", "when": f"{td:%m/%d} 09:00 後", "auto": False, "done": bool(marks.get("record")),
         "text": "競技場「繳交紀錄」確認有這一筆"},
        {"key": "rank", "when": "有空時", "auto": False, "done": bool(marks.get("rank")),
         "text": "投組儀表板(名次、累積報酬)截圖給 Claude 校正"},
    ]
    return {"trade_date": str(td), "window": w, "items": items, "dplan": plan.name if plan else None, "job": _job}


def run_dplan(td):
    _job.update(state="running", msg="產生 D-Plan 中(交易所資料還沒更新的話,每 15 分鐘重試)", trade_date=td)
    try:
        daily.dplan_job()
        ok = dplan_file(td) is not None
        _job.update(state="done" if ok else "error", msg="D-Plan 已產生,檢核通過" if ok else "沒有產生 D-Plan,看推播的原因")
    except BaseException as e:                       # dplan_job 失敗時 sys.exit(1)
        _job.update(state="error", msg=f"產生失敗({type(e).__name__}),推播有原因")


def platform_result(j):
    """排程任務把資料包上傳競技場後回報檢核結果,推播告訴使用者要不要去按送出。"""
    td = j.get("trade_date") or str(next_trade_date())
    md = td[5:].replace("-", "/")
    if j.get("ok"):
        # 競技場的上傳檢核只存在當下那個網頁,換頁就沒了;所以這裡只是預檢,使用者要自己再上傳一次才能送出
        daily.push(f"{md} 的 D-Plan 已自動下載資料包、產生,並在競技場預先檢核全數通過。\n"
                   f"👉 你要做:App「今天」分頁下載 D-Plan(或用剛剛推播的附件),到競技場「文件繳交」上傳後按「送出繳交」。"
                   f"繳交時間 {daily.window(td)}。", "AI CUP 請上傳並送出")
    else:
        daily.push(f"{md} 的 D-Plan 自動上傳沒完成:{j.get('text', '原因不明')}\n"
                   f"👉 你要做:打開 App「今天」分頁照步驟手動處理。繳交時間 {daily.window(td)}。", "AI CUP 自動上傳失敗")
    return {"ok": True}


class H(BaseHTTPRequestHandler):
    def send(self, body, ctype="application/json", code=200, extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            if self.path.startswith("/api"):
                return self.send(snapshot(force="force" in self.path))
            if self.path.startswith("/tasks"):
                return self.send(tasks())
            if self.path.startswith("/stats"):
                from .stats import build
                return self.send(build(snapshot()))
            if self.path.startswith("/bridge"):
                return self.send((Path(__file__).parent / "bridge.html").read_bytes(), "text/html")
            if self.path.startswith("/dplan"):
                p = dplan_file(next_trade_date())
                if not p:
                    return self.send({"error": "還沒有 D-Plan"}, code=404)
                return self.send(p.read_bytes(), "application/json", extra={
                    "Content-Disposition": f'attachment; filename="{p.name}"'})
        except Exception as e:
            return self.send({"error": str(e)}, code=500)
        name = self.path.lstrip("/").split("?")[0]
        types = {".png": "image/png", ".js": "text/javascript", ".webmanifest": "application/manifest+json"}
        p = STATIC / name
        if name and p.suffix in types and p.parent == STATIC and p.exists():
            return self.send(p.read_bytes(), types[p.suffix])
        self.send(PAGE.read_bytes(), "text/html")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            return self.send({"error": "檔案太大"}, code=413)
        raw = self.rfile.read(n)
        if self.path.startswith("/check"):
            j = json.loads(raw)
            data = json.loads(CHECK.read_text(encoding="utf-8")) if CHECK.exists() else {}
            data.setdefault(j["trade_date"], {})[j["key"]] = bool(j["done"])
            CHECK.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            return self.send(tasks())
        if self.path.startswith("/upload"):
            from .dplan import team_id
            try:
                j = json.loads(raw.decode("utf-8-sig"))
            except Exception:
                return self.send({"error": "不是 JSON,請選競技場下載的資料包"}, code=400)
            team = team_id()
            if j.get("doc_type") != "DataPack" or j.get("team_id") != team:
                return self.send({"error": f"不是我們隊的資料包(類型 {j.get('doc_type')}、隊伍 {j.get('team_id')})"}, code=400)
            if _job["state"] == "running":
                return self.send({"error": "上一份還在產生中,等一下再傳"}, code=409)
            (ROOT / "inbox").mkdir(exist_ok=True)
            dst = ROOT / "inbox" / f"DataPack_{team}_{j['trade_date']}_{j.get('generated_at', '').replace(':', '')[:19]}.json"
            dst.write_bytes(raw)
            threading.Thread(target=run_dplan, args=(j["trade_date"],), daemon=True).start()
            return self.send({"ok": f"收到 {j['trade_date']} 的資料包(結算日 {j.get('as_of_date')}),開始產生 D-Plan"})
        if self.path.startswith("/rank"):
            from .rank import update
            return self.send({"ok": update(json.loads(raw))})
        if self.path.startswith("/result"):
            return self.send(platform_result(json.loads(raw)))
        self.send({"error": "not found"}, code=404)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    # Windows 的 SO_REUSEADDR 會讓第二個程序也綁得上同一個埠(排程每 10 分鐘就多開一個);改用獨占
    allow_reuse_address = False

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


PAGE = Path(__file__).with_name("live.html")
STATIC = Path(__file__).with_name("live_static")


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    try:
        srv = Server(("127.0.0.1", PORT), H)
    except OSError:
        print(f"埠 {PORT} 已在使用(已經在跑了)")
        return
    threading.Thread(target=sampler, daemon=True).start()
    print(f"即時儀表板:http://127.0.0.1:{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
