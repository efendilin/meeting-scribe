"""SlideDetector：用合成畫面模擬翻頁、動畫、滑鼠、影片畫面。"""
import numpy as np
import pytest

pytest.importorskip("imagehash")
from meeting_scribe.vision.slide_detector import SlideDetector  # noqa: E402

H, W = 540, 960


def slide(seed: int) -> np.ndarray:
    """每頁不同的「投影片」：白底 + 不同位置的色塊與文字列。"""
    rng = np.random.default_rng(seed)
    img = np.full((H, W, 3), 245, np.uint8)
    img[40:110, 60:900] = rng.integers(0, 120, 3)  # 標題列
    for i in range(6):
        y = 160 + i * 55
        x2 = int(rng.integers(300, 880))
        img[y:y + 22, 90:x2] = rng.integers(0, 160, 3)
    bx, by = int(rng.integers(500, 800)), int(rng.integers(150, 400))
    img[by:by + 120, bx:bx + 140] = rng.integers(0, 255, 3)
    return img


def with_cursor(img: np.ndarray, x: int, y: int) -> np.ndarray:
    out = img.copy()
    out[y:y + 20, x:x + 12] = 0
    return out


@pytest.fixture
def run(tmp_path):
    def _run(frames):
        got = []
        det = SlideDetector(tmp_path / "slides", got.append)
        for t, img in frames:
            det.feed(float(t), img)
        return got
    return _run


def test_slide_changes_detected_after_stable_period(run):
    frames = [(t, slide(1)) for t in range(0, 10)]
    frames += [(t, slide(2)) for t in range(10, 20)]
    frames += [(t, slide(3)) for t in range(20, 26)]
    got = run(frames)
    assert [s.index for s in got] == [1, 2, 3]
    assert [s.t for s in got] == [0.0, 10.0, 20.0]
    assert got[1].path.name == "slide_002_00010.0.png" and got[1].path.exists()
    assert got[1].rel_path == "slides/slide_002_00010.0.png"


def test_mouse_movement_is_not_a_slide(run):
    base = slide(1)
    frames = [(t, with_cursor(base, 100 + t * 30, 200 + t * 10)) for t in range(0, 15)]
    assert len(run(frames)) == 1


def test_short_transition_is_ignored(run):
    """翻頁動畫只出現 1 秒，不算新投影片。"""
    a, b = slide(1), slide(2)
    blend = ((a.astype(int) + b.astype(int)) // 2).astype(np.uint8)
    frames = [(t, a) for t in range(0, 5)] + [(5, blend)] + [(t, b) for t in range(6, 12)]
    assert [s.t for s in run(frames)] == [0.0, 6.0]


def test_video_like_content_never_stable(run):
    """每秒都在變的畫面（影片、鏡頭）不產生投影片。"""
    frames = [(t, slide(100 + t)) for t in range(0, 20)]
    assert run(frames) == []


def text_slide(title: str, bullets: list[str]) -> np.ndarray:
    """同一個版型、只有文字不同的投影片（真實簡報最常見）。"""
    from PIL import Image, ImageDraw, ImageFont

    try:
        font_t = ImageFont.truetype("C:/Windows/Fonts/msjhbd.ttc", 48)
        font_b = ImageFont.truetype("C:/Windows/Fonts/msjh.ttc", 34)
    except OSError:
        pytest.skip("需要 Windows 中文字型")
    img = Image.new("RGB", (W, H), (250, 250, 247))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 100], fill=(40, 70, 140))
    d.text((40, 22), title, font=font_t, fill="white")
    for j, b in enumerate(bullets):
        d.text((70, 150 + j * 80), f"• {b}", font=font_b, fill=(30, 30, 30))
    return np.asarray(img)


def test_same_template_text_only_changes(run):
    a = text_slide("第三季營運報告", ["Q3 KPI Review", "營收成長 12%", "新客戶 340 家"])
    b = text_slide("產品路線圖", ["iPhone15 相容性測試", "API v2 上線時程", "R&D 人力規劃"])
    c = text_slide("風險與對策", ["供應鏈延遲", "COVID-19 影響評估", "備援方案 B"])
    frames = [(t, a) for t in range(0, 6)] + [(t, b) for t in range(6, 12)] + [(t, c) for t in range(12, 18)]
    assert [s.t for s in run(frames)] == [0.0, 6.0, 12.0]


def test_bullet_build_animation_is_same_slide(run):
    """條列逐行出現（簡報動畫）不算新投影片。"""
    bullets = ["供應鏈延遲", "COVID-19 影響評估", "備援方案 B"]
    frames = [(t, text_slide("風險與對策", bullets[:1 + t // 4])) for t in range(0, 12)]
    got = run(frames)
    assert {s.index for s in got} == {1}
    assert got[-1].updated and got[-1].t == 0.0  # 圖片更新為完整版，時間仍是第一次出現


def test_manual_snapshot_shares_numbering_and_keeps_baseline(tmp_path):
    got = []
    det = SlideDetector(tmp_path / "slides", got.append)
    a, b = slide(1), slide(2)
    for t in range(0, 4):
        det.feed(float(t), a)
    m = det.save_manual(4.5, b)  # 手動擷取別的畫面
    for t in range(5, 10):
        det.feed(float(t), a)  # 自動偵測仍以 a 為基準，不會因手動擷取多出一張
    assert [(s.index, s.manual) for s in got] == [(1, False), (2, True)]
    assert m.path.name == "slide_002_00004.5.png" and m.path.exists()


def test_returning_to_same_slide_is_not_new(run):
    a, b = slide(1), slide(2)
    frames = [(t, a) for t in range(0, 5)] + [(5, b)] + [(t, a) for t in range(6, 12)]
    assert len(run(frames)) == 1
