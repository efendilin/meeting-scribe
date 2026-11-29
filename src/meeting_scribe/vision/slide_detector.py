"""投影片切換偵測。

每張畫面縮小到 320px 寬灰階，與上一張關鍵畫面比較：phash 距離 > 10、SSIM < 0.85（規格），
或明顯變化的像素 > 2%（同版型只換文字的投影片），任一成立視為不同。
變化後需穩定 stable_s 秒（避免動畫、捲動、滑鼠移動誤判）才存成新關鍵畫面：
  slides/slide_{序號:03d}_{秒數:07.1f}.png
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

SMALL_W = 320
PIXEL_DIFF = 25  # 灰階差超過此值才算「明顯變化」的像素


@dataclass
class SlideInfo:
    index: int
    t: float
    path: Path  # 絕對路徑
    rel_path: str  # 相對於 session 資料夾
    updated: bool = False  # True：同一張投影片的逐步出現動畫，圖片已覆蓋更新
    manual: bool = False  # True：使用者手動擷取（📸），不是自動偵測的投影片


class _Small:
    """縮圖灰階 + phash，比較用。"""

    def __init__(self, rgb: np.ndarray) -> None:
        import imagehash
        from PIL import Image

        img = Image.fromarray(rgb)
        h = max(1, round(img.height * SMALL_W / img.width))
        self.gray = np.asarray(img.convert("L").resize((SMALL_W, h), Image.BILINEAR), dtype=np.float64)
        self.hash = imagehash.phash(Image.fromarray(self.gray.astype(np.uint8)))

    def differs(self, other: "_Small", phash_thresh: int, ssim_thresh: float, change_ratio: float) -> bool:
        if self.gray.shape != other.gray.shape:
            return True  # 視窗大小改變
        if self.hash - other.hash > phash_thresh:
            return True
        # 同版型只換文字時 phash / SSIM 變化很小（實測 phash 6–20、SSIM 0.91–0.94），
        # 另以「明顯變化的像素比例」判斷：翻頁 3.5–4.7%，逐行出現 0.5%，游標 0.05%
        if float((np.abs(self.gray - other.gray) > PIXEL_DIFF).mean()) > change_ratio:
            return True
        from skimage.metrics import structural_similarity

        return structural_similarity(self.gray, other.gray, data_range=255.0) < ssim_thresh

    def is_build_of(self, base: "_Small", on_bg: float = 0.9) -> bool:
        """self 是否只是在 base 的空白處「加上」內容（條列逐行出現等動畫）。

        變化的像素若 ≥ 90% 落在 base 的背景色上 → 原有內容沒被改動，視為同一張投影片。
        真正翻頁時原本有字的地方也會變，比例明顯較低。
        """
        if self.gray.shape != base.gray.shape:
            return False
        changed = np.abs(self.gray - base.gray) > PIXEL_DIFF
        n = int(changed.sum())
        if n == 0:
            return True
        bg = np.bincount(base.gray.astype(np.uint8).ravel()).argmax()
        background = np.abs(base.gray - bg) < 12
        return int((changed & background).sum()) / n >= on_bg


class SlideDetector:
    def __init__(self, slides_dir: Path, on_slide: Callable[[SlideInfo], None], *, stable_s: float = 2.0,
                 phash_thresh: int = 10, ssim_thresh: float = 0.85, change_ratio: float = 0.02) -> None:
        self.slides_dir = Path(slides_dir)
        self.on_slide = on_slide
        self.stable_s = stable_s
        self.phash_thresh = phash_thresh
        self.ssim_thresh = ssim_thresh
        self.change_ratio = change_ratio
        self.count = 0
        self._key: _Small | None = None
        self._cand: _Small | None = None
        self._cand_t = 0.0
        self._last: SlideInfo | None = None
        self._lock = threading.Lock()

    def _differs(self, a: _Small, b: _Small) -> bool:
        return a.differs(b, self.phash_thresh, self.ssim_thresh, self.change_ratio)

    def feed(self, t: float, rgb: np.ndarray) -> SlideInfo | None:
        small = _Small(rgb)
        if self._key is not None and not self._differs(small, self._key):
            self._cand = None  # 回到原本的畫面（例如短暫動畫）
            return None
        if self._cand is None or self._differs(small, self._cand):
            self._cand, self._cand_t = small, t  # 新的候選，從這裡開始計時
            if self.stable_s > 0:
                return None
        if t - self._cand_t < self.stable_s:
            return None
        # 候選畫面已穩定 → 成為新的關鍵畫面；若只是同一張的逐步出現動畫，覆蓋更新而不新增
        build = self._key is not None and self._last is not None and self._cand.is_build_of(self._key)
        self._key, self._cand = self._cand, None
        return self._save(self._cand_t, rgb, update=build)

    def save_manual(self, t: float, rgb: np.ndarray) -> SlideInfo:
        """使用者手動擷取（📸）：與自動投影片共用編號，不影響自動偵測的比較基準。"""
        return self._save(t, rgb, manual=True)

    def _save(self, t: float, rgb: np.ndarray, update: bool = False, manual: bool = False) -> SlideInfo:
        from PIL import Image

        # 自動偵測（擷取 thread）與手動擷取（UI / 手機）可能同時呼叫，編號與檔名要互斥
        with self._lock:
            self.slides_dir.mkdir(parents=True, exist_ok=True)
            if update:
                last = self._last
                Image.fromarray(rgb).save(last.path)
                info = SlideInfo(last.index, last.t, last.path, last.rel_path, updated=True)
                log.info("投影片 %d 內容增加（動畫），已更新圖片", last.index)
            else:
                self.count += 1
                name = f"slide_{self.count:03d}_{t:07.1f}.png"
                path = self.slides_dir / name
                Image.fromarray(rgb).save(path)
                info = SlideInfo(self.count, round(t, 1), path, f"{self.slides_dir.name}/{name}", manual=manual)
                log.info("%s %d（%.1f 秒）", "手動擷取" if manual else "偵測到投影片", self.count, t)
            if not manual:
                self._last = info
        try:
            self.on_slide(info)
        except Exception:  # noqa: BLE001
            log.exception("投影片事件處理失敗")
        return info
