"""錄製中的影像流程：WindowCapture → SlideDetector → OCRWorker，並發布 slide 事件。

只有在開始錄製時勾選「處理影像」才會被 import（Recorder 內 lazy import）。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from ..capture.window import WindowCapture
from ..clock import SessionClock
from ..events import EventBus
from .ocr import OCRWorker, extract_terms
from .slide_detector import SlideDetector, SlideInfo

log = logging.getLogger(__name__)


class LiveVision:
    def __init__(self, clock: SessionClock, session_folder: Path, bus: EventBus, *, hwnd: int | None,
                 fps: float = 1.0, ocr: bool = True, on_terms: Callable[[list[str]], None] | None = None) -> None:
        self.bus = bus
        self.clock = clock
        self.on_terms = on_terms
        slides_dir = Path(session_folder) / "slides"
        self.ocr = OCRWorker(slides_dir, enabled=ocr, on_text=self._on_text)
        self.detector = SlideDetector(slides_dir, self._on_slide)
        self.capture = WindowCapture(clock, self.detector.feed, hwnd=hwnd, fps=fps)

    @property
    def mode(self) -> str:
        return self.capture.mode

    def start(self, continuous: bool = True) -> None:
        """continuous=False：只啟動 OCR，不持續擷取畫面（影像模組沒開、僅供手動擷取時）。"""
        self.ocr.start()
        if continuous:
            self.capture.start()

    def stop(self) -> None:
        self.capture.stop()
        self.ocr.stop()

    def snapshot(self) -> SlideInfo:
        """手動擷取目前畫面，與投影片一樣做 OCR、插入逐字稿。"""
        return self.detector.save_manual(self.clock.now(), self.capture.grab_now())

    def _on_slide(self, info: SlideInfo) -> None:
        self.ocr.submit(info)
        self.bus.publish({"type": "slide", "index": info.index, "t": info.t, "thumb": str(info.path),
                          "updated": info.updated, "manual": info.manual})

    def _on_text(self, info: SlideInfo, text: str) -> None:
        self.bus.publish({"type": "slide_ocr", "index": info.index, "text": text})
        terms = extract_terms(text)
        if terms and self.on_terms:
            self.on_terms(terms)
