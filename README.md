# esun-aicup-2026

AI CUP 2026 玉山人工智慧公開挑戰賽「Agent 基金經理人」參賽專案。

**先讀 [HANDOFF.md](HANDOFF.md)**:規則重點、策略、回測結果、LLM 成本與模型選擇、時程與待確認事項。

**初賽結果(2026-11-27 結束):** 累積 −15.1%,學生組 83 / 269,沒有晉級(門檻 −9.7%)。同期 0050 約 −13.6%,全體中位數 −17.6%。原因分析與改善方向見 [docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md);每日成績在 `data/daily_results.csv`,用 `python scripts/plot_results.py` 重畫 `docs/img/` 的圖。

![累積報酬](docs/img/cum_return.png)

比賽前的狀態(2026-10-16):官方規則已套用(官方 150 檔、當日均價成交、D-Plan 格式)。**從 10/19 起每天做什麼看 [docs/行程表.md](docs/行程表.md)**;操作細節看 [docs/每日操作.md](docs/每日操作.md);官方文件在 `official/`。

## 這台電腦出事時:在另一台電腦復原(約 15 分鐘)

程式、設定、每天的紀錄都在 GitHub 私人 repo。價格快取(`cache/`)和 log 沒上傳,會自動重新下載。

1. 安裝 [Git](https://git-scm.com/download/win) 和 **Python 3.11**(`py -3.11` 要能執行)。
2. 下載專案(會跳出瀏覽器要你登入 GitHub):
   ```powershell
   git clone https://github.com/<你的帳號>/esun-aicup-2026.git
   cd esun-aicup-2026
   ```
3. 建環境、安裝套件,並跑一次測試確認沒問題:
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m pytest -q tests
   ```
4. 設定金鑰與推播頻道:把 `.env.example` 複製成 `.env`,用記事本打開,填入
   `ANTHROPIC_API_KEY=`(Claude 金鑰;沒有也能正常繳交)和 `AICUP_NTFY_TOPIC=`(比賽專用的手機推播頻道,手機 ntfy App 訂閱同一個名稱)。
   `.env` 不會被推上 GitHub,所以換電腦時要重新填。
5. 重建所有排程:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_tasks.ps1
   ```
6. 下載價格資料:`.\.venv\Scripts\python.exe -m agent.prices`
7. 下載月營收(選股要用):`.\.venv\Scripts\python.exe -m agent.altdata revenue`(約 4 分鐘)

比賽中臨時換電腦:隊伍編號已在 `data/team.json`;持股以平台的資料包為準,所以只要照「每日操作」下載資料包、
雙擊 `scripts\dplan.bat` 就能接續。`data/state.json`(衛星股進場價,停損用)在 repo 裡,記得每天 commit / push
(見下方「每天備份」)。

### 每天備份到 GitHub

```powershell
git add -A
git commit -m "daily"
git push
```

## 安裝

```powershell
cd D:\project\esun-aicup-2026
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
| `official/` | 官方規則、格式、範例(12 個檔) |
| `docs/每日操作.md` | 比賽期間每天的操作步驟 |
| `scripts/daily.bat` | 工作排程器呼叫的批次檔 |
| `docs/ETF投資策略說明文件_草稿.md` | 策略說明文件草稿 |
| `docs/CLOUD.md` | 排程與雲端備案說明 |
| `agent/lib/` | 從 stock-watch 複製的資料、指標工具 |
| `docs/BACKTEST.md` | 穩健版回測結果 |
| `docs/TOURNAMENT.md` | 各版本一個月報酬分布 |
| `reference/` | stock-watch 的 10 年研究結論與腳本(參考用) |
