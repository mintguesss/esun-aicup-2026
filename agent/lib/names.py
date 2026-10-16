"""股票中文名稱。通知、網頁都用這裡;清單外的代號可在 config.yaml 的 names 補上。"""

NAMES = {
    "MU": "美光", "SNDK": "SanDisk", "SKHY": "SK海力士", "LITE": "Lumentum", "AVGO": "博通", "PLTR": "Palantir",
    "AAOI": "應用光電", "NVDA": "輝達", "AMD": "超微", "WDC": "威騰電子", "STX": "希捷", "INTC": "英特爾",
    "ARM": "安謀", "SPCX": "SpaceX", "SOXX": "費半", "QQQ": "那斯達克100", "SPY": "標普500",
    "2330.TW": "台積電", "0050.TW": "台灣50", "009816.TW": "凱基台灣TOP50", "2454.TW": "聯發科",
    "3711.TW": "日月光投控", "3443.TW": "創意", "2408.TW": "南亞科", "2344.TW": "華邦電", "3037.TW": "欣興",
    "8046.TW": "南電", "2368.TW": "金像電", "2383.TW": "台光電", "6274.TWO": "台燿", "2382.TW": "廣達",
    "6669.TW": "緯穎", "3017.TW": "奇鋐", "3653.TW": "健策", "2308.TW": "台達電", "2345.TW": "智邦",
    "3008.TW": "大立光", "2317.TW": "鴻海", "3661.TW": "世芯-KY",
}


def code(sym):
    """2330.TW → 2330;美股不變。"""
    return sym.split(".")[0]


def name_of(cfg, sym):
    return ((cfg or {}).get("names") or {}).get(sym) or NAMES.get(sym) or code(sym)


def label(cfg, sym):
    """通知用:「緯穎 6669」;沒有中文名的就只給代號。"""
    n = name_of(cfg, sym)
    return n if n == code(sym) else f"{n} {code(sym)}"
