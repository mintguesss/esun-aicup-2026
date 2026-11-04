"""每天排程執行的入口:跑完整流程、失敗重試、推播結果到手機(ntfy,比賽專用頻道 AICUP_NTFY_TOPIC,設在 .env)。

    python -m agent.daily              乾跑模式:用 data/paper_state.json,當作已成交(不提交)
    python -m agent.daily --dplan      比賽模式:找資料包 → 產生 D-Plan → 推播「請上傳」(比賽沒有 API,上傳要人按)
    python -m agent.daily --test-push  只送一則測試推播

休市日(今天沒有新的 K 棒)自動跳過。紀錄在 logs/daily_<日期>.log。
"""
import io
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path

from . import run
from .lib.names import code
from .paths import ROOT

# 平日休市(光復節 10/25 遇週日,10/26 週一補假)。初賽 10/27 ~ 11/27 共 24 個交易日。
HOLIDAYS = {date(2026, 10, 26)}
CONTEST = (date(2026, 10, 27), date(2026, 11, 27))


def trading(d):
    return d.weekday() < 5 and d not in HOLIDAYS


def md(s):
    """'2026-10-27' → '10/27'"""
    return s[5:].replace("-", "/")


def window(trade_date):
    """繳交時間:交易日前一個日曆日 19:30 到交易日 08:55。trade_date:date 或 'YYYY-MM-DD'。"""
    d = date.fromisoformat(trade_date) if isinstance(trade_date, str) else trade_date
    return f"{d - timedelta(days=1):%m/%d} 19:30 ~ {d:%m/%d} 08:55"

LOGS = ROOT / "logs"
TRIES, WAIT = 3, 600              # 失敗重試 3 次,每次間隔 10 分鐘(提交時段到 08:55,時間很充裕)


def push(text, title="AI CUP Agent"):
    topic = os.environ.get("AICUP_NTFY_TOPIC")
    if not topic:
        print("[warn] 沒有設定 AICUP_NTFY_TOPIC(.env),不推播")
        return False
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=text.encode("utf-8"),
                                 headers={"Title": title.encode("utf-8").decode("latin-1")})
    for k in range(3):
        try:
            urllib.request.urlopen(req, timeout=20).close()
            return True
        except Exception as e:
            print(f"[warn] 推播失敗({k + 1}/3):{e}")
            time.sleep(5)
    return False


def push_file(path, message, title="AI CUP Agent"):
    """把檔案當附件推到手機(ntfy.sh 附件約保留幾小時,所以重要時刻要重送)。"""
    import urllib.parse
    topic = os.environ.get("AICUP_NTFY_TOPIC")
    if not topic:
        print("[warn] 沒有設定 AICUP_NTFY_TOPIC(.env),不推播")
        return False
    q = urllib.parse.urlencode({"filename": Path(path).name, "title": title, "message": message})
    req = urllib.request.Request(f"https://ntfy.sh/{topic}?{q}", data=Path(path).read_bytes(), method="PUT")
    for k in range(3):
        try:
            urllib.request.urlopen(req, timeout=30).close()
            return True
        except Exception as e:
            print(f"[warn] 附件推播失敗({k + 1}/3):{e}")
            time.sleep(5)
    return False


def backup(note):
    """把當天的紀錄(data/、out/、inbox/、archive/)commit 並推上 GitHub;沒設定 remote 就略過。失敗只警告,不影響繳交。"""
    import subprocess

    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    try:
        url = git("remote", "get-url", "origin")
        if url.returncode != 0:
            return False
        # 防呆:repo 若是公開的就不推(比賽禁止分享程式碼)。未登入查得到 = 公開
        m = re.search(r"github\.com[/:]([^/]+)/([^/.]+)", url.stdout)
        if m:
            try:
                with urllib.request.urlopen(f"https://api.github.com/repos/{m[1]}/{m[2]}", timeout=20) as r:
                    if not json.loads(r.read()).get("private", False):
                        print("[warn] GitHub repo 是公開的,不推送;請到 repo Settings 改成 Private")
                        push("GitHub repo 目前是公開的,自動備份已暫停。請到 repo 的 Settings → Danger Zone 改成 Private。",
                             "AI CUP 備份暫停")
                        return False
            except urllib.error.HTTPError as e:
                if e.code != 404:                       # 404 = 私人(未登入看不到),正常
                    raise
        git("add", "data", "out", "inbox", "archive", "DASHBOARD.md")
        if git("diff", "--cached", "--quiet").returncode == 0:
            return True
        git("commit", "-m", f"daily: {note}")
        r = git("push")
        if r.returncode != 0:
            print(f"[warn] 推上 GitHub 失敗:{r.stderr.strip()[-200:]}")
            return False
        return True
    except Exception as e:
        print(f"[warn] GitHub 備份失敗:{e}")
        return False


NOTHING = "✅ 不用做任何事。"
CLAUDE = "截圖這則推播給 Claude(Remote Control 或 claude.ai)。"


def what_to_do(err, deadline=None):
    """把錯誤翻成「你要做什麼」。err:最後一行錯誤訊息。"""
    dl = f"(截止 {deadline})" if deadline else ""
    if "prev_settlement" in err or "結算" in err:
        return ("👉 你要做:平台還沒結算完,資料包是空的。過 15~20 分鐘,到競技場重新「下載資料包」,"
                f"再分享到 ntfy 收件頻道一次{dl}。")
    if "官方收盤價" in err or "不一致" in err:
        return f"👉 你要做:交易所資料還沒更新(電腦已重試 1 小時)。過 30 分鐘再分享一次資料包;還是失敗就{CLAUDE}{dl}"
    return f"👉 你要做:{CLAUDE}{dl}"


def day1_job(send_file):
    """第一個交易日:週五收盤後提前產生 D-Plan(--day1-build),前一天晚上與當天清晨把檔案推到手機(--day1-push,
    也由 dplan_job 在前一天 19:40、當天 07:30 呼叫)。"""
    from . import dplan
    first = date.fromisoformat(dplan.FIRST_DAY)
    if send_file and date.today() < first - timedelta(days=1):
        # AICUP-day1-push 排程還是舊的 10/25 19:35、10/26 06:30(改排程要 Windows 密碼):10/26 那次跳過
        print(f"還沒到第一天({dplan.FIRST_DAY})的繳交時段,不推")
        return
    f = ROOT / "out" / dplan.FIRST_DAY / f"D-Plan_{dplan.team_id()}_{dplan.FIRST_DAY}.json"
    LOGS.mkdir(exist_ok=True)
    log = LOGS / f"day1_{date.today()}.log"
    if not send_file or not f.exists():
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                f, sm = dplan.day1()
            log.write_text(buf.getvalue(), encoding="utf-8")
        except Exception:
            err = traceback.format_exc()
            log.write_text(buf.getvalue() + "\n" + err, encoding="utf-8")
            last = err.strip().splitlines()[-1][:300]
            push(f"第一天 D-Plan 提前產生失敗。\n👉 你要做:{CLAUDE}(截止 {md(dplan.FIRST_DAY)} 08:55)\n"
                 f"原因:{last}", "AI CUP 第一天 D-Plan 失敗")
            sys.exit(1)
        backup(f"第一天 D-Plan {dplan.FIRST_DAY}")
        if not send_file:
            push(f"{NOTHING}現在先不用上傳。\n"
                 f"第一天({dplan.FIRST_DAY})D-Plan 已提前做好,檢核通過:委託 {sm['orders']} 筆、"
                 f"建倉後 {sm['holdings_after']} 檔、預估現金 {sm['cash_after']:.1%}。\n"
                 "10/26(一)19:40 會再推一次附件,那時才上傳並按「送出繳交」。", "AI CUP 第一天準備完成")
            return
    day = md(dplan.FIRST_DAY)
    msg = "\n".join(x for x in [f"👉 你要做:上傳第一天({day})的 D-Plan(繳交時間 {window(first)})",
                     "(已經上傳並送出的話,不用理這則)" if date.today() == first else "",
                     "1. 下載這個附件(3 小時內有效,過期就叫 Claude 再推一次)",
                     "2. 登入玉山 AI 競技場 →「文件繳交」→ 每日上傳(D-Plan)選這個檔案",
                     "3. 看到「收件層檢核全數通過」後按「送出繳交」",
                     f"截止:{day} 08:55"] if x)
    ok = push_file(f, msg, "AI CUP 第一天 D-Plan(請上傳)")
    print("附件推播", "成功" if ok else "失敗", f)


def inbox_topic():
    t = os.environ.get("AICUP_NTFY_TOPIC")
    return f"{t}-in" if t else None


def inbox_job():
    """收件頻道:人不在電腦前用平板下載資料包,分享到 ntfy 的「<推播頻道>-in」;這裡每 10 分鐘檢查一次,
    收到新的資料包就存進 inbox/,接著照常產生 D-Plan(dplan_job 會把 D-Plan 檔案推回手機/平板)。"""
    import urllib.parse
    topic = inbox_topic()
    if not topic:
        print("[warn] 沒有設定 AICUP_NTFY_TOPIC,收件頻道停用")
        return
    from . import dplan
    team = dplan.team_id()
    got = []
    # 推播頻道也看:資料包分享錯頻道(2026-10-28 就發生過)也照收。那邊只認檔名有 DataPack 的附件,
    # 其他是電腦自己推的 D-Plan 等檔案,略過
    for tp, mark, only_dp in [(topic, ROOT / "data" / "inbox_since.txt", False),
                              (topic[:-3], ROOT / "data" / "inbox_since_main.txt", True)]:
        got += _poll_inbox(tp, mark, only_dp, team)
    if got:
        print(f"收到資料包:{got}")
        push(f"{NOTHING}等 3~5 分鐘,會收到「請上傳 D-Plan」。\n已收到 {got[-1]} 的資料包,正在產生 D-Plan。"
             "\n15 分鐘還沒收到 → 再分享一次資料包。", "AI CUP 已收到資料包")
        dplan_job()
    else:
        print("收件頻道沒有新的資料包")


def _poll_inbox(topic, mark, only_datapack, team):
    import urllib.parse
    since = mark.read_text(encoding="utf-8").strip() if mark.exists() else "12h"
    url = f"https://ntfy.sh/{topic}/json?poll=1&since={urllib.parse.quote(since)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            lines = r.read().decode("utf-8").splitlines()
    except Exception as e:
        print(f"[warn] 收件頻道讀取失敗:{e}")
        return []
    got, last_id = [], None
    for ln in lines:
        try:
            m = json.loads(ln)
        except ValueError:
            continue
        if m.get("event") != "message":
            continue
        last_id = m.get("id") or last_id
        att = m.get("attachment") or {}
        if not att.get("url") or (only_datapack and "DataPack" not in att.get("name", "")):
            continue
        try:
            with urllib.request.urlopen(att["url"], timeout=60) as r:
                raw = r.read()
            j = json.loads(raw.decode("utf-8-sig"))
        except Exception as e:
            push(f"收件頻道收到檔案「{att.get('name', '')}」,但打不開(不是 JSON)。\n"
                 "👉 你要做:到競技場「文件繳交」→「下載資料包」,把下載的 .json 檔分享到 ntfy 收件頻道。",
                 "AI CUP 收件失敗")
            continue
        if j.get("doc_type") != "DataPack" or j.get("team_id") != team:
            push(f"收到的檔案不是我們隊({team})的資料包(類型 {j.get('doc_type')}、隊伍 {j.get('team_id')}),已略過。\n"
                 "👉 你要做:確認傳的是競技場「下載資料包」那個檔案(不是 D-Plan),再分享一次。", "AI CUP 收件失敗")
            continue
        (ROOT / "inbox").mkdir(exist_ok=True)
        dst = ROOT / "inbox" / f"DataPack_{team}_{j['trade_date']}_{j.get('generated_at', '').replace(':', '')[:19]}.json"
        dst.write_bytes(raw)
        got.append(j["trade_date"])
    if last_id:
        mark.write_text(last_id, encoding="utf-8")
    return got


def health_job():
    """每天報平安:家裡電腦自我檢查後推播「電腦正常」。人不在電腦前時,19:00 還沒收到這則就代表電腦或網路出問題。"""
    import shutil
    import subprocess
    from datetime import timedelta
    ok, bad = [], []
    now = datetime.now()
    # 網路 + 推播
    try:
        urllib.request.urlopen("https://ntfy.sh/v1/health", timeout=20).close()
        ok.append("網路")
    except Exception as e:
        bad.append(f"網路異常({type(e).__name__})")
    # 今天的收盤資料(交易所盤後資料是否已更新)
    try:
        from . import dplan
        c = dplan.official_closes(now.date())
        n = sum(1 for v in c.values() if v[1] == str(now.date()))
        if trading(now.date()):
            (ok if n > 500 else bad).append(f"今天收盤資料 {n} 檔" if n > 500 else f"今天收盤資料還沒更新({n} 檔)")
    except Exception as e:
        bad.append(f"收盤資料讀取失敗({type(e).__name__})")
    # 排程
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", "AICUP-inbox", "/FO", "CSV", "/NH"], capture_output=True,
                           text=True, encoding="mbcs", errors="replace", timeout=30)
        (ok if r.returncode == 0 and "Disabled" not in r.stdout and "已停用" not in r.stdout else bad).append(
            "收件排程" if r.returncode == 0 else "收件排程不存在")
    except Exception as e:
        bad.append(f"排程查詢失敗({type(e).__name__})")
    # 硬碟、LLM 額度
    free = shutil.disk_usage(ROOT).free / 1e9
    (ok if free > 2 else bad).append(f"硬碟剩 {free:.0f} GB")
    from . import llm
    left = llm.TOTAL_CAP - llm.spent()
    (ok if left > 0.3 else bad).append(f"LLM 額度剩 ${left:.2f}")
    # 最近一次 D-Plan
    plans = sorted((ROOT / "out").glob("20*/D-Plan_*.json"))
    last = plans[-1].parent.name if plans else "還沒有"
    minor = len(bad) == 1 and "收盤資料還沒更新" in bad[0]          # 晚點會自己好,不算狀況
    title = "AI CUP 電腦正常" if not bad or minor else "AI CUP 電腦有狀況"
    tomorrow = now.date() + timedelta(days=1)
    need = CONTEST[0] <= tomorrow <= CONTEST[1] and trading(tomorrow)
    if minor:
        todo = "✅ 不用處理:收盤資料晚點會自己更新。"
    elif bad:
        todo = f"👉 你要做:{CLAUDE}電腦沒開或沒網路的話,請家人檢查。"
    else:
        todo = "" if need else NOTHING
    if need:
        todo += ("\n" if todo else "") + (f"👉 要交 {tomorrow:%m/%d} 的 D-Plan(繳交時間 {window(tomorrow)}):"
                                           f"{now:%m/%d} 19:00 後到競技場「下載資料包」,分享到 ntfy 收件頻道。")
    msg = (todo + f"\n{now:%m/%d %H:%M} 家裡電腦{'正常' if not bad or minor else '有狀況'}。\n"
           + ("⚠ " + ";".join(bad) + "\n" if bad else "")
           + "✓ " + "、".join(ok) + f"\n最近一次 D-Plan:{last}。")
    push(msg, title)
    print(msg)


def _today_portfolio(today=None):
    """今天(成交日)的組合:{4 碼代號: 股數}。正式比賽用最新一份 run.json 的目標張數;演練期間用演練帳戶 + 今天要成交的單。"""
    today = today or str(date.today())
    runs = sorted((ROOT / "out").glob("20*/run.json"))
    for f in reversed(runs):
        r = json.loads(f.read_text(encoding="utf-8"))
        if r.get("trade_date") <= today:
            return {s.split(".")[0]: n * 1000 for s, n in r["lots"].items() if n}, f"正式組合(D-Plan {r['trade_date']})"
    st_file = ROOT / "data" / "rehearsal.json"
    if st_file.exists():
        st = json.loads(st_file.read_text(encoding="utf-8"))
        sh = {c: n for c, n in st["shares"].items() if n > 0}
        pend = st.get("pending") or {}
        if pend.get("trade_date") == today:
            for o in pend["orders"]:
                sh[o["ticker"]] = sh.get(o["ticker"], 0) + (o["shares"] if o["side"] == "BUY" else -o["shares"])
        sh = {c: n for c, n in sh.items() if n > 0}
        if sh:
            return sh, "演練組合"
    return {}, None


def _mis_quotes(codes):
    """證交所 MIS 即時報價:{代號: (現價, 昨收)}。上市 tse_、上櫃 otc_,一次查 20 檔。"""
    from . import universe
    from .lib.data import parse_twse
    otc = {r["symbol"].split(".")[0] for r in universe.load() if r["symbol"].endswith(".TWO")}
    out = {}
    codes = list(codes)
    for i in range(0, len(codes), 20):
        ch = "|".join(f"{'otc' if c in otc else 'tse'}_{c}.tw" for c in codes[i:i + 20])
        req = urllib.request.Request("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=" + ch,
                                     headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                arr = json.loads(r.read().decode("utf-8")).get("msgArray") or []
        except Exception as e:
            print(f"[warn] 即時報價失敗:{e}")
            continue
        for it in arr:
            bar = parse_twse(it)
            y = bar.get("prev_close") if bar else None
            if bar and y:
                out[it.get("c")] = (bar["Close"], y)
    return out


def open_job(today=None, dry=False):
    """開盤通知(交易日 09:10):組合今天的即時漲跌、和 0050 比,順便確認家裡電腦在動。"""
    from . import universe
    names = {r["symbol"].split(".")[0]: r["name"] for r in universe.load()}
    port, label = _today_portfolio(today)
    q = _mis_quotes(list(port) + ["0050"])
    now = datetime.now()
    lines = [NOTHING + "(每天的開盤通知,收到代表家裡電腦正常)", f"{now:%m/%d %H:%M} 開盤了。"]
    if port and q:
        cur = sum(n * q[c][0] for c, n in port.items() if c in q)
        prev = sum(n * q[c][1] for c, n in port.items() if c in q)
        moves = sorted(((q[c][0] / q[c][1] - 1, c) for c in port if c in q), reverse=True)
        b = q.get("0050")
        lines.append(f"{label}即時 {cur / prev - 1:+.2%}" + (f"(0050 {b[0] / b[1] - 1:+.2%})" if b else ""))
        if moves:
            lines.append("漲最多:" + "、".join(f"{names.get(c, c)} {m:+.1%}" for m, c in moves[:3]))
            lines.append("跌最多:" + "、".join(f"{names.get(c, c)} {m:+.1%}" for m, c in moves[-3:][::-1]))
        if len(q) - (1 if b else 0) < len(port):
            lines.append(f"(有 {len(port) - len(q) + (1 if b else 0)} 檔還沒有成交價)")
    elif not port:
        lines.append("目前沒有持股(還沒開始建倉)。")
    else:
        lines.append("⚠ 抓不到即時報價,可能是證交所網站暫時忙碌。")
    msg = "\n".join(lines)
    if not dry:
        push(msg, "AI CUP 開盤")
    print(msg)


def summary(r, mode):
    lines = [f"{mode} {r['date']}:淨值 {r['nav']:,.0f}",
             f"持股 {r['holdings']} 檔、現金 {r['cash']:.1%}、{r['orders']} 筆交易" + ("、修正期" if r["bear"] else "")]
    ch = [f"{code(s)} {why}" for s, why in r["changes"].items()]
    if ch:
        lines.append("調整:" + ";".join(ch[:8]) + ("…" if len(ch) > 8 else ""))
    if r["flagged"]:
        lines.append("新聞排除:" + "、".join(code(s) for s in r["flagged"]))
    return "\n".join(lines)


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    args = sys.argv[1:]
    if "--test-push" in args:
        print("推播", "成功" if push("測試推播:AI CUP Agent 排程設定完成") else "失敗")
        return
    if "--dplan" in args:
        return dplan_job()
    if "--inbox" in args:
        return inbox_job()
    if "--health" in args:
        return health_job()
    if "--open" in args:
        return open_job() if trading(date.today()) else print("今天休市,不發開盤通知")
    if "--rehearsal" in args:
        from . import rehearsal
        try:
            return rehearsal.run()
        except Exception:
            err = traceback.format_exc()
            LOGS.mkdir(exist_ok=True)
            (LOGS / f"rehearsal_{date.today()}.log").write_text(err, encoding="utf-8")
            push("演練失敗(只是開賽前的模擬,不影響比賽)。\n👉 有空時" + CLAUDE + "\n原因:"
                 + err.strip().splitlines()[-1][:300], "AI CUP 演練失敗")
            raise
    if "--push-prospectus" in args:
        f = next((ROOT / "docs").glob("ETF投資策略說明文件_主動*.pdf"))
        ok = push_file(f, "已經上傳過就不用理這則。\n👉 還沒上傳的話:下載附件 → 登入玉山 AI 競技場 →「文件繳交」→"
                          "「上傳說明文件」選這個檔案(截止 10/26,可重傳覆蓋)。", "AI CUP 策略說明文件")
        print("推播", "成功" if ok else "失敗", f.name)
        return
    if "--day1-build" in args or "--day1-push" in args:
        return day1_job(send_file="--day1-push" in args)
    if datetime.now().hour < 15:
        print("下午 3 點前日K還沒收完(盤中資料),乾跑不執行")
        return
    live = "--live" in args
    mode = "正式" if live else "乾跑"
    argv = ["--commit", "--state", "data/state.json" if live else "data/paper_state.json"]
    if os.environ.get("ANTHROPIC_API_KEY"):
        argv += ["--llm", "haiku"]
    LOGS.mkdir(exist_ok=True)
    log = LOGS / f"daily_{date.today()}.log"
    err = None
    for k in range(TRIES):
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                from . import prices as P
                P.main()
                last = P.calendar(P.load())[-1].date()
                if last != date.today():
                    r = None
                else:
                    r = run.main(argv + ["--no-fetch"])
            log.write_text(log.read_text(encoding="utf-8") + buf.getvalue() if log.exists() else buf.getvalue(),
                           encoding="utf-8")
            if r is None:
                print(f"今天沒有新的 K 棒(最新 {last}),休市或資料未更新,跳過")
                if trading(date.today()):
                    push(f"{mode}:今天沒有新的 K 棒(最新 {last}),跳過。若今天有開盤請檢查資料來源。")
                return
            if live:
                pass  # TODO:官方提交方式確定後在這裡提交交易書與報告,並讀回成交結果(agent/sync.py)
            push(summary(r, mode))
            print(summary(r, mode))
            return
        except Exception:
            err = traceback.format_exc()
            with open(log, "a", encoding="utf-8") as f:
                f.write(buf.getvalue() + f"\n[第 {k + 1} 次失敗]\n{err}\n")
            print(err)
            if k < TRIES - 1:
                time.sleep(WAIT)
    push(f"{mode} 失敗(已重試 {TRIES} 次),請看 {log.name}:\n{err.strip().splitlines()[-1]}", "AI CUP Agent 失敗")
    sys.exit(1)


def dplan_job():
    """比賽期間每天:找到下一個交易日的資料包就產生 D-Plan 並推播;已經產生過(同一份資料包)就不重做。"""
    import json
    from datetime import timedelta
    from . import dplan
    today = date.today()
    f = dplan.find_datapack(after=str(today - timedelta(days=1)))
    pre = list((ROOT / "out" / dplan.FIRST_DAY).glob("D-Plan_*.json"))
    if f is None and pre and str(today) <= dplan.FIRST_DAY:
        first = date.fromisoformat(dplan.FIRST_DAY)
        h = datetime.now().hour
        if (today == first - timedelta(days=1) and h >= 19) or (today == first and h < 9):
            return day1_job(send_file=True)
        print(f"第一天的 D-Plan 已提前產生({pre[0].name}),等平台資料包出來再比對")
        return
    if f is None:
        nxt = today + timedelta(days=1)
        if datetime.now().hour >= 19 and CONTEST[0] <= nxt <= CONTEST[1] and trading(nxt):
            push(f"還沒收到 {nxt:%m/%d} 的資料包。\n👉 你要做:到競技場「文件繳交」→「下載資料包」,分享到 ntfy 收件頻道"
                 f"(在家的話存到「下載」資料夾也可以)。繳交時間 {window(nxt)}。", "AI CUP 提醒:還沒交")
        print("找不到下一個交易日的資料包")
        return
    j = json.loads(f.read_text(encoding="utf-8"))
    done = ROOT / "out" / j["trade_date"] / f".done_{j['generated_at'].replace(':', '')}"
    if done.exists():
        print(f"{j['trade_date']} 的 D-Plan 已用這份資料包產生過,跳過")
        return
    argv = [str(f), "--commit"] + (["--llm", "haiku"] if os.environ.get("ANTHROPIC_API_KEY") else [])
    LOGS.mkdir(exist_ok=True)
    log = LOGS / f"dplan_{j['trade_date']}.log"
    # 第一天已提前產生並推到手機:先記下舊版的委託,產生完比對
    prev = ROOT / "out" / j["trade_date"] / f"D-Plan_{j['team_id']}_{j['trade_date']}.json"
    prev_orders = json.loads(prev.read_text(encoding="utf-8"))["orders"] if prev.exists() else None
    buf = io.StringIO()
    try:
        for k in range(4):                      # 交易所資料還沒更新:每 15 分鐘重試
            try:
                with redirect_stdout(buf):
                    out, sm = dplan.main(argv)
                break
            except RuntimeError as e:
                if k == 3 or not ("官方收盤價" in str(e) or "不一致" in str(e)):
                    raise
                buf.write(f"\n[第 {k + 1} 次:資料還沒更新,15 分鐘後重試] {e}\n")
                time.sleep(900)
        new_orders = json.loads(out.read_text(encoding="utf-8"))["orders"]
        key = lambda orders: [(o["ticker"], o["side"], o["shares"]) for o in orders]
        if prev_orders is not None and key(prev_orders) == key(new_orders):
            done.write_text(str(out), encoding="utf-8")
            push(f"{NOTHING}(前提是你已經上傳並送出)\n{j['trade_date']} 平台資料包已出來,和先前推給你的 D-Plan 委託完全一致。"
                 f"\n還沒送出的話:用先前那份上傳並送出,截止 {j['trade_date'][5:].replace('-', '/')} 08:55。",
                 "AI CUP 確認:不用重傳")
            print(buf.getvalue())
            return
        log.write_text(buf.getvalue(), encoding="utf-8")
        done.write_text(str(out), encoding="utf-8")
        ch = [f"{code(s)} {why}" for s, why in sm["changes"].items()]
        md = j['trade_date'][5:].replace('-', '/')
        lines = [f"👉 你要做:上傳 {md} 的 D-Plan(截止 {md} 08:55)",
                 "1. 下載這個附件(3 小時內有效,過期就再分享一次資料包)",
                 "2. 競技場「文件繳交」→ 每日上傳(D-Plan)選這個檔案",
                 "3. 看到「收件層檢核全數通過」→ 按「送出繳交」",
                 f"—— 檢核已通過。檔案:{out.name}",
                 f"委託 {sm['orders']} 筆,委託後 {sm['holdings_after']} 檔、預估現金 {sm['cash_after']:.1%}"
                 + ("、修正期" if sm["bear"] else "")]
        if ch:
            lines.append("調整:" + ";".join(ch[:6]))
        if sm["flagged"]:
            lines.append("新聞/重大訊息排除:" + "、".join(f"{code(s)}({why[:20]})" for s, why in sm["flagged"].items()))
        high = [i for i in sm.get("review", []) if i.get("severity") == "high"]
        if high:
            lines.append("⚠ 自我審查:" + ";".join(f"{i.get('where', '')} {i['problem'][:40]}" for i in high[:3])
                         + "(可照常上傳;內容請截圖給 Claude 看)")
        if sm.get("mops_failed"):
            lines.append(f"⚠ {'、'.join(sm['mops_failed'])}重大訊息抓不到,這份的新聞檢查少了這個來源(可照常上傳)")
        from . import llm
        lines.append(f"LLM 今天 ${sm.get('llm_usd', 0):.3f},累計 ${llm.spent():.2f} / 上限 ${llm.TOTAL_CAP}")
        msg = "\n".join(lines)
        backup(f"D-Plan {j['trade_date']}")
        if not push_file(out, msg, "AI CUP 請上傳 D-Plan"):
            push(msg, "AI CUP 請上傳 D-Plan")
        print(buf.getvalue() + "\n" + msg)
        # 上一週結束了就補寫週報(失敗不影響繳交)
        try:
            from . import weekly
            for wf in weekly.maybe_write():
                backup(f"週報 {wf.stem}")
                push(f"{NOTHING}上週的週報已產生:docs/weekly/{wf.name}(GitHub App 可看)", "AI CUP 週報")
        except Exception as e:
            print(f"[warn] 週報失敗:{e}")
    except Exception:
        err = traceback.format_exc()
        log.write_text(buf.getvalue() + "\n" + err, encoding="utf-8")
        print(buf.getvalue() + err)
        last = err.strip().splitlines()[-1][:300]
        push(f"{j['trade_date']} 的 D-Plan 產生失敗。\n" + what_to_do(last, f"{j['trade_date'][5:].replace('-', '/')} 08:55")
             + f"\n原因:{last}", "AI CUP D-Plan 失敗")
        sys.exit(1)


if __name__ == "__main__":
    main()
