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


CSS = """
:root{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e3e0;--nav:#2563eb;--bench:#9a9a9f;--band:#2563eb22;
--ok:#15803d;--warn:#b45309;--bad:#b91c1c}
@media(prefers-color-scheme:dark){:root{--bg:#141416;--card:#1d1d20;--fg:#ececef;--mut:#9b9ba3;--line:#2c2c31;
--nav:#60a5fa;--bench:#77777e;--band:#60a5fa26;--ok:#4ade80;--warn:#fbbf24;--bad:#f87171}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,"Microsoft JhengHei",sans-serif}
main{max-width:980px;margin:0 auto;padding:20px 16px 48px}
h1{font-size:22px;margin:4px 0 2px}h2{font-size:16px;margin:0 0 10px}
.sub{color:var(--mut);font-size:13px;margin-bottom:16px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.card,.box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.box{margin-bottom:14px;overflow-x:auto}.k{color:var(--mut);font-size:12px}.v{font-size:20px;font-weight:600}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child,td:first-child,td.l{text-align:left}th{color:var(--mut);font-weight:500}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.mut{color:var(--mut)}
.chart{width:100%;height:auto}.grid{stroke:var(--line)}.ax{fill:var(--mut);font-size:11px}
.band{fill:var(--band)}.nav{fill:none;stroke:var(--nav);stroke-width:2.5}.bench{fill:none;stroke:var(--bench);stroke-width:2;stroke-dasharray:5 4}
.mid{fill:none;stroke:var(--nav);stroke-width:1;stroke-dasharray:2 3;opacity:.6}
.legend span{margin-right:14px;font-size:12px;color:var(--mut)}.sw{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:4px}
ul{margin:4px 0;padding-left:18px}li{margin:2px 0}
"""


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
    band = expect_band()
    # 淨值 vs 0050(比賽開始以來)
    if len(nav) >= 1:
        cal = pd.to_datetime(nav.index)
        idx = prices["0050.TW"]["Close"]
        b = idx.reindex(idx.index.union(cal)).ffill().reindex(cal)
        navr = list(nav.values / nav.values[0] - 1)
        benr = list(b.values / b.values[0] - 1)
    else:
        navr, benr = [], []
    # ---------------- HTML
    E = html.escape
    H = [f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>AI CUP 儀表板</title><style>{CSS}</style></head><body><main>",
         f"<h1>主動台股成長動能 · 儀表板</h1><div class='sub'>更新:{now} · 隊伍 {E((run or {}).get('team_id', '—'))} · "
         f"選股:{E(S.describe(p))}</div>"]
    cum = navr[-1] if navr else None
    cards = [("比賽以來報酬", pct(cum) if cum is not None else "尚未開始", ""),
             ("0050 同期", pct(benr[-1]) if benr else "—", ""),
             ("最新 D-Plan", run["trade_date"] if run else "—", f"委託 {run['orders']} 筆" if run else ""),
             ("下次完整調整", "今天" if next_rebal == 0 else f"{next_rebal} 個交易日後", ""),
             ("LLM 花費", f"${spent:.2f}", f"今天 ${today_spent:.3f} / 上限 ${llm.TOTAL_CAP}")]
    H.append("<div class='cards'>" + "".join(f"<div class='card'><div class='k'>{k}</div><div class='v'>{E(v)}</div>"
                                          f"<div class='k'>{E(x)}</div></div>" for k, v, x in cards) + "</div>")
    # 今天的狀態
    if run:
        st = [f"<li class='ok'>D-Plan <b>{E(run['file'])}</b> 檢核通過(產生於 {E(run['generated_at'][:16].replace('T', ' '))})</li>",
              f"<li>{'完整調整日' if run['rebalance'] else '平常日(只處理停損與超標)'};{'<span class=warn>修正期</span>' if run['bear'] else '多頭'};"
              f"委託後 {run['holdings_after']} 檔、預估現金 {run['cash_after']:.1%}、淨買超 {run['flow']:+.1%}</li>"]
        if run.get("active_share_min"):
            st.append(f"<li>Active Share 最低:和 {E(str(run['active_share_min'][0]))} {float(run['active_share_min'][1]):.1%}(下限 15%)</li>")
        for i in run.get("review", []):
            cls = "bad" if i.get("severity") == "high" else "warn"
            st.append(f"<li class='{cls}'>自我審查({E(i.get('severity', ''))}){E(i.get('where', ''))}:{E(i['problem'])}</li>")
        for s, why in (run.get("flagged") or {}).items():
            st.append(f"<li class='bad'>新聞/重大訊息排除 {E(F.names.get(s, s))}:{E(why)}</li>")
        for s, why in (run.get("changes") or {}).items():
            st.append(f"<li>{E(F.names.get(s, s))} {E(s.split('.')[0])}:{E(why)}</li>")
        H.append("<div class='box'><h2>今天的狀態</h2><ul>" + "".join(st) + "</ul></div>")
    else:
        H.append("<div class='box'><h2>今天的狀態</h2><p class='mut'>還沒有產生過 D-Plan。</p></div>")
    # 走勢
    H.append("<div class='box'><h2>淨值走勢(比賽開始以來)</h2>"
             + (svg_chart(navr, benr, band) if navr else "<p class='mut'>比賽開始、下載第一份有結算的資料包後才有實際淨值。下圖只顯示回測的預期範圍。</p>"
                + svg_chart([0.0], [0.0], band))
             + "<div class='legend'><span><i class='sw' style='background:var(--nav)'></i>我們的淨值</span>"
             "<span><i class='sw' style='background:var(--bench)'></i>0050</span>"
             "<span><i class='sw' style='background:var(--band);height:10px'></i>回測 5%~95% 範圍</span></div></div>")
    # 持股
    if rows:
        H.append("<div class='box'><h2>持股與選股理由</h2><table><tr><th>股票</th><th>角色</th><th>權重</th><th>排名</th>"
                 "<th>近 3 月股價</th><th>營收年增</th><th>營收加速</th><th>距 50 日線</th><th>距停損</th></tr>"
                 + "".join(f"<tr><td>{E(r['name'])} <span class=mut>{E(r['sym'].split('.')[0])}</span></td><td class=l>{r['role']}</td>"
                           f"<td>{r['weight']:.1%}</td><td>{r['rank'] or '—'}</td><td>{pct(r['r60'])}</td><td>{pct(r['yoy3'], 0)}</td>"
                           f"<td>{r['accel_s']}</td>"
                           f"<td>{pct(r['vs_ma'])}</td><td>{pct(r['vs_stop'])}</td></tr>" for r in rows)
                 + "</table></div>")
        near = sorted([r for r in rows if r["role"] == "主力"], key=lambda r: r["exit_margin"])[:5]
        H.append("<div class='box'><h2>最接近出場條件的主力股</h2><p class='mut' style='margin:0 0 6px'>出場條件:跌破 "
                 f"{p.trail_ma} 日線、從進場價跌 {-p.stop:.0%}、排名掉出前 {p.sat_keep_rank}。下次完整調整:"
                 f"{'今天' if next_rebal == 0 else f'{next_rebal} 個交易日後'}。</p><table><tr><th>股票</th><th>距 50 日線</th>"
                 "<th>距停損</th><th>排名(門檻 15)</th></tr>"
                 + "".join(f"<tr><td>{E(r['name'])}</td><td class='{'warn' if r['vs_ma'] < 0.03 else ''}'>{pct(r['vs_ma'])}</td>"
                           f"<td class='{'warn' if r['vs_stop'] < 0.05 else ''}'>{pct(r['vs_stop'])}</td>"
                           f"<td class='{'warn' if (r['rank'] or 99) > 12 else ''}'>{r['rank'] or '—'}</td></tr>" for r in near)
                 + "</table></div>")
        news = [(r["name"], h) for r in rows for h in r["news"]]
        H.append("<div class='box'><h2>持股相關新聞(近 3 日)</h2>" + ("<ul>" + "".join(
            f"<li><b>{E(n)}</b> {E(h)}</li>" for n, h in news[:25]) + "</ul>" if news else "<p class='mut'>沒有。</p>")
                 + (f"<p class='mut'>重大訊息 {run.get('n_mops', 0)} 則已交給 AI 判斷。</p>" if run.get("n_mops") else "") + "</div>")
    H.append("<div class='box'><h2>LLM 用量</h2><pre style='white-space:pre-wrap;margin:0;font:13px/1.6 ui-monospace,Consolas'>"
             + E(llm.report()) + "</pre></div>")
    H.append("</main></body></html>")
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
