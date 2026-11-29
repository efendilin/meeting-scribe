"""投影片 OCR（RapidOCR，CPU，背景 thread）與術語抽取。

- 每張投影片一偵測到就寫進 slides/slides.json（text 先空白），OCR 完成再補上文字；
  OCR 失敗或關閉時，投影片仍會出現在逐字稿
- 從 OCR 文字抽英文縮寫、含數字的專有名詞，回饋給 ASR initial_prompt
"""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
from pathlib import Path
from typing import Callable

from .slide_detector import SlideInfo

log = logging.getLogger(__name__)

# 用 ASCII 邊界而非 \b：\b 會把中文字當成「字母」，使「COVID-19影響」抓不到完整術語
_L, _R = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"
_TERM_PATTERNS = [
    re.compile(_L + r"[A-Z][A-Z0-9]*(?:[/&\-][A-Z0-9]+)+" + _R),  # PET/CT、R&D、COVID-19
    re.compile(_L + r"[A-Z]{2,}[a-z]+" + _R),  # SUVmax
    re.compile(_L + r"[A-Z][A-Z0-9]{1,}" + _R),  # FDG、KPI、GPT4
    re.compile(_L + r"[A-Za-z]+\d+[A-Za-z0-9]*" + _R),  # iPhone15、H100
    re.compile(_L + r"[a-z]+[A-Z][A-Za-z]+" + _R),  # iPhone、macOS
]


def extract_terms(text: str, max_len: int = 30) -> list[str]:
    """OCR 文字中的英文術語，依出現順序去重。"""
    found: list[tuple[int, str]] = []
    for pat in _TERM_PATTERNS:
        found += [(m.start(), m.group(0)) for m in pat.finditer(text)]
    seen, out = set(), []
    # 同一位置較長的先處理（PET/CT 先於 PET），短的才能被判定為「已包含」
    for _, term in sorted(found, key=lambda x: (x[0], -len(x[1]))):
        # 已被較長的術語包含（例如 PET/CT 裡的 PET）就略過
        if term in seen or len(term) > max_len or any(term in s and term != s for s in seen):
            continue
        seen.add(term)
        out.append(term)
    return out


def rapidocr_fn() -> Callable[[Path], str]:
    from rapidocr_onnxruntime import RapidOCR

    from ..asr.textnorm import to_traditional

    engine = RapidOCR()

    def run(path: Path) -> str:
        result, _ = engine(str(path))
        # RapidOCR 的中文模型常輸出簡體（客户、规劃），統一轉台灣繁體
        return to_traditional("\n".join(r[1] for r in (result or []) if r[1].strip()))

    return run


class OCRWorker:
    def __init__(self, slides_dir: Path, *, enabled: bool = True,
                 on_text: Callable[[SlideInfo, str], None] | None = None,
                 ocr_factory: Callable[[], Callable[[Path], str]] = rapidocr_fn) -> None:
        self.slides_dir = Path(slides_dir)
        self.enabled = enabled
        self.on_text = on_text
        self.ocr_factory = ocr_factory
        self.slides: list[dict] = []
        self._lock = threading.Lock()
        self._q: queue.Queue[SlideInfo | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.enabled:
            self._thread = threading.Thread(target=self._run, name="ocr", daemon=True)
            self._thread.start()

    def submit(self, info: SlideInfo) -> None:
        """新投影片加入清單；info.updated（同一張的動畫更新）則只重跑 OCR。"""
        with self._lock:
            if not any(s["index"] == info.index for s in self.slides):
                entry = {"index": info.index, "t": info.t, "path": info.rel_path, "text": ""}
                if info.manual:
                    entry["manual"] = True
                self.slides.append(entry)
        self._save()
        if self.enabled:
            self._q.put(info)

    def stop(self, timeout: float = 30) -> None:
        """等候剩下的 OCR 完成（最多 timeout 秒）。"""
        if self._thread is not None:
            self._q.put(None)
            self._thread.join(timeout)
            if self._thread.is_alive():
                log.warning("OCR 未在 %.0f 秒內完成，剩餘投影片沒有 OCR 文字", timeout)

    def _run(self) -> None:
        try:
            ocr = self.ocr_factory()
        except Exception:  # noqa: BLE001
            log.exception("OCR 模型載入失敗，投影片不會有 OCR 文字")
            return
        while (info := self._q.get()) is not None:
            try:
                text = ocr(info.path).strip()
            except Exception:  # noqa: BLE001
                log.exception("投影片 %d OCR 失敗", info.index)
                continue
            with self._lock:
                for s in self.slides:
                    if s["index"] == info.index:
                        s["text"] = text
            self._save()
            if self.on_text:
                try:
                    self.on_text(info, text)
                except Exception:  # noqa: BLE001
                    log.exception("OCR 結果處理失敗")

    def _save(self) -> None:
        # submit（擷取 thread）與 OCR thread 都會寫；整段加鎖，Windows 不允許兩邊同時開同一個 tmp 檔
        with self._lock:
            self.slides_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.slides_dir / "slides.json.tmp"
            tmp.write_text(json.dumps(self.slides, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.slides_dir / "slides.json")
