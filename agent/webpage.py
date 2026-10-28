"""手機版網頁(claude.ai 私人 Artifact 用):把儀表板的資料做成一頁可在手機看的網頁 → out/webpage.html。

    python -m agent.webpage

比賽開始前(還沒有實際淨值):顯示「試算」——如果下一個交易日開賽,第一天會買什麼、為什麼。
發佈/更新網頁要由 Claude 執行(Artifact),這支程式只負責產生 HTML。
"""
import html
import json
import sys
from datetime import datetime

import numpy as np
import pandas as pd

from . import dashboard as D
from . import llm
from . import prices as P
from . import strategy as S
from . import universe
from .paths import DATA, ROOT

OUT = ROOT / "out" / "webpage.html"
E = html.escape

STYLE = """
<title>主動台股成長動能</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&family=Noto+Serif+TC:wght@600;700&family=JetBrains+Mono:wght@400;600&display=swap">
<style>
/* 版面:單欄卡片流,手機優先;摘要在上、明細在下。台股慣例紅漲綠跌。 */
:root{
  --bg:#f3f4f7; --surface:#ffffff; --ink:#1b2130; --mut:#5f6678; --line:#dfe2ea;
  --accent:#2b3a67; --accent-soft:#2b3a6714;
  --up:#c62f3b; --down:#13805a; --warn:#b26a00;
  --band:#2b3a6722; --bench:#8a90a0;
  --f-display:"Noto Serif TC","Songti TC",serif;
  --f-body:"Noto Sans TC","Microsoft JhengHei","PingFang TC",system-ui,sans-serif;
  --f-num:"JetBrains Mono",ui-monospace,Consolas,monospace;
}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){
  --bg:#12151d; --surface:#1a1f2a; --ink:#e7e9f0; --mut:#9aa1b2; --line:#2a3040;
  --accent:#9fb0ea; --accent-soft:#9fb0ea1c; --up:#ff6b74; --down:#3fcf95; --warn:#f2b44c;
  --band:#9fb0ea26; --bench:#7d8394; color-scheme:dark}}
:root[data-theme="dark"]{
  --bg:#12151d; --surface:#1a1f2a; --ink:#e7e9f0; --mut:#9aa1b2; --line:#2a3040;
  --accent:#9fb0ea; --accent-soft:#9fb0ea1c; --up:#ff6b74; --down:#3fcf95; --warn:#f2b44c;
  --band:#9fb0ea26; --bench:#7d8394; color-scheme:dark}
body{background:var(--bg);color:var(--ink);font:15px/1.6 var(--f-body)}
.wrap{max-width:860px;margin:0 auto;padding-inline:16px;padding-block:18px 40px;display:grid;gap:14px}
header{display:grid;gap:4px}
h1{font:700 24px/1.25 var(--f-display);margin:0;text-wrap:balance;letter-spacing:.02em}
h2{font:700 15px/1.3 var(--f-body);margin:0 0 10px;letter-spacing:.04em}
.meta{color:var(--mut);font-size:13px}
.pill{display:inline-block;font-size:12px;font-weight:500;padding:2px 10px;border-radius:999px;background:var(--accent-soft);color:var(--accent);margin-right:6px}
.pill.warn{background:transparent;border:1px solid var(--warn);color:var(--warn)}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
@media(min-width:640px){.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}}
.tile{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:12px 14px;min-width:0}
.tile .k{font-size:12px;color:var(--mut);letter-spacing:.04em}
.tile .v{font:600 22px/1.3 var(--f-num);font-variant-numeric:tabular-nums;margin-top:2px}
.tile .s{font-size:12px;color:var(--mut)}
.tile.wide{grid-column:1/-1}
section{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 14px 12px;min-width:0}
.up{color:var(--up)} .down{color:var(--down)} .mut{color:var(--mut)} .warnc{color:var(--warn)}
.scroll{overflow-x:auto;margin-inline:-14px;padding-inline:14px}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:7px 6px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{font-weight:500;color:var(--mut);font-size:12px}
th:first-child,td:first-child{text-align:left}
td.num{font-family:var(--f-num);font-variant-numeric:tabular-nums}
.tag{font-size:11px;padding:1px 7px;border-radius:6px;border:1px solid var(--line);color:var(--mut)}
.tag.main{border-color:var(--accent);color:var(--accent)}
.code{color:var(--mut);font-family:var(--f-num);font-size:12px;margin-left:4px}
ul.notes{margin:0;padding-left:18px;display:grid;gap:4px}
.timeline{display:grid;gap:8px;margin:0;padding:0;list-style:none}
.timeline li{display:grid;grid-template-columns:86px 1fr;gap:10px;align-items:baseline}
.timeline .d{font-family:var(--f-num);font-size:13px;color:var(--accent)}
.timeline li.done .d,.timeline li.done span{color:var(--mut);text-decoration:line-through}
svg.chart{width:100%;height:auto;display:block}
.grid{stroke:var(--line)} .ax{fill:var(--mut);font:11px var(--f-num)}
.bandf{fill:var(--band)} .mid{fill:none;stroke:var(--accent);stroke-width:1;stroke-dasharray:2 3;opacity:.7}
.navl{fill:none;stroke:var(--accent);stroke-width:2.5} .benchl{fill:none;stroke:var(--bench);stroke-width:2;stroke-dasharray:5 4}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:12px;color:var(--mut);margin-top:6px}
.sw{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:4px}
.foot{font-size:12px;color:var(--mut);text-align:center}
</style>
"""


def preview_run():
    """比賽還沒開始:試算下一個交易日開賽時第一天的 D-Plan(不寫檔、不呼叫 LLM)。"""
    from . import dplan
    prices, uni = P.load(), universe.load()
    last = P.calendar(prices)[-1]
    nxt = str((last + pd.offsets.BDay(1)).date())
    team = dplan.team_id()
    doc, sm = dplan.build(dplan.synth_day1(team, nxt), prices, uni, S.AGGRESSIVE, {"sat": {}, "history": []},
                          None, fetch_news=False)
    return {"trade_date": nxt, "as_of": sm["as_of"], "nav": sm["nav"], "orders": sm["orders"],
            "holdings_after": sm["holdings_after"], "cash_after": sm["cash_after"], "flow": sm["flow"],
            "bear": sm["bear"], "rebalance": True, "flagged": {}, "changes": sm["changes"], "review": [],
            "lots": sm["lots"], "close": sm["close"], "sat": sm["new_state"]["sat"], "team_id": team,
            "file": "(試算,未產生檔案)", "generated_at": datetime.now().isoformat(timespec="minutes"),
            "active_share_min": list(sm.get("active_share_min") or [])}


def cls(x):
    return "" if x is None or x != x else ("up" if x > 0 else "down" if x < 0 else "")


def pct(x, d=1):
    return D.pct(x, d)


TIMELINE = [("2026-10-19", "Google 課程完成證明寄出(截止)"),
            ("2026-10-21", "開放上傳 ETF 投資策略說明文件(到 10/26)"),
            ("2026-10-23", "颱風假,休市"),
            ("2026-10-26", "光復節補假,休市"),
            ("2026-10-27", "初賽第一天(08:55 截止)"),
            ("2026-11-27", "初賽最後一天"),
            ("2026-11-30", "初賽結果公布")]


def build():
    rs = D.runs()
    p = S.AGGRESSIVE
    prices = P.load()
    nav = D.nav_history()
    live = len(nav) > 1
    run = rs[-1] if rs else preview_run()
    is_preview = not rs
    F = S.build(prices, universe.load(), p.trail_ma)
    rows = D.holdings_table(run, F, p)
    band = D.expect_band()
    if live:
        cal = pd.to_datetime(nav.index)
        idx = prices["0050.TW"]["Close"]
        b = idx.reindex(idx.index.union(cal)).ffill().reindex(cal)
        navr, benr = list(nav.values / nav.values[0] - 1), list(b.values / b.values[0] - 1)
    else:
        navr, benr = [0.0], [0.0]
    led = llm._load()
    spent, today = llm.spent(led), llm.spent(led, datetime.now().date())
    state = json.loads((DATA / "state.json").read_text(encoding="utf-8")) if (DATA / "state.json").exists() else {}
    n_days = len(state.get("history", []))
    nxt = (5 - n_days % 5) % 5
    now = datetime.now()
    H = [STYLE, "<div class='wrap'>"]
    status = ("<span class='pill warn'>試算・比賽尚未開始</span>" if is_preview else
              f"<span class='pill'>{'完整調整日' if run['rebalance'] else '平常日'}</span>")
    if run.get("bear"):
        status += "<span class='pill warn'>修正期</span>"
    H.append(f"<header><h1>主動台股成長動能</h1><div>{status}</div>"
             f"<div class='meta'>{E(S.describe(p))}・TEAM {E(run.get('team_id', '').replace('TEAM_', ''))}・"
             f"更新 {now:%m/%d %H:%M}</div></header>")
    cum = navr[-1] if live else None
    tiles = [("比賽以來", pct(cum) if live else "—", f"0050 {pct(benr[-1])}" if live else "開賽後顯示", cls(cum)),
             ("現金比例", f"{run['cash_after']:.1%}", "上限 25%", ""),
             ("持股檔數", f"{run['holdings_after']}", f"主力 {len(run['sat'])} + 補足", ""),
             ("LLM 花費", f"${spent:.2f}", f"今天 ${today:.3f}・上限 ${llm.TOTAL_CAP:.0f}", "")]
    # 平台名次:後台儀表板才看得到,由使用者截圖後記進 data/rank.json
    rk = json.loads((DATA / "rank.json").read_text(encoding="utf-8")) if (DATA / "rank.json").exists() else []
    if rk:
        r = rk[-1]
        tiles.append((f"平台名次({r['as_of'][5:].replace('-', '/')} 結算)", f"#{r['rank']} / {r['total']}",
                      f"學生組 {r['student_rank']} / {r['student_total']}・平台累積 {pct(r['cum'], 2)}"
                      f"・學生組第一 {pct(r['student_top'], 2)}", "wide"))
    H.append("<div class='tiles'>" + "".join(
        f"<div class='tile {'wide' if c == 'wide' else ''}'><div class='k'>{k}</div>"
        f"<div class='v {'' if c == 'wide' else c}'>{E(v)}</div><div class='s'>{E(s)}</div></div>"
        for k, v, s, c in tiles) + "</div>")
    # 狀態
    notes = []
    if is_preview:
        notes.append(f"如果 {run['trade_date']} 開賽:第一天買 {run['orders']} 檔、預估現金 {run['cash_after']:.1%}"
                     f"(用 {run['as_of']} 收盤試算,實際以比賽當天為準)")
    else:
        notes.append(f"最新 D-Plan {E(run['trade_date'])}:委託 {run['orders']} 筆,檢核通過")
        notes.append(f"下次完整調整:{'今天' if nxt == 0 else f'{nxt} 個交易日後'}")
    if run.get("active_share_min"):
        notes.append(f"Active Share 最低 {float(run['active_share_min'][1]):.0%}(和 {E(str(run['active_share_min'][0]))};下限 15%)")
    for i in run.get("review", []):
        notes.append(f"<span class='warnc'>自我審查:{E(i['problem'])}</span>")
    for s, why in (run.get("flagged") or {}).items():
        notes.append(f"<span class='down'>排除 {E(F.names.get(s, s))}:{E(why)}</span>")
    H.append("<section><h2>今天</h2><ul class='notes'>" + "".join(f"<li>{n}</li>" for n in notes) + "</ul></section>")
    # 走勢
    H.append("<section><h2>淨值走勢</h2>" + D.svg_chart(navr, benr, band).replace("class=\"band\"", "class=\"bandf\"")
             .replace("class=\"nav\"", "class=\"navl\"").replace("class=\"bench\"", "class=\"benchl\"")
             + "<div class='legend'><span><i class='sw' style='background:var(--accent)'></i>我們的淨值</span>"
             "<span><i class='sw' style='background:var(--bench)'></i>0050</span>"
             "<span><i class='sw' style='background:var(--band);height:10px'></i>回測 5%~95% 範圍(23 個交易日)</span></div>"
             + ("" if live else "<p class='meta' style='margin:6px 0 0'>開賽後每天從資料包讀實際淨值;目前只顯示回測預期範圍。</p>")
             + "</section>")
    # 持股
    H.append("<section><h2>" + ("試算持股" if is_preview else "持股") + "</h2><div class='scroll'><table>"
             "<tr><th>股票</th><th>權重</th><th>排名</th><th>近3月</th><th>營收年增</th><th>加速</th><th>距50日線</th></tr>"
             + "".join(f"<tr><td><span class='tag {'main' if r['role'] == '主力' else ''}'>{r['role']}</span> {E(r['name'])}"
                       f"<span class='code'>{E(r['sym'].split('.')[0])}</span></td>"
                       f"<td class='num'>{r['weight']:.1%}</td><td class='num'>{r['rank'] or '—'}</td>"
                       f"<td class='num {cls(r['r60'])}'>{pct(r['r60'])}</td><td class='num {cls(r['yoy3'])}'>{pct(r['yoy3'], 0)}</td>"
                       f"<td class='num {cls(r['accel'])}'>{E(r['accel_s'])}</td><td class='num {cls(r['vs_ma'])}'>{pct(r['vs_ma'])}</td></tr>"
                       for r in rows) + "</table></div></section>")
    # 接近出場
    near = sorted([r for r in rows if r["role"] == "主力"], key=lambda r: r["exit_margin"])[:4]
    if near and not is_preview:
        H.append("<section><h2>最接近出場</h2><div class='scroll'><table><tr><th>股票</th><th>距50日線</th><th>距停損</th><th>排名/門檻15</th></tr>"
                 + "".join(f"<tr><td>{E(r['name'])}</td><td class='num {'warnc' if r['vs_ma'] < .03 else ''}'>{pct(r['vs_ma'])}</td>"
                           f"<td class='num {'warnc' if r['vs_stop'] < .05 else ''}'>{pct(r['vs_stop'])}</td>"
                           f"<td class='num {'warnc' if (r['rank'] or 99) > 12 else ''}'>{r['rank'] or '—'}</td></tr>" for r in near)
                 + "</table></div></section>")
    # 時程
    today_s = str(now.date())
    H.append("<section><h2>時程</h2><ul class='timeline'>" + "".join(
        f"<li class='{'done' if d < today_s else ''}'><span class='d'>{d[5:].replace('-', '/')}</span><span>{E(t)}</span></li>"
        for d, t in TIMELINE) + "</ul></section>")
    H.append("<p class='foot'>官方淨值與名次以玉山 AI 競技場後台為準・紅漲綠跌</p></div>")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("\n".join(H), encoding="utf-8")
    return OUT


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    print(f"→ {build()}")


if __name__ == "__main__":
    main()
