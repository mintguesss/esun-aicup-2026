from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

ZONES = {"US": ZoneInfo("America/New_York"), "TW": ZoneInfo("Asia/Taipei")}
# 開盤、收盤(收盤後多給幾分鐘抓最後一筆)
HOURS = {"US": (time(9, 30), time(16, 5)), "TW": (time(9, 0), time(13, 35))}
SESSION = {"US": (time(9, 30), time(16, 0)), "TW": (time(9, 0), time(13, 30))}  # 正式交易時段


def market_of(symbol: str) -> str:
    return "TW" if symbol.upper().endswith((".TW", ".TWO")) else "US"


def local_now(market: str, now_utc: datetime | None = None) -> datetime:
    now_utc = now_utc or datetime.now(timezone.utc)
    return now_utc.astimezone(ZONES[market])


def is_open(market: str, now_utc: datetime | None = None) -> bool:
    t = local_now(market, now_utc)
    if t.weekday() >= 5:
        return False
    o, c = HOURS[market]
    return o <= t.time() <= c


def session_fraction(market: str, now_utc: datetime | None = None) -> float:
    """交易時段已經過的比例(0~1),用來把盤中成交量推估成全日量。"""
    t = local_now(market, now_utc)
    o, c = SESSION[market]
    mins = lambda x: x.hour * 60 + x.minute + x.second / 60
    return min(1.0, max(0.0, (mins(t.time()) - mins(o)) / (mins(c) - mins(o))))
