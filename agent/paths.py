from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"        # 股票池等小檔案(進 git)
CACHE = ROOT / "cache"      # 價格快取(不進 git)
