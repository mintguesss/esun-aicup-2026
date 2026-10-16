from agent import rules
from agent.rules import CASH, TSMC
from agent.universe import rank

UNI = {TSMC} | {f"{1000 + i}.TW" for i in range(40)}
FILL = [TSMC] + sorted(UNI - {TSMC})


def ok_weights(n=22):
    w = {TSMC: 0.22}
    others = sorted(UNI - {TSMC})[:n - 1]
    for s in others:
        w[s] = 0.75 / len(others)
    w[CASH] = 0.03
    return w


def test_valid_portfolio_passes():
    assert rules.check(ok_weights(), UNI) == []


def test_each_rule_is_caught():
    w = ok_weights()
    w[TSMC], w[CASH] = 0.26, -0.01
    errs = " ".join(rules.check(w, UNI))
    assert "2330.TW" in errs and "負權重" in errs
    assert any("持股" in e for e in rules.check(ok_weights(15), UNI))
    w = ok_weights()
    w["9999.TW"] = w.pop("1000.TW")
    assert any("不在股票池" in e for e in rules.check(w, UNI))
    w = ok_weights()
    w["1000.TW"] += 0.10
    w[CASH] -= 0.10
    assert any("超過上限 10%" in e for e in rules.check(w, UNI))


def test_cash_and_active_share():
    w = {s: v * 0.7 for s, v in ok_weights().items() if s != CASH}
    w[CASH] = 1 - sum(w.values())
    assert any("現金" in e for e in rules.check(w, UNI))
    bench = {s: v for s, v in ok_weights().items() if s != CASH}
    assert any("Active Share" in e for e in rules.check(ok_weights(), UNI, bench))
    assert rules.active_share({"A": 0.5, "B": 0.5}, {"C": 1.0}) == 1.0


def test_fix_repairs_everything():
    bad = {TSMC: 0.40, "1000.TW": 0.30, "1001.TW": 0.05, "9999.TW": 0.05, CASH: 0.20}
    w = rules.fix(bad, UNI, FILL)
    assert rules.check(w, UNI) == []
    assert w[TSMC] <= 0.235 + 1e-9 and w["1000.TW"] <= 0.085 + 1e-9
    assert 0.005 - 1e-9 <= w[CASH] <= 0.21 + 1e-9


def test_fix_trims_too_many_holdings():
    w = {s: 0.9 / 35 for s in sorted(UNI)[:35]}
    w[CASH] = 0.1
    assert rules.check(rules.fix(w, UNI, FILL), UNI) == []


def test_rank_universe():
    prof = [{"公司代號": "2330", "公司簡稱": "台積電", "已發行普通股數或TDR原股發行股數": "100"},
            {"公司代號": "1101", "公司簡稱": "台泥", "已發行普通股數或TDR原股發行股數": "100"}]
    daily = [{"Code": "2330", "Name": "台積電", "ClosingPrice": "1000"},
             {"Code": "1101", "Name": "台泥", "ClosingPrice": "20"},
             {"Code": "0050", "Name": "元大台灣50", "ClosingPrice": "100"}]
    otc = [{"SecuritiesCompanyCode": "5274", "CompanyName": "信驊", "Close": "15,000", "Capitals": "10"},
           {"SecuritiesCompanyCode": "006201", "CompanyName": "ETF", "Close": "40", "Capitals": "1000"}]
    r = rank(prof, daily, otc, n_twse=1, n_tpex=5)
    assert [x["symbol"] for x in r] == ["2330.TW", "5274.TWO"]


def test_lots_keep_small_positions_and_pass_rules():
    import pandas as pd
    from agent.run import lot_weights, to_lots
    px = pd.Series({s: 100.0 for s in UNI})
    px["1000.TW"] = 16000.0                       # 一張 = 淨值 1.6%,比 0.3% 的目標大
    w = ok_weights(20)
    w["1000.TW"], w[CASH] = 0.003, w[CASH] + w["1000.TW"] - 0.003
    sh = to_lots(w, px, 1e9)
    assert sh["1000.TW"] == 1000 and len(sh) == 20
    real = lot_weights(sh, px, 1e9)
    assert rules.check(real, UNI) == [] and real[CASH] >= 0.005 - 1e-9


def test_sync_parse_and_apply(tmp_path):
    from agent import sync
    f = tmp_path / "h.csv"
    f.write_text("symbol,shares\n2330,15000\n2377.TW,\"120,000\"\nCASH,1000\n", encoding="utf-8")
    shares, cash = sync.parse(f)
    assert shares == {"2330.TW": 15000, "2377.TW": 120000} and cash == 1000
    st = {"shares": {"2330.TW": 14000, "2454.TW": 1000}, "sat": {"2454.TW": {}, "2377.TW": {}}}
    diff = sync.apply(st, shares, cash)
    assert diff == {"2330.TW": 1000, "2377.TW": 120000, "2454.TW": -1000} and list(st["sat"]) == ["2377.TW"]
