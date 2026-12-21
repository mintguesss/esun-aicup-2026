<div align="center">

# 📈 Agent 基金經理人

**每天自動選股、寫決策、自我審查的台股 AI Agent**

AI CUP 2026 玉山人工智慧公開挑戰賽 · 學生組 TEAM_11886 · ETF「主動台股成長動能」

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![LLM](https://img.shields.io/badge/LLM-Claude%20Haiku%20%2B%20Ollama-D97757)
![Market](https://img.shields.io/badge/市場-台股-2563EB)
[![License](https://img.shields.io/badge/License-MIT-16A34A)](LICENSE)

[初賽結果](#-初賽結果) · [策略](#-策略) · [運作流程](#%EF%B8%8F-運作流程) · [快速開始](#-快速開始) · [賽後檢討](docs/RETROSPECTIVE.md)

</div>

---

## 🏁 初賽結果

2026-10-27 ~ 11-27,共 24 個交易日。

| 累積報酬 | 學生組名次 | 全體名次 | 準時繳交 | LLM 總花費 |
|:---:|:---:|:---:|:---:|:---:|
| **−15.1%** | **83 / 269** | **104 / 346** | **24 / 24 天** | **約 US$0.7** |

![累積報酬](docs/img/cum_return.png)

| 比較對象 | 累積報酬 | 我們相差 |
|---|---:|---:|
| 全體中位數 | −17.6% | **+2.5 個百分點** |
| 0050(未含配息) | −13.6% | −1.6 個百分點 |
| 學生組第 6 名(晉級門檻) | −9.7% | −5.4 個百分點 |

沒有晉級。大盤急跌時我們一度比 0050 少跌 4 個百分點以上,但 11/24 大盤單日反彈 10%,我們只漲 3.5%,領先全部吐回。
原因分析和下次怎麼改,都寫在 **[賽後檢討](docs/RETROSPECTIVE.md)**。

<details>
<summary><b>📊 學生組名次走勢</b></summary>
<br>

![學生組名次走勢](docs/img/rank.png)

每日成績在 [`data/daily_results.csv`](data/daily_results.csv),用 `scripts/plot_results.py` 可以重畫這些圖。

</details>

## 🎯 策略

從官方 150 檔中的非金融股,挑出**股價動能強**而且**營收成長正在加速**的公司,集中持有。

| | 規則 |
|---|---|
| **選股** | 近 3 個月股價報酬 + 月營收年增加速 |
| **持股** | 前 13 名為主力,其後以小部位補足到 20 檔 |
| **換股** | 每 5 個交易日完整調整一次,平日只處理停損與超標 |
| **出場** | 跌破 50 日均線、跌逾 15% 停損、排名轉弱、重大利空 |
| **降風險** | 0050 跌破 200 日線,或距 60 日高點跌逾 10% 時,降低持股、提高現金 |

## ⚙️ 運作流程

```mermaid
flowchart LR
    A["📥 收集資料<br/>股價、月營收<br/>新聞、重大訊息"] --> B["🧮 量化選股<br/>打分與風險控制"]
    B --> C["📝 產生 D-Plan<br/>委託與決策理由"]
    C --> D["🤖 LLM 改寫與審查<br/>擋下編造的數字"]
    D --> E["✅ 規則檢核"]
    E --> F["📱 推播通知<br/>人工上傳平台"]
```

- **買賣由規則決定,LLM 只輔助。** LLM 判讀新聞風險、改寫決策說明、送出前自我審查,不直接選股。
- **防止編造數字。** LLM 寫出原始資料裡沒有的數字,就不採用那段文字。
- **斷線也能跑。** Claude API 不能用時改用本機 Ollama;Yahoo 缺股價時改用證交所與櫃買中心的官方資料。
- **花費有上限。** 每次 LLM 呼叫都記帳,每日與總額都有上限。

## 🖥️ 儀表板

<picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/dashboard-dark.png"><img src="docs/img/dashboard-light.png" alt="儀表板:累積報酬、名次、資金配置與當天調整"></picture>

<table>
<tr>
<th width="72%">持股明細</th>
<th width="28%">手機版</th>
</tr>
<tr>
<td valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/holdings-dark.png"><img src="docs/img/holdings-light.png" alt="主力持股明細"></picture></td>
<td valign="top"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/phone-dark.png"><img src="docs/img/phone-light.png" alt="手機版儀表板"></picture></td>
</tr>
</table>

## 🚀 快速開始

需要 Windows 和 Python 3.11。

```powershell
git clone https://github.com/mintguesss/esun-aicup-2026.git
cd esun-aicup-2026
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe -m agent.prices             # 下載 10 年日K
.\.venv\Scripts\python.exe -m agent.altdata revenue    # 下載月營收(約 4 分鐘)
.\.venv\Scripts\python.exe -m agent.backtest           # 跑回測
```

LLM 是選用的。要用的話,在專案根目錄建立 `.env`,填入 `ANTHROPIC_API_KEY=...`。

> [!NOTE]
> 競賽辦法、D-Plan 規格等官方文件屬於主辦單位,這裡不附。重建股票池(`agent.universe`)、產生策略說明文件(`agent.prospectus`)
> 和 Active Share 比較需要把官方文件放進 `official/`;沒有這些檔案時,D-Plan 的 schema 檢核和相關測試會自動略過。

<details>
<summary><b>所有指令</b></summary>
<br>

以下都用 `.\.venv\Scripts\python.exe -m` 執行。

| 指令 | 用途 |
|---|---|
| `agent.universe` | 依官方 150 檔清單重建股票池 |
| `agent.prices` | 下載 10 年日K |
| `agent.altdata revenue` | 下載月營收 |
| `agent.news` | 看最近新聞對應到哪些股票 |
| `agent.run` | 每日流程(`--stable` 穩健版、`--llm haiku` 用 LLM、`--commit` 寫回狀態) |
| `agent.dplan` | 用最新資料包產生 D-Plan(`--check 檔案` 只檢核) |
| `agent.daily` | 每日排程入口 |
| `agent.backtest` | 回測(`--exec close` 改收盤成交) |
| `agent.tournament` | 各版本的一個月報酬分布 |
| `agent.robust` | 參數穩健性 |
| `agent.report --compare` | 同一份數據讓三個模型各寫一份,比較品質與費用 |
| `agent.llm` | 看 LLM 用量與剩餘預算(`--ping` 測試金鑰) |
| `agent.weekly` | 產生週報 |
| `agent.dashboard` | 重新產生儀表板 |
| `agent.prospectus` | 產生官方格式的策略說明文件 |
| `pytest -q tests` | 測試 |

</details>

<details>
<summary><b>專案結構</b></summary>
<br>

| 分類 | 檔案 |
|---|---|
| **資料** | `universe.py` 股票池、`prices.py` 日K、`altdata.py` 月營收與法人、`news.py` 新聞與重大訊息 |
| **策略** | `strategy.py` 選股與配置、`altscores.py` 營收與籌碼分數、`rules.py` 比賽規則、`activeshare.py` 主動比例 |
| **決策** | `dplan.py` 產生與檢核 D-Plan、`narrate.py` 改寫推論、`review.py` 自我審查、`llm.py` 記帳與上限 |
| **自動化** | `daily.py` 每日排程、`weekly.py` 週報、`live.py` 即時儀表板、`stats.py` 統計頁、`dashboard.py` 靜態儀表板 |
| **研究** | `backtest.py` 回測、`tournament.py` 報酬分布、`robust.py` 穩健性、`search.py` 策略搜尋 |

以上都在 `agent/`。`scripts/` 是排程與繪圖腳本,`data/` 是比賽紀錄,`archive/` 是比賽期間的程式封存,`reference/` 是先前的 10 年研究。

</details>

## 📚 文件

| 文件 | 內容 |
|---|---|
| [賽後檢討](docs/RETROSPECTIVE.md) | 發生什麼事、為什麼、下次怎麼改 |
| [策略說明文件](docs/ETF投資策略說明文件_主動台股成長動能.pdf) | 比賽繳交的正式版 |
| [回測](docs/BACKTEST.md) · [報酬分布](docs/TOURNAMENT.md) | 10 年回測與各版本比較 |
| [穩健性](docs/ROBUSTNESS.md) · [策略搜尋](docs/STRATEGY_SEARCH.md) | 參數怎麼選出來的 |
| [週報](docs/weekly) | 比賽期間每週的紀錄 |

## 授權

[MIT](LICENSE)。本專案為比賽作品,不構成任何投資建議。
