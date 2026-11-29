"""影像模組關閉時不得載入影像相關套件（規格 Phase 4 驗收）。用子行程確保 sys.modules 乾淨。"""
import subprocess
import sys

CODE = r"""
import sys
from meeting_scribe import recorder
from meeting_scribe.ui import main_window  # GUI 也不應在影像關閉時載入
heavy = [m for m in ("windows_capture", "mss", "rapidocr_onnxruntime", "imagehash", "skimage",
                     "meeting_scribe.vision.live", "meeting_scribe.vision.ocr") if m in sys.modules]
print(heavy)
"""


def test_vision_packages_not_imported_when_disabled():
    out = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, check=True,
                         env={**__import__("os").environ, "QT_QPA_PLATFORM": "offscreen"})
    assert out.stdout.strip().splitlines()[-1] == "[]"


def test_recorder_prompt_includes_ocr_terms_truncated():
    from meeting_scribe.config import Settings
    from meeting_scribe.events import EventBus
    from meeting_scribe.recorder import PROMPT_MAX, Recorder

    r = Recorder(Settings(), EventBus())
    r._glossary = ["KPI"]
    r._on_terms(["FDG", "PET/CT"])
    r._on_terms(["SUVmax", "FDG"])
    assert r.dynamic_terms == ["SUVmax", "FDG", "PET/CT"]
    assert r.prompt() == "KPI、SUVmax、FDG、PET/CT"
    r._on_terms([f"TERM{i:03d}" for i in range(80)])
    assert len(r.prompt()) <= len("KPI、") + PROMPT_MAX
