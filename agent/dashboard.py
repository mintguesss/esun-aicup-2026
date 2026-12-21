"""儀表板:補競技場後台看不到的資訊。每次產生 D-Plan 後自動更新,也可以手動跑。

    python -m agent.dashboard

產出:
  out/dashboard.html   電腦上雙擊打開(圖表 + 表格)
  DASHBOARD.md         推上 GitHub 私人 repo,手機用 GitHub App 看(表格版)
內容:今天的狀態、淨值走勢對 0050 與回測預期範圍、持股的選股理由、快要出場的股票、新聞與重大訊息、LLM 花費。
"""
import html
import json
import sys
from datetime import datetime

import numpy as np
import pandas as pd

from . import llm
from . import prices as P
from . import strategy as S
from . import universe
from .paths import CACHE, DATA, ROOT

OUT_HTML = ROOT / "out" / "dashboard.html"
OUT_MD = ROOT / "DASHBOARD.md"
BAND = CACHE / "expect_band.json"
WINDOW = 23


# ------------------------------------------------------------------ 資料
def runs():
    out = []
    for f in sorted((ROOT / "out").glob("20*/run.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


def nav_history():
    """從平台資料包讀實際淨值:{as_of 日期: nav_tradable};第一天用 10 億起算。"""
    navs, first = {}, None
    for f in (ROOT / "inbox").glob("*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if j.get("doc_type") != "DataPack" or j.get("_note") or not j.get("account"):
            continue
        if j.get("as_of_date"):
            navs[j["as_of_date"]] = float(j["account"]["nav_tradable"])
        else:
            first = min(first or j["trade_date"], j["trade_date"])
    s = pd.Series(navs, dtype=float).sort_index()
    if not first and not s.empty:
        # 第一天的資料包是 Agent 推定的(沒存平台版):從第一個交易日前一天的 10 億起算
        from .dplan import FIRST_DAY
        first = FIRST_DAY
    if first and (s.empty or first <= s.index[0]):
        prev = pd.Timestamp(first) - pd.offsets.BDay(1)
        s = pd.concat([pd.Series({str(prev.date()): 1e9}), s]).sort_index()
    return s


def expect_band():
    """回測:從任一天起跑,第 1~23 天累計報酬的 5% / 50% / 95% 分位(比賽版,快取)。"""
    if BAND.exists():
        return json.loads(BAND.read_text(encoding="utf-8"))
    from . import backtest as B
    prices = P.load()
    F = S.build(prices, universe.load(), S.AGGRESSIVE.trail_ma)
    nav = B.run(F, S.AGGRESSIVE, F.C.index[260], F.C.index[-1])["nav"].values
    band = {"p05": [0.0], "p50": [0.0], "p95": [0.0]}
    for h in range(1, WINDOW + 1):
        r = nav[h:] / nav[:-h] - 1
        band["p05"].append(float(np.quantile(r, .05)))
        band["p50"].append(float(np.quantile(r, .5)))
        band["p95"].append(float(np.quantile(r, .95)))
    CACHE.mkdir(exist_ok=True)
    BAND.write_text(json.dumps(band), encoding="utf-8")
    return band


def holdings_table(run, F, p):
    """最新一次 D-Plan 之後的持股,附選股理由與離出場條件多近。"""
    d = pd.Timestamp(run["as_of"])
    C = F.C.loc[:d]
    sc = S.pick_score(F, p).loc[d].dropna()
    sc = sc[[s for s in sc.index if F.industry.get(s) not in p.exclude_ind]]
    rank = sc.rank(ascending=False, method="first")
    ma = C.iloc[-p.trail_ma:].mean()
    ry, ra = F.scores.get("_rev_yoy3"), F.scores.get("_rev_accel")
    rows = []
    for s, n in sorted(run["lots"].items(), key=lambda kv: -kv[1] * run["close"][kv[0]]):
        if not n:
            continue
        c = run["close"][s]
        sat = run["sat"].get(s)
        r = {"sym": s, "name": F.names.get(s, s), "role": "主力" if sat else "補足",
             "weight": n * 1000 * c / run["nav"], "lots": n, "close": c,
             "r60": C[s].iloc[-1] / C[s].iloc[-61] - 1 if len(C[s].dropna()) > 61 else np.nan,
             "yoy3": ry.at[d, s] if ry is not None else np.nan, "accel": ra.at[d, s] if ra is not None else np.nan,
             "rank": int(rank[s]) if s in rank else None, "vs_ma": C[s].iloc[-1] / ma[s] - 1,
             "vs_stop": (c / sat["entry"] - 1 - p.stop) if sat else np.nan,
             "news": (run.get("headlines") or {}).get(s, [])}
        r["accel_s"] = "—" if r["accel"] != r["accel"] else f"{r['accel'] * 100:+.0f} pt"
        # 離出場條件的最小距離(主力才有出場條件)
        if sat:
            r["exit_margin"] = min(r["vs_ma"], r["vs_stop"], (p.sat_keep_rank - (r["rank"] or 99)) / 100)
        rows.append(r)
    return rows


# ------------------------------------------------------------------ 輸出
def pct(x, d=1):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:+.{d}%}"


def svg_chart(nav, bench, band, w=720, h=260):
    """淨值與 0050 的累計報酬(比賽開始以來),加上回測的 5%~95% 預期範圍。"""
    n = max(WINDOW, len(nav) - 1)
    ys = [v for v in list(nav) + list(bench) + band["p05"] + band["p95"] if v == v]
    lo, hi = min(ys + [0]) - 0.01, max(ys + [0]) + 0.01
    X = lambda i: 50 + i * (w - 70) / n
    Y = lambda v: 15 + (hi - v) * (h - 45) / (hi - lo)
    area = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(band["p95"])) + " " + \
        " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in reversed(list(enumerate(band["p05"]))))
    line = lambda vals: " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals) if v == v)
    grid = "".join(f'<line x1="50" x2="{w - 20}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" class="grid"/>'
                   f'<text x="44" y="{Y(t) + 4:.1f}" class="ax" text-anchor="end">{t:+.0%}</text>'
                   for t in np.round(np.linspace(lo, hi, 5), 2))
    return (f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="淨值走勢">{grid}'
            f'<polygon points="{area}" class="band"/>'
            f'<polyline points="{line(band["p50"])}" class="mid"/>'
            f'<polyline points="{line(bench)}" class="bench"/>'
            f'<polyline points="{line(nav)}" class="nav"/>'
            f'<text x="50" y="{h - 8}" class="ax">第 0 天</text><text x="{w - 20}" y="{h - 8}" class="ax" text-anchor="end">第 {n} 天</text>'
            '</svg>')


INDUSTRY = {"01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織", "05": "電機", "06": "電器電纜", "08": "玻璃", "10": "鋼鐵",
            "11": "橡膠", "12": "汽車", "14": "建材營造", "15": "航運", "16": "觀光", "17": "金融", "18": "貿易百貨", "20": "其他",
            "21": "化學", "22": "生技醫療", "23": "油電燃氣", "24": "半導體", "25": "電腦週邊", "26": "光電", "27": "通信網路",
            "28": "電子零組件", "29": "電子通路", "30": "資訊服務", "31": "其他電子", "32": "文化創意", "35": "綠能環保",
            "36": "數位雲端", "37": "運動休閒", "38": "居家生活"}
LAST_DAY = "2026-11-27"          # 初賽最後一天

CSS = """
:root{--bg:#f2f3f6;--card:#fff;--soft:#f6f7fa;--fg:#141922;--mut:#5d6578;--faint:#8b93a5;--line:#e4e7ee;
--nav:#3b4fd8;--navsoft:#3b4fd814;--fill:#3b4fd866;--med:#c2700a;--bench:#7f8798;--cash:#d5d9e3;
--up:#d42c3d;--down:#0f8a5a;--warn:#9a5b00;--warnbg:#b26a0014;color-scheme:light}
@media(prefers-color-scheme:dark){:root{--bg:#0d1017;--card:#151a23;--soft:#1b2130;--fg:#eef1f6;--mut:#98a1b4;--faint:#6d7689;--line:#232b39;
--nav:#7086ff;--navsoft:#7086ff1f;--fill:#7086ff73;--med:#c98500;--bench:#8a93a7;--cash:#323b4d;
--up:#ff5d6c;--down:#2fd18b;--warn:#f3b94d;--warnbg:#f3b94d1a;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 "Noto Sans TC","Microsoft JhengHei","PingFang TC",system-ui,sans-serif}
main{max-width:1280px;margin:0 auto;padding:28px 24px 40px;display:grid;gap:16px}
header{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:10px 20px;margin-bottom:2px}
h1{font-size:25px;line-height:1.25;margin:0;font-weight:700}
h2{font-size:14px;margin:0;font-weight:700}
.sub{color:var(--mut);font-size:13px;margin-top:3px}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pill{font-size:12.5px;font-weight:600;padding:4px 12px;border-radius:99px;background:var(--navsoft);color:var(--nav)}
.pill.w{background:var(--warnbg);color:var(--warn)}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px 22px;min-width:0}
.top{display:grid;grid-template-columns:minmax(0,2.15fr) minmax(0,1fr);gap:16px}
.side{display:grid;gap:16px;grid-template-rows:auto 1fr}
.hero{display:flex;flex-direction:column}
.heroh{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:12px 28px;margin-bottom:10px}
.big{font-size:52px;line-height:1.05;font-weight:700;letter-spacing:-.02em;margin-top:6px}
.vs{display:flex;gap:26px}.vs b{display:block;font-size:19px;font-weight:600;line-height:1.3}
.k{color:var(--mut);font-size:12.5px;white-space:nowrap}
.key{display:inline-block;width:16px;height:3px;background:currentColor;vertical-align:middle;margin-right:6px;border-radius:2px}
.key.dash{border-radius:0;background:linear-gradient(90deg,currentColor 6px,transparent 6px 10px,currentColor 10px)}
.up{color:var(--up)}.down{color:var(--down)}.mut{color:var(--mut)}.warn{color:var(--warn)}
.plot{position:relative;margin-top:auto}.chart{width:100%;height:auto;display:block}
.chart text{font-size:12px;fill:var(--mut);font-variant-numeric:tabular-nums}.chart .lab{font-weight:700;fill:var(--fg);font-size:13px}
.grid{stroke:var(--line)}.zero{stroke:var(--faint)}
.chart polyline{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.l-nav{stroke:var(--nav);stroke-width:3!important}.l-med{stroke:var(--med)}.l-bench{stroke:var(--bench);stroke-dasharray:5 5}
.tip{position:absolute;top:4px;pointer-events:none;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:8px 12px;
font-size:12.5px;box-shadow:0 6px 20px #0003;white-space:nowrap;display:none}
.rank{font-size:36px;font-weight:700;line-height:1.1;margin:6px 0 12px;letter-spacing:-.01em}.rank small{font-size:17px;color:var(--mut);font-weight:500}
.track{position:relative;height:8px;border-radius:9px;background:var(--navsoft)}
.track i{position:absolute;inset:0 auto 0 0;border-radius:9px;background:var(--nav)}
.row{display:flex;justify-content:space-between;gap:10px}
.stack{display:flex;gap:2px;height:14px;margin:14px 0 10px}.stack i{border-radius:3px}
.leg{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:12.5px;color:var(--mut)}.leg i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px}
.ind{display:grid;grid-template-columns:max-content 1fr max-content;gap:7px 12px;align-items:center;margin-top:16px;font-size:13px}
.ind span{height:8px;border-radius:0 4px 4px 0;background:var(--nav)}.ind b{font-weight:500;text-align:right;font-variant-numeric:tabular-nums}
.act{display:grid;grid-template-columns:1fr 1fr 1fr;gap:16px}
.act h2{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:12px}.act h2 span{font-size:12.5px;color:var(--mut);font-weight:500}
.grp+.grp{margin-top:14px}.grp .k{margin-bottom:6px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:3px 10px;font-size:13px;white-space:nowrap}
.chip small{color:var(--mut);margin-left:5px;font-size:12px}
.chk{list-style:none;margin:0;padding:0;display:grid;gap:9px}.chk li{display:grid;grid-template-columns:20px 1fr auto;font-size:13.5px}
.chk .y{color:var(--nav);font-weight:700}.chk .n{color:var(--warn);font-weight:700}.chk em{font-style:normal;color:var(--mut)}
.tw{overflow-x:auto;margin-top:8px}
table{border-collapse:collapse;width:100%;font-size:13.5px;font-variant-numeric:tabular-nums}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}tbody tr:last-child td{border-bottom:0}
th{color:var(--mut);font-weight:500;font-size:12.5px}th:first-child,td:first-child,.l{text-align:left}td:first-child{font-weight:600}
.card th:first-child,.card td:first-child{padding-left:0}.card th:last-child,.card td:last-child{padding-right:0}
td small{color:var(--mut);font-weight:400;margin-left:6px;font-size:12px}
.div{width:120px;height:8px;display:inline-block;position:relative;vertical-align:middle;margin-right:14px}
.div:before{content:"";position:absolute;left:50%;top:-4px;bottom:-4px;width:1px;background:var(--line)}
.div i{position:absolute;top:0;bottom:0}.div .p{left:50%;background:var(--up);border-radius:0 4px 4px 0}.div .m{right:50%;background:var(--down);border-radius:4px 0 0 4px}
.num{display:inline-block;min-width:54px}
.fillrow{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;border-top:1px solid var(--line);padding-top:14px;margin-top:4px}
details{font-size:13.5px}summary{cursor:pointer;color:var(--mut);font-weight:600}details>*:not(summary){margin-top:12px}
details ul{padding-left:18px}pre{white-space:pre-wrap;margin:0;font:13px/1.6 ui-monospace,Consolas,monospace}
@media(max-width:860px){main{padding:18px 14px 32px;gap:12px}.top,.act{grid-template-columns:minmax(0,1fr);gap:12px}.side{gap:12px}
.card{padding:16px;border-radius:14px}h1{font-size:22px}.big{font-size:44px}.vs{gap:20px}.vs b{font-size:17px}.hide{display:none}
.chart text{font-size:20px}.chart .lab{display:none}.chart polyline{stroke-width:4}.l-nav{stroke-width:6!important}.div{width:64px}th,td{padding:8px 6px}}
"""

JS = """
const D=__DATA__,p=document.querySelector('.plot');if(p&&D.d.length>1){const s=p.querySelector('svg'),t=p.querySelector('.tip'),h=s.querySelector('.hair');
const f=v=>v==null?'—':(v>0?'+':v<0?'−':'')+Math.abs(v*100).toFixed(1)+'%';
p.onpointermove=e=>{const r=s.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*D.w;let i=Math.round((x-D.x0)/(D.x1-D.x0)*(D.d.length-1));
i=Math.max(0,Math.min(D.d.length-1,i));const X=D.x0+i*(D.x1-D.x0)/(D.d.length-1);h.setAttribute('x1',X);h.setAttribute('x2',X);h.style.display='';
t.textContent='';const b=document.createElement('b');b.textContent=D.d[i];t.append(b);
D.s.forEach(([n,v])=>{const q=document.createElement('div');q.textContent=n+'  '+f(v[i]);t.append(q)});
t.style.display='block';const px=X/D.w*r.width;t.style.left=(px>r.width/2?px-t.offsetWidth-12:px+12)+'px'};
p.onpointerleave=()=>{t.style.display='none';h.style.display='none'}}
"""


def industry_names(F):
    """代號 → 產業名稱。股票池的上櫃股沒有產業別,用櫃買中心公開資料補(只供顯示,不影響選股)。"""
    f = DATA / "otc_industry.json"
    otc = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    return lambda s: INDUSTRY.get(str(F.industry.get(s) or otc.get(s, "")), "其他")


def sgn(x, d=1):
    """+1.2% / −1.2%(用真正的減號)。"""
    return pct(x, d).replace("-", "−")


def tone(x):
    return "" if x is None or x != x or abs(x) < 5e-4 else ("up" if x > 0 else "down")     # 台股慣例:紅漲綠跌


def results():
    """每日成績(data/daily_results.csv,平台結算值);沒有就回傳 None。"""
    f = DATA / "daily_results.csv"
    if not f.exists():
        return None
    df = pd.read_csv(f)
    return df if len(df) else None


def hero_chart(dates, series, w=860, h=330):
    """累積報酬折線:series = [(名稱, css 類別, 值)],線尾直接標數字。"""
    x0, x1, y0, y1 = 62, w - 66, 14, h - 34
    vals = [v for _, _, vs in series for v in vs if v == v]
    lo, hi = np.floor(min(vals + [0]) * 20) / 20, np.ceil(max(vals + [0]) * 20) / 20
    hi = max(hi, lo + 0.05)
    X = lambda i: x0 + i * (x1 - x0) / max(len(dates) - 1, 1)
    Y = lambda v: y0 + (hi - v) * (y1 - y0) / (hi - lo)
    g = "".join(f'<line x1="{x0}" x2="{x1}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" class="{"zero" if abs(t) < 1e-9 else "grid"}"/>'
                f'<text x="{x0 - 8}" y="{Y(t) + 4:.1f}" text-anchor="end">{f"{t:.0%}".replace("-", "−")}</text>'
                for t in np.arange(round(lo * 20), round(hi * 20) + 1) / 20)
    step = max(1, round((len(dates) - 1) / 5))
    ticks = [i for i in range(0, len(dates), step) if len(dates) - 1 - i >= step / 2] + [len(dates) - 1]
    g += "".join(f'<text x="{X(i):.1f}" y="{h - 8}" text-anchor="middle">{dates[i][5:].replace("-", "/")}</text>' for i in ticks)
    for _, c, vs in reversed(series):
        g += f'<polyline class="l-{c}" points="' + " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vs) if v == v) + '"/>'
    ends = sorted([[Y(vs[-1]), vs[-1]] for _, _, vs in series if vs[-1] == vs[-1]])
    for a, b in zip(ends, ends[1:]):
        b[0] = max(b[0], a[0] + 17)                       # 標籤不重疊
    g += "".join(f'<text class="lab" x="{x1 + 8}" y="{y + 4:.1f}">{sgn(v)}</text>' for y, v in ends)
    g += f'<line class="hair zero" y1="{y0}" y2="{y1}" style="display:none"/>'
    data = {"w": w, "x0": x0, "x1": x1, "d": dates, "s": [[n, [None if v != v else round(v, 4) for v in vs]] for n, _, vs in series]}
    return f'<div class="plot"><svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="累積報酬走勢">{g}</svg><div class="tip"></div></div>', data


def change_groups(changes, names):
    """把每檔的調整理由歸類:(調入 {理由: [籤]}, 調出 {理由: [籤]})。"""
    ins, outs = {}, {}
    for s, why in changes.items():
        n = names.get(s, s)
        if why.startswith("新進:選股分數第"):
            ins.setdefault("選股分數入選", []).append((n, "第 " + "".join(ch for ch in why if ch.isdigit()) + " 名"))
        elif why.startswith("新進:合格股不足"):
            ins.setdefault("合格股不足,暫放大型股", []).append((n, ""))
        elif why.startswith("新進"):
            ins.setdefault(why[3:] or "新進", []).append((n, ""))
        else:
            outs.setdefault("新聞風險" if why.startswith("新聞") else why, []).append((n, ""))
    return ins, outs


def build():
    rs = runs()
    p = S.AGGRESSIVE
    prices = P.load()
    nav = nav_history()
    led = llm._load()
    spent, today_spent = llm.spent(led), llm.spent(led, datetime.now().date())
    state = json.loads((DATA / "state.json").read_text(encoding="utf-8")) if (DATA / "state.json").exists() else {}
    n_days = len(state.get("history", []))
    next_rebal = (5 - n_days % 5) % 5
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    run = rs[-1] if rs else None
    F = S.build(prices, universe.load(), p.trail_ma) if run else None
    rows = holdings_table(run, F, p) if run else []
    iname = industry_names(F) if run else None
    band = expect_band()
    # 淨值 vs 0050(比賽開始以來):有平台結算的每日成績就用它,否則從資料包推
    res = results()
    if res is not None and (nav.empty or res.date.iloc[-1] >= nav.index[-1]):
        day0 = str((pd.Timestamp(res.date.iloc[0]) - pd.offsets.BDay(1)).date())
        nav = pd.Series([1e9, *res.nav.astype(float)], index=[day0, *res.date])
        navr, benr = [0.0, *(res.cum_pct / 100)], [0.0, *(res.bench_0050_cum_pct / 100)]
        medr = [0.0, *(res.median_cum_pct / 100)]
    elif len(nav) >= 1:
        res = None
        cal = pd.to_datetime(nav.index)
        idx = prices["0050.TW"]["Close"]
        b = idx.reindex(idx.index.union(cal)).ffill().reindex(cal)
        navr = list(nav.values / nav.values[0] - 1)
        benr = list(b.values / b.values[0] - 1)
        medr = []
    else:
        res, navr, benr, medr = None, [], [], []
    # ---------------- HTML
    E = html.escape
    cum = navr[-1] if navr else None
    over = bool(navr) and nav.index[-1] >= LAST_DAY
    H = ["<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>主動台股成長動能</title><style>{CSS}</style></head><body><main>"]
    pills = "<span class='pill'>初賽已結束</span>" if over else \
        f"<span class='pill'>下次完整調整:{'今天' if next_rebal == 0 else f'{next_rebal} 個交易日後'}</span>"
    if run and run["bear"]:
        pills += "<span class='pill w'>修正期:降低持股</span>"
    asof = f"{nav.index[-1]} 結算" if navr else f"更新 {now}"
    H.append(f"<header><div><h1>主動台股成長動能</h1><div class='sub'>{E((run or {}).get('team_id', '—'))} · {E(asof)}</div></div>"
             f"<div class='pills'>{pills}</div></header>")
    # 走勢
    chart_data = {"d": []}
    if navr:
        series = [("我們", "nav", navr), ("0050", "bench", benr)] + ([("全體中位數", "med", medr)] if medr else [])
        svg, chart_data = hero_chart(list(nav.index), series)
        vs = "".join(f"<div><span class='k'><i class='key{' dash' if c == 'bench' else ''}' style='color:var(--{c})'></i>{n}</span>"
                     f"<b>{sgn(v[-1])}</b></div>" for n, c, v in series[1:])
        hero = (f"<div class='heroh'><div><span class='k'><i class='key' style='color:var(--nav)'></i>累積報酬</span>"
                f"<div class='big {tone(cum)}'>{sgn(cum)}</div></div><div class='vs'>{vs}</div></div>{svg}")
    else:
        hero = "<h2>累積報酬</h2><p class='mut'>比賽開始、下載第一份有結算的資料包後才有實際淨值。</p>"
    side = ""
    rk = res.dropna(subset=["student_rank"]) if res is not None else []
    if len(rk):
        r = rk.iloc[-1]
        beat = 1 - r.student_rank / r.student_total
        side += (f"<div class='card'><h2>學生組名次</h2><div class='rank'>{r.student_rank:.0f} <small>/ {r.student_total:.0f} 隊</small></div>"
                 f"<div class='track'><i style='width:{beat:.0%}'></i></div><div class='row k' style='margin-top:8px'>"
                 f"<span>贏過 {beat:.0%} 的隊伍</span><span>全體 {r['rank']:.0f} / {r.total:.0f}</span></div></div>")
    if rows:
        main_w, fill_w = (sum(r["weight"] for r in rows if r["role"] == k) for k in ("主力", "補足"))
        ind = {}
        for r in rows:
            ind[iname(r["sym"])] = ind.get(iname(r["sym"]), 0) + r["weight"]
        top = sorted(ind.items(), key=lambda kv: -kv[1])
        top = top[:5] + ([("其餘", sum(v for _, v in top[5:]))] if len(top) > 5 else [])
        mx = max(v for _, v in top)
        parts = [("主力", main_w, "nav"), ("補足", fill_w, "fill"), ("現金", max(0, 1 - main_w - fill_w), "cash")]
        side += ("<div class='card'><h2>資金配置</h2><div class='stack'>"
                 + "".join(f"<i style='flex:{v:.4f};background:var(--{c})'></i>" for _, v, c in parts) + "</div><div class='leg'>"
                 + "".join(f"<span><i style='background:var(--{c})'></i>{n} {v:.0%}</span>" for n, v, c in parts) + "</div><div class='ind'>"
                 + "".join(f"<div>{E(n)}</div><span style='width:{v / mx:.1%}{';background:var(--cash)' if n == '其餘' else ''}'></span><b>{v:.1%}</b>" for n, v in top) + "</div></div>")
    H.append(f"<div class='top'><div class='card hero'>{hero}</div><div class='side'>{side}</div></div>")
    # 最新決策
    if run:
        ins, outs = change_groups(run.get("changes") or {}, F.names)

        def col(title, groups):
            n = sum(map(len, groups.values()))
            return (f"<div class='card'><h2>{title}<span>{n} 檔</span></h2>" + ("".join(
                f"<div class='grp'><div class='k'>{E(k)}</div><div class='chips'>" + "".join(
                    f"<span class='chip'>{E(a)}{f'<small>{E(b)}</small>' if b else ''}</span>" for a, b in v) + "</div></div>"
                for k, v in groups.items()) or "<p class='mut' style='margin:0'>沒有。</p>") + "</div>")
        chk = [("y", "D-Plan 規則檢核", "通過"), ("y", "委託", f"{run['orders']} 筆"),
               ("y", "重大訊息判讀", f"{run.get('n_mops', 0)} 則")]
        if run.get("active_share_min"):
            chk.append(("y", "Active Share 最低", f"{float(run['active_share_min'][1]):.0%}"))
        nr = len(run.get("review", []))
        chk.append(("n" if nr else "y", "LLM 自我審查", f"{nr} 則提醒" if nr else "沒有問題"))
        H.append("<div class='act'>" + col("調入主力", ins) + col("調出主力", outs)
                 + f"<div class='card'><h2>送出前檢查<span>{run['trade_date'][5:].replace('-', '/')}</span></h2><ul class='chk'>"
                 + "".join(f"<li><span class='{c}'>{'✓' if c == 'y' else '!'}</span>{a}<em>{E(b)}</em></li>" for c, a, b in chk) + "</ul></div></div>")
    # 持股
    if rows:
        def bar(v, cap):
            if v != v:
                return "<span class='div'></span>"
            return f"<span class='div'><i class='{'p' if v > 0 else 'm'}' style='width:{min(abs(v) / cap, 1) * 50:.1f}%'></i></span>"
        core = sorted([r for r in rows if r["role"] == "主力"], key=lambda r: r["rank"] or 999)
        cap = max([abs(r["r60"]) for r in core if r["r60"] == r["r60"]] + [0.01])
        H.append("<div class='card'><div class='row'><h2>主力持股</h2><span class='k'>依選股排名</span></div><div class='tw'><table><thead><tr>"
                 "<th>股票</th><th class='l hide'>產業</th><th>排名</th><th class='hide'>權重</th><th>近 3 個月股價</th><th>營收年增</th>"
                 "<th class='hide'>距 50 日線</th><th class='hide'>距停損</th></tr></thead><tbody>"
                 + "".join(f"<tr><td>{E(r['name'])}<small>{E(r['sym'].split('.')[0])}</small></td>"
                           f"<td class='l mut hide'>{E(iname(r['sym']))}</td><td>{r['rank'] or '—'}</td>"
                           f"<td class='hide'>{r['weight']:.1%}</td><td>{bar(r['r60'], cap)}<span class='num'>{sgn(r['r60'])}</span></td><td>{sgn(r['yoy3'], 0)}</td>"
                           f"<td class='hide {'warn' if r['vs_ma'] < 0 else ''}'>{sgn(r['vs_ma'])}</td>"
                           f"<td class='hide {'warn' if r['vs_stop'] < 0.05 else ''}'>{sgn(r['vs_stop'])}</td></tr>" for r in core)
                 + "</tbody></table></div>")
        fills = [r for r in rows if r["role"] != "主力"]
        if fills:
            H.append(f"<div class='fillrow'><span class='k'>補足部位 {len(fills)} 檔,合計 {fill_w:.1%}</span><div class='chips'>"
                     + "".join(f"<span class='chip'>{E(r['name'])}</span>" for r in fills) + "</div></div>")
        H.append("</div>")
        # 細節:預設收合
        news = [(r["name"], h) for r in rows for h in r["news"]]
        det = [f"<li>自我審查 {E(i.get('where', ''))}:{E(i['problem'])}</li>" for i in run.get("review", [])]
        det += [f"<li>排除 {E(F.names.get(s, s))}:{E(w)}</li>" for s, w in (run.get("flagged") or {}).items()]
        det += [f"<li><b>{E(n)}</b> {E(h)}</li>" for n, h in news[:25]]
        if det:
            H.append(f"<details class='card'><summary>審查提醒與持股新聞({len(det)})</summary><ul>{''.join(det)}</ul></details>")
    if navr:
        H.append("<details class='card'><summary>每日報酬</summary><table><tr><th>日期</th>" + "".join(f"<th>{n}</th>" for n, _, _ in series) + "</tr>"
                 + "".join(f"<tr><td>{d}</td>" + "".join(f"<td>{sgn(float(v[i]))}</td>" for _, _, v in series) + "</tr>" for i, d in enumerate(nav.index))
                 + "</table></details>")
    H.append(f"<details class='card'><summary>LLM 用量(累計 ${spent:.2f},上限 ${llm.TOTAL_CAP:.0f})</summary><pre>{E(llm.report())}</pre></details>")
    H.append("</main><script>" + JS.replace("__DATA__", json.dumps(chart_data, ensure_ascii=False).replace("<", "\\u003c")) + "</script></body></html>")
    OUT_HTML.parent.mkdir(exist_ok=True)
    OUT_HTML.write_text("".join(H), encoding="utf-8")
    # ---------------- Markdown(手機用)
    M = [f"# AI CUP 儀表板(主動台股成長動能)", "", f"更新:{now} · 選股:{S.describe(p)}", ""]
    M += [f"- **比賽以來**:{pct(cum) if cum is not None else '尚未開始'}(0050 {pct(benr[-1]) if benr else '—'})",
          f"- **最新 D-Plan**:{run['trade_date'] if run else '—'}" + (f",委託 {run['orders']} 筆、{'完整調整日' if run['rebalance'] else '平常日'}"
                                                                    f"{'、修正期' if run['bear'] else ''},預估現金 {run['cash_after']:.1%}" if run else ""),
          f"- **下次完整調整**:{'今天' if next_rebal == 0 else f'{next_rebal} 個交易日後'}",
          f"- **LLM 花費**:累計 ${spent:.2f} / 上限 ${llm.TOTAL_CAP}(今天 ${today_spent:.3f})", ""]
    if run:
        warn = [f"- ⚠ 自我審查 {i.get('where', '')}:{i['problem']}" for i in run.get("review", []) if i.get("severity") == "high"]
        warn += [f"- ⛔ 排除 {F.names.get(s, s)}:{why}" for s, why in (run.get("flagged") or {}).items()]
        if warn:
            M += ["## 要注意", ""] + warn + [""]
        if run.get("changes"):
            M += ["## 今天的調整", ""] + [f"- {F.names.get(s, s)} {s.split('.')[0]}:{why}" for s, why in run["changes"].items()] + [""]
    if len(nav) > 1:
        M += ["## 淨值", "", "| 日期 | 淨值 | 累計 | 0050 |", "|---|---:|---:|---:|"]
        M += [f"| {d} | {v:,.0f} | {pct(a)} | {pct(bb)} |" for d, v, a, bb in zip(nav.index, nav.values, navr, benr)]
        M.append("")
    if rows:
        M += ["## 持股", "", "| 股票 | 角色 | 權重 | 排名 | 近 3 月 | 營收年增 | 距 50 日線 | 距停損 |", "|---|---|---:|---:|---:|---:|---:|---:|"]
        M += [f"| {r['name']} | {r['role']} | {r['weight']:.1%} | {r['rank'] or '—'} | {pct(r['r60'])} | {pct(r['yoy3'], 0)} | "
              f"{pct(r['vs_ma'])} | {pct(r['vs_stop'])} |" for r in rows]
        M.append("")
    M += ["電腦版(有圖表):`out/dashboard.html`。官方淨值、名次請看競技場後台。", ""]
    OUT_MD.write_text("\n".join(M), encoding="utf-8")
    return OUT_HTML, OUT_MD


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    h, m = build()
    print(f"→ {h}\n→ {m}")


if __name__ == "__main__":
    main()
