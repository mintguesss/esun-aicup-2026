"""ETF 投資策略說明文件(官方格式:ETF 名稱 / 投資主題 / 投資理念),10/21~10/26 上傳 PDF。

由 Agent 依策略參數(strategy.AGGRESSIVE)產生內容,填進 official/ETF投資策略說明文件_空白格式_v1.docx,
再用 Word 轉成 PDF。字數限制:名稱 20 字內且以「主動」開頭、主題 50 字內、理念 100~300 字。

    python -m agent.prospectus      產生 docs/ETF投資策略說明文件_<名稱>.docx 與 .pdf
"""
import sys

from . import strategy as S
from .paths import ROOT

TEMPLATE = ROOT / "official" / "ETF投資策略說明文件_空白格式_v1.docx"


def content(p=S.AGGRESSIVE):
    name = "主動台股成長動能"
    theme = "從官方150檔中挑選股價動能強且營收成長加速的非金融股,集中持有並以紀律汰弱留強"
    idea = (
        "本ETF結合「價格動能」與「營收成長加速」:近3個月股價表現領先、且月營收年增率正在加速的公司,"
        "代表市場資金與公司營運同步轉強,往往在之後數週到數月延續強勢。AI Agent每日以官方150檔中的非金融股為範圍,"
        "依「近3個月股價報酬」與「月營收年增加速」兩項因子計算選股分數,"
        f"集中持有前{p.n_sat}名(每檔約{p.sat_w / p.n_sat:.0%}),其後名次以小部位補足至20檔,"
        f"並以{p.trail_ma}日均線、{-p.stop:.0%}停損與排名汰弱留強;"
        "大盤跌破長期均線時降低持股、提高現金,並以AI判讀新聞與重大訊息排除重大利空個股。"
        "目標是在嚴守持股與現金限制下,追求長期優於大盤的報酬。"
    )
    assert name.startswith("主動") and len(name) <= 20, len(name)
    assert len(theme) <= 50, len(theme)
    assert 100 <= len(idea) <= 300, len(idea)
    return name, theme, idea


def write(out_dir=ROOT / "docs"):
    import docx
    name, theme, idea = content()
    d = docx.Document(str(TEMPLATE))
    t = d.tables[0]
    for row, val in zip(t.rows, (name, theme, idea)):
        row.cells[1].text = val
    f = out_dir / f"ETF投資策略說明文件_{name}.docx"
    d.save(str(f))
    pdf = f.with_suffix(".pdf")
    try:
        import win32com.client
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        try:
            doc = word.Documents.Open(str(f))
            doc.SaveAs(str(pdf), FileFormat=17)          # 17 = PDF
            doc.Close(False)
        finally:
            word.Quit()
    except Exception as e:
        print(f"[warn] 轉 PDF 失敗(需要 Word):{e};請用 Word 開啟 {f.name} 另存 PDF")
        pdf = None
    return f, pdf, (name, theme, idea)


def main():
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8")
    f, pdf, (name, theme, idea) = write()
    print(f"ETF 名稱({len(name)} 字):{name}\n投資主題({len(theme)} 字):{theme}\n投資理念({len(idea)} 字):{idea}")
    print(f"\n→ {f}" + (f"\n→ {pdf}" if pdf else ""))


if __name__ == "__main__":
    main()
