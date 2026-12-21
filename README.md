# esun-aicup-2026

AI CUP 2026 玉山人工智慧公開挑戰賽「Agent 基金經理人」參賽專案(學生組 TEAM_11886)。

一個每天自動產生投資決策的 AI Agent:從官方 150 檔台股中,依「近 3 個月股價動能」與「月營收年增加速」選股,
集中持有前 13 名並補足到 20 檔,搭配均線、停損與大盤風險開關控制部位;LLM(Claude Haiku,本機 Ollama 備援)
負責判讀新聞與重大訊息、撰寫每日決策說明,並有防編造數字的檢查。每天產出符合官方格式的 D-Plan 上傳平台。

## 初賽結果(2026-10-27 ~ 11-27)

累積 **−15.1%**,學生組 **83 / 269**,沒有晉級(門檻 −9.7%)。同期 0050 約 −13.6%,全體中位數 −17.6%。

![累積報酬](docs/img/cum_return.png)

- 完整檢討:[docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md)(四個階段、輸在哪、下次怎麼改)
- 每日成績:`data/daily_results.csv`;`python scripts/plot_results.py` 重畫 `docs/img/` 的圖
- 名次走勢:![名次](docs/img/rank.png)

## 架構

| 環節 | 做什麼 | 主要檔案 |
|---|---|---|
| 資料 | 日K(Yahoo,缺值用證交所/櫃買官方補)、月營收、法人買賣超、新聞與重大訊息 | `agent/prices.py`、`agent/altdata.py`、`agent/news.py` |
| 選股 | 動能 + 營收加速打分、核心 13 檔 + 補位到 20 檔、規則自動修正 | `agent/strategy.py`、`agent/altscores.py`、`agent/rules.py` |
| 決策 | 產生並檢核 D-Plan,只在調整日換股,平日只處理停損與超標 | `agent/dplan.py` |
| LLM | 新聞風險、決策說明改寫、送出前自我審查、週報;有花費上限與記帳 | `agent/narrate.py`、`agent/review.py`、`agent/llm.py`、`agent/weekly.py` |
| 自動化 | Windows 工作排程、手機推播、即時儀表板(盤中用 5 分鐘 VWAP 估當日成交) | `agent/daily.py`、`agent/live.py`、`scripts/` |
| 研究 | 10 年回測、比賽導向的報酬分布、參數穩健性、策略搜尋 | `agent/backtest.py`、`agent/tournament.py`、`docs/*.md` |

開發過程的筆記保留在 [HANDOFF.md](HANDOFF.md)、[docs/每日操作.md](docs/每日操作.md)、[docs/行程表.md](docs/行程表.md),
是比賽期間寫給自己看的,部分步驟(平台上傳、推播頻道)只適用於當時的環境。

**官方文件不在此 repo。** 競賽辦法、D-Plan 規格(schema)、正反例等屬主辦單位,請到 AI CUP 官網取得後放進 `official/`;
沒有這些檔案時,D-Plan 的 schema 檢核與相關測試會自動略過,其餘功能不受影響。

## 安裝

```powershell
git clone https://github.com/mintguesss/esun-aicup-2026.git
cd esun-aicup-2026
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

LLM 是選用的。要用的話,把 Claude API 金鑰填在專案根目錄的 `.env`(`ANTHROPIC_API_KEY=...`,不會被推上 GitHub),並在 Claude Console 設好每月花費上限。

## 使用

```powershell
.\.venv\Scripts\python.exe -m agent.universe          # 依官方 150 檔清單重建股票池 → data/universe.json
.\.venv\Scripts\python.exe -m agent.prices            # 下載 10 年日K → cache/prices.pkl
.\.venv\Scripts\python.exe -m agent.backtest          # 回測 → docs/BACKTEST.md(--exec close 改收盤成交)
.\.venv\Scripts\python.exe -m agent.tournament        # 比賽導向比較(一個月大漲機率)→ docs/TOURNAMENT.md
.\.venv\Scripts\python.exe -m agent.news              # 看最近新聞對應到哪些股票
.\.venv\Scripts\python.exe -m agent.run               # 每日流程(預設比賽版,--stable 穩健版)→ out/<日期>/
.\.venv\Scripts\python.exe -m agent.run --llm haiku   # 報告與新聞風險檢查用 Claude Haiku 5.5(sonnet / opus 也可)
.\.venv\Scripts\python.exe -m agent.report --compare  # 同一份數據讓三個模型各寫一份,比較品質與費用
.\.venv\Scripts\python.exe -m agent.robust            # 參數穩健性 → docs/ROBUSTNESS.md
.\.venv\Scripts\python.exe -m agent.daily             # 每日排程入口(乾跑;--test-push 測試推播)
.\.venv\Scripts\python.exe -m agent.sync holdings.csv  # 匯入平台實際持股
.\.venv\Scripts\python.exe -m agent.dplan             # 用最新資料包產生 D-Plan(比賽每天用;也可雙擊 scripts\dplan.bat)
.\.venv\Scripts\python.exe -m agent.dplan --check 檔案  # 只檢核一份 D-Plan
.\.venv\Scripts\python.exe -m agent.prospectus        # 產生官方格式的 ETF 投資策略說明文件(docx + PDF)
.\.venv\Scripts\python.exe -m agent.llm               # 看 LLM 用量與剩餘預算(--ping 測試金鑰)
.\.venv\Scripts\python.exe -m agent.weekly            # 補寫週報
.\.venv\Scripts\python.exe -m agent.dashboard         # 重新產生儀表板
.\.venv\Scripts\python.exe -m pytest -q tests         # 測試
```

`agent.run` 預設不改任何狀態;加 `--commit` 才會把當天交易當作已成交寫回 `data/state.json`。

## 檔案

| 路徑 | 內容 |
|---|---|
| `agent/universe.py` | 上市市值前 100 + 上櫃前 50(證交所/櫃買 OpenAPI) |
| `agent/prices.py` | Yahoo 日K(還原權息) |
| `agent/strategy.py` | 核心 + 衛星配置,回測與每日共用 |
| `agent/rules.py` | 比賽規則檢查與自動修正 |
| `agent/backtest.py` | 帳戶層級回測 |
| `agent/run.py` | 每日執行 |
| `agent/report.py` | 決策報告(範本 / Claude) |
| `agent/tournament.py` | 比賽導向比較(右尾) |
| `agent/news.py` | 新聞風險過濾 |
| `agent/robust.py` | 參數穩健性 |
| `agent/daily.py` | 每日排程入口(重試、推播、休市跳過) |
| `agent/sync.py` | 匯入平台實際持股(已由資料包取代) |
| `agent/dplan.py` | 產生並檢核每日 D-Plan |
| `agent/prospectus.py` | 官方格式策略說明文件 |
| `agent/activeshare.py` | 和 30 檔主動型 ETF 比 Active Share |
| `agent/narrate.py` | LLM 改寫 D-Plan 推論文字(防編造數字) |
| `agent/llm.py` | 所有 LLM 呼叫的記帳與花費上限(`python -m agent.llm` 看用量) |
| `agent/review.py` | 送出前自我審查 |
| `agent/weekly.py` | 每週報告 → `docs/weekly/` |
| `agent/dashboard.py` | 儀表板 → `out/dashboard.html`(電腦)、`DASHBOARD.md`(手機用 GitHub App 看) |
| `agent/webpage.py` | 手機版網頁(claude.ai 私人頁面)的 HTML → `out/webpage.html` |
| `agent/altdata.py` | 月營收、法人買賣超下載 |
| `agent/altscores.py` | 營收類、籌碼類選股分數 |
| `agent/search.py` | 策略搜尋 → `docs/STRATEGY_SEARCH.md` |
| `scripts/dplan.bat` | 雙擊產生 D-Plan |
| `docs/每日操作.md` | 比賽期間每天的操作步驟 |
| `scripts/daily.bat` | 工作排程器呼叫的批次檔 |
| `docs/ETF投資策略說明文件_草稿.md` | 策略說明文件草稿 |
| `docs/CLOUD.md` | 排程與雲端備案說明 |
| `agent/lib/` | 從 stock-watch 複製的資料、指標工具 |
| `docs/BACKTEST.md` | 穩健版回測結果 |
| `docs/TOURNAMENT.md` | 各版本一個月報酬分布 |
| `reference/` | stock-watch 的 10 年研究結論與腳本(參考用) |

## 授權

MIT,見 [LICENSE](LICENSE)。本專案為比賽作品,不構成任何投資建議。
