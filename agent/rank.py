"""把競技場排行榜 API 的摘要寫進 data/rank.json,並推播名次。

排程任務在競技場網頁裡執行 JS 抓排行榜,POST 到 live 伺服器的 /rank,這裡處理。
也可以手動:python -X utf8 -m agent.rank '<JSON>'
JSON 欄位:date, settled(UTC ISO), me{rank, group_rank, cum_return, day_return, aum},
          total, student_total, top, median, student_top, student_median(% 單位)
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .daily import push

F = Path(__file__).resolve().parents[1] / "data" / "rank.json"


def update(j):
    """寫入一筆新的名次並推播;平台還沒結算新的一天就不動。回傳一行結果。"""
    hist = json.loads(F.read_text(encoding="utf-8"))
    if hist and hist[-1]["as_of"] >= j["date"]:
        return f"平台還沒更新(仍是 {j['date']})"
    me, prev = j["me"], (hist[-1] if hist else {})
    settled = datetime.fromisoformat(j["settled"].replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8)))
    row = {"as_of": j["date"], "rank": me["rank"], "total": j["total"],
           "student_rank": me["group_rank"], "student_total": j["student_total"],
           "cum": me["cum_return"] / 100, "day": me["day_return"] / 100,
           "student_top": j["student_top"] / 100, "top": j["top"] / 100,
           "median": j["median"] / 100, "student_median": j["student_median"] / 100,
           "nav": me["aum"], "prev_rank": prev.get("rank"), "prev_student_rank": prev.get("student_rank"),
           "source": "api/ranking", "settled": f"{settled:%m/%d %H:%M}", "fetched": f"{datetime.now():%m/%d %H:%M}"}
    hist.append(row)
    F.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    p = lambda x: f"{x * 100:+.2f}%"
    md = j["date"][5:].replace("-", "/")
    push(f"✅ 不用做任何事。\n{md} 平台結算({row['settled']}):總排名 #{row['rank']}/{row['total']}"
         f"(前一次 #{prev.get('rank', '—')}),學生組 {row['student_rank']}/{row['student_total']}。\n"
         f"今天 {p(row['day'])},累積 {p(row['cum'])};學生組第一 {p(row['student_top'])}、中位數 {p(row['student_median'])}。",
         "AI CUP 名次更新")
    return f"已更新 {j['date']}:#{row['rank']}/{row['total']},學生組 {row['student_rank']}/{row['student_total']}"


if __name__ == "__main__":
    print(update(json.loads(sys.argv[1])))
