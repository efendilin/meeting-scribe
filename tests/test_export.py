from datetime import datetime

from meeting_scribe.post.export import Slide, TranscriptDoc, export, fmt_srt_ts, render_md, render_srt
from meeting_scribe.post.merge import Utterance

UTTS = [
    Utterance("講者A", "system", 15.2, 18, "今天第一個 case 是……"),
    Utterance("我", "mic", 62.0, 65, "這個 lesion 的 SUVmax 是……"),
]


def doc(**kw):
    return TranscriptDoc(title=kw.pop("title", "週會"), started=datetime(2026, 10, 24, 14, 0), duration=3735,
                         utterances=UTTS, asr_model="breeze-asr-25", **kw)


def test_srt_timestamp():
    assert fmt_srt_ts(0) == "00:00:00,000"
    assert fmt_srt_ts(3725.0456) == "01:02:05,046"


def test_render_md_layout():
    md = render_md(doc(marks=[330.0], slides=[Slide(1, 12.0, None, "Case 1\n65 y/o M")]), "x_slides")
    assert md.startswith("---\ntitle: 週會\ndate: 2026-10-24 14:00\nduration: 01:02:15\nspeakers: [講者A, 我]\n")
    body = md.split("# 週會", 1)[1]
    order = [body.index(s) for s in ("📊 投影片 1", "**講者A** `00:00:15`", "**我** `00:01:02`", "⭐ `00:05:30` 重點標記")]
    assert order == sorted(order)
    assert "![投影片 1](x_slides/slide_001.png)" in md
    assert "> OCR：Case 1\n> 65 y/o M" in md


def test_render_manual_snapshot_heading():
    md = render_md(doc(slides=[Slide(2, 50.0, None, "白板內容", manual=True)]), "x_slides")
    assert "## [00:00:50] 📸 手動擷取 2" in md
    assert "![手動擷取 2](x_slides/slide_002.png)" in md


def test_render_srt():
    srt = render_srt(UTTS)
    assert srt.startswith("1\n00:00:15,200 --> 00:00:18,000\n講者A：今天第一個 case 是……\n")


def test_export_sanitizes_and_never_overwrites(tmp_path):
    d = doc(title='A/B: 會議?')
    first = export(d, tmp_path, export_srt=True)
    second = export(d, tmp_path)
    assert first[0].name == "2026-10-24_1400_A_B_ 會議__逐字稿.md"  # 「?」→「_」
    assert first[1].suffix == ".srt"
    assert second[0].name == "2026-10-24_1400_A_B_ 會議__逐字稿_2.md"


def test_export_live_and_slides(tmp_path):
    img = tmp_path / "s.png"
    img.write_bytes(b"png")
    out = export(doc(live=True, slides=[Slide(1, 1.0, img)]), tmp_path / "out")
    md = out[0].read_text(encoding="utf-8")
    assert out[0].name.endswith("_逐字稿(即時版).md") and "即時版逐字稿" in md
    assert (out[1] / "slide_001.png").read_bytes() == b"png"
    assert f"]({out[1].name}/slide_001.png)" in md
