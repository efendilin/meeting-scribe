import json
from pathlib import Path

from meeting_scribe.vision.ocr import OCRWorker, extract_terms
from meeting_scribe.vision.slide_detector import SlideInfo


def test_extract_terms():
    text = "Case 1 — 65 y/o M, FDG PET/CT\nSUVmax 8.5，建議 biopsy\nCOVID-19 與 iPhone15、KPI 追蹤"
    terms = extract_terms(text)
    assert terms[:3] == ["FDG", "PET/CT", "SUVmax"]
    assert {"COVID-19", "iPhone15", "KPI"} <= set(terms)
    assert "PET" not in terms and "Case" not in terms and "biopsy" not in terms
    assert extract_terms("·COVID-19影響評估、R&D人力") == ["COVID-19", "R&D"]


def info(tmp_path, i, t):
    p = tmp_path / "slides" / f"slide_{i:03d}_{t:07.1f}.png"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"png")
    return SlideInfo(i, t, p, f"slides/{p.name}")


def test_worker_writes_slides_json_and_reports_text(tmp_path):
    texts = {1: "議程\nQ3 KPI", 2: "架構 R&D"}
    got = []
    w = OCRWorker(tmp_path / "slides", on_text=lambda s, t: got.append((s.index, t)),
                  ocr_factory=lambda: (lambda path: texts[int(Path(path).name[6:9])]))
    w.start()
    w.submit(info(tmp_path, 1, 12.3))
    w.submit(info(tmp_path, 2, 80.0))
    w.stop()
    data = json.loads((tmp_path / "slides" / "slides.json").read_text(encoding="utf-8"))
    assert data == [
        {"index": 1, "t": 12.3, "path": "slides/slide_001_00012.3.png", "text": "議程\nQ3 KPI"},
        {"index": 2, "t": 80.0, "path": "slides/slide_002_00080.0.png", "text": "架構 R&D"},
    ]
    assert got == [(1, "議程\nQ3 KPI"), (2, "架構 R&D")]


def test_manual_flag_written_to_slides_json(tmp_path):
    w = OCRWorker(tmp_path / "slides", enabled=False)
    i = info(tmp_path, 1, 3.0)
    i.manual = True
    w.submit(i)
    assert json.loads((tmp_path / "slides" / "slides.json").read_text(encoding="utf-8"))[0]["manual"] is True


def test_ocr_disabled_or_failing_still_records_slides(tmp_path):
    w = OCRWorker(tmp_path / "slides", enabled=False)
    w.start()
    w.submit(info(tmp_path, 1, 1.0))
    w.stop()
    assert json.loads((tmp_path / "slides" / "slides.json").read_text(encoding="utf-8"))[0]["text"] == ""

    def broken():
        raise RuntimeError("no model")

    w2 = OCRWorker(tmp_path / "s2", ocr_factory=broken)
    w2.start()
    w2.submit(info(tmp_path, 1, 1.0))
    w2.stop(timeout=2)
    assert len(w2.slides) == 1
