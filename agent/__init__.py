"""程式啟動時自動讀專案根目錄的 .env(金鑰、推播頻道)。.env 在 .gitignore 裡,不會推上 GitHub。

格式(一行一個,# 開頭是註解):
    ANTHROPIC_API_KEY=sk-ant-...
    AICUP_NTFY_TOPIC=...(比賽專用的手機推播頻道,不和其他程式共用)
已經在系統環境變數裡設定的值優先,.env 不會覆蓋。
"""
import os
from pathlib import Path


def _load_env(path=Path(__file__).resolve().parent.parent / ".env"):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and not os.environ.get(k):
            os.environ[k] = v


_load_env()
