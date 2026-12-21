import json
import math
from pathlib import Path

import pytest

from agent import dplan

OFF = Path(__file__).resolve().parent.parent / "official"
# 官方文件(規格、正反例)屬主辦單位,公開版不附;放進 official/ 才會跑這幾個測試
needs_official = pytest.mark.skipif(not (OFF / "D-Plan_TEAM_042_2026-10-28_正例.json").exists(), reason="official/ 不在公開版")


@needs_official
def test_official_positive_example_passes():
    doc = json.loads((OFF / "D-Plan_TEAM_042_2026-10-28_正例.json").read_text(encoding="utf-8"))
    errs, _ = dplan.check(doc)
    assert errs == []


@needs_official
def test_official_negative_example_is_caught():
    doc = json.loads((OFF / "D-Plan_TEAM_043_2026-10-28_反例.json").read_text(encoding="utf-8"))
    errs, _ = dplan.check(doc)
    assert any("I9" in e for e in errs)          # 孤兒決策 D3 → I9


def test_weight_for_round_trips_official_formula():
    nav = 987_654_321.0
    for close in (13100.0, 2440.0, 45.45, 8.12):
        for lots in (1, 2, 37, 600):
            w = dplan.weight_for(lots, close, nav)
            assert math.floor(w * nav / close / 1000) == lots


def test_derive_matches_official_example():
    decs = [{"decision_id": "D1", "ticker": "2330", "target_weight": 0.23},
            {"decision_id": "D2", "ticker": "2891", "target_weight": 0.045}]
    out = dplan.derive(decs, {"2330": 17000}, {"2330": 1480, "2891": 42.5}, 102_000_000)
    assert [(o["ticker"], o["side"], o["shares"]) for o in out] == [("2330", "SELL", 2000), ("2891", "BUY", 108000)]


def test_target_lots_keeps_one_lot_and_cash_floor():
    close = {"A.TW": 16000.0, "B.TW": 100.0}
    lots = dplan.target_lots({"A.TW": 0.003, "B.TW": 0.95, "CASH": 0.047}, close, 1e9, cash_min=0.05)
    assert lots["A.TW"] == 1
    assert sum(n * 1000 * close[s] for s, n in lots.items()) <= 1e9 * 0.95


def test_active_share_conservative_for_truncated_list():
    from agent.activeshare import active_share
    ours = {str(1000 + i): 0.07 for i in range(13)}
    theirs = {str(1000 + i): 0.07 for i in range(10)}          # 只列前 10 大
    raw, norm = active_share(ours, theirs)
    assert raw < 0.01 and norm < 0.01                         # 未知的 11~15 名假設和我們一樣 → 幾乎沒差異
    raw, norm = active_share({"2330": 0.25}, {"1101": 0.1})   # 完全不重疊:正規化後 100%,直接用淨值比例只有 17.5%
    assert abs(raw - 0.175) < 1e-9 and abs(norm - 1) < 1e-9


@needs_official
def test_narrate_rejects_invented_numbers():
    from agent import narrate
    doc = json.loads((OFF / "D-Plan_TEAM_042_2026-10-28_正例.json").read_text(encoding="utf-8"))
    ok = narrate.allowed_numbers(doc)
    assert narrate._valid("SOX 下跌 1.8%、夜盤 -0.52%,依隔夜風險規則調降 2330 至 23%", ok, 20, 1000)
    assert not narrate._valid("SOX 下跌 1.8%,預估明天會再跌 3.7%,所以調降 2330 曝險", ok, 20, 1000)
    assert not narrate._valid("太短", ok, 20, 1000)


@needs_official
def test_narrate_rewrite_with_fake_llm(monkeypatch, tmp_path):
    import types
    import anthropic
    from agent import narrate
    doc = json.loads((OFF / "D-Plan_TEAM_042_2026-10-28_正例.json").read_text(encoding="utf-8"))
    old_i2 = doc["inferences"][1]["logic"]
    reply = {"market_view": {"logic": "隔夜 SOX 跌 1.8%、夜盤 -0.52%,但降息機率 71%,維持中性配置", "counter_evidence": None},
             "inferences": {"I1": {"logic": "SOX 下跌 1.8% 且 TSM ADR 跌 1.5%,依規則調降 2330 至 23%", "counter_evidence": None},
                            "I2": {"logic": "編造:2891 明天會漲 4.4%,所以新建倉", "counter_evidence": None}}}

    class FakeMessages:
        def create(self, **kw):
            return types.SimpleNamespace(
                stop_reason="end_turn", model="claude-haiku-5-5",
                content=[types.SimpleNamespace(type="text", text=json.dumps(reply, ensure_ascii=False))],
                usage=types.SimpleNamespace(input_tokens=1000, output_tokens=500))

    monkeypatch.setattr(anthropic, "Anthropic", lambda: types.SimpleNamespace(messages=FakeMessages()))
    from agent import llm
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(llm, "FILE", tmp_path / "usage.json")
    u = narrate.rewrite(doc, "haiku")
    assert doc["inferences"][0]["logic"].startswith("SOX 下跌 1.8%")      # 合格 → 採用
    assert doc["inferences"][1]["logic"] == old_i2                         # 編造 4.4% → 退回
    assert u["kept"] == 2 and u["rejected"] >= 1
    assert dplan.check(doc)[0] == []


def test_llm_budget_blocks_when_over_cap(monkeypatch, tmp_path):
    from agent import llm
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(llm, "FILE", tmp_path / "usage.json")
    monkeypatch.setattr(llm, "local_ok", lambda: False)   # 有本機模型時 call() 會改用它,不會丟例外
    (tmp_path / "usage.json").write_text(json.dumps({"calls": [{"ts": "2026-10-01T00:00:00", "purpose": "x",
                                                     "model": "m", "input_tokens": 0, "output_tokens": 0,
                                                     "usd": llm.TOTAL_CAP}], "alerted": []}), encoding="utf-8")
    import pytest
    with pytest.raises(llm.BudgetExceeded):
        llm.call("t", "haiku", "s", "u")


def test_env_file_loader(tmp_path, monkeypatch):
    import os
    from agent import _load_env
    f = tmp_path / ".env"
    f.write_text("# 註解\nAICUP_TEST_A=abc\nAICUP_TEST_B=\"q v\"\nAICUP_TEST_EMPTY=\nAICUP_TEST_KEEP=new\n", encoding="utf-8")
    monkeypatch.setenv("AICUP_TEST_KEEP", "old")
    monkeypatch.delenv("AICUP_TEST_A", raising=False)
    _load_env(f)
    assert os.environ["AICUP_TEST_A"] == "abc" and os.environ["AICUP_TEST_B"] == "q v"
    assert os.environ["AICUP_TEST_KEEP"] == "old" and "AICUP_TEST_EMPTY" not in os.environ
    monkeypatch.delenv("AICUP_TEST_A"); monkeypatch.delenv("AICUP_TEST_B")


def test_sync_entries_uses_fill_price_only_after_settlement():
    state = {"sat": {"3711.TW": {"entry": 674.0, "fill_date": "2026-11-03"},
                     "1815.TWO": {"entry": 139.0, "fill_date": "2026-11-06"},
                     "2603.TW": {"entry": 259.6}}}
    dplan.sync_entries(state, {"as_of_date": "2026-11-05"}, vwap=lambda day: {"3711": 631.47})
    assert state["sat"]["3711.TW"] == {"entry": 631.47}             # 校正完就不再查
    assert state["sat"]["1815.TWO"]["fill_date"] == "2026-11-06"     # 還沒成交:不動
    assert state["sat"]["2603.TW"] == {"entry": 259.6}


def test_sync_entries_keeps_pending_when_vwap_missing():
    state = {"sat": {"3711.TW": {"entry": 674.0, "fill_date": "2026-11-03"}}}
    dplan.sync_entries(state, {"as_of_date": "2026-11-05"}, vwap=lambda day: {})
    assert state["sat"]["3711.TW"] == {"entry": 674.0, "fill_date": "2026-11-03"}
