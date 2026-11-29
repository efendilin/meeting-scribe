"""會議視窗畫面擷取（影像模組，可選）。

- 主要：windows-capture（Windows Graphics Capture），依 hwnd 只抓該視窗
- 備援：mss 抓整個螢幕（未選視窗，或 WGC 啟動失敗時）
- 以固定頻率（預設 1 fps）取樣送給 SlideDetector，不保存所有畫面

windows-capture / mss 都在 start() 內才 import，影像模組關閉時不會載入。
"""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from typing import Callable

import numpy as np

from ..clock import SessionClock

log = logging.getLogger(__name__)

# (session 秒數, RGB uint8 HxWx3)
FrameConsumer = Callable[[float, np.ndarray], None]


def list_windows() -> list[dict]:
    """可見、有標題、非工具視窗的頂層視窗：[{hwnd, title}]。"""
    user32 = ctypes.windll.user32
    out: list[dict] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        ex_style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        if ex_style & 0x80:  # WS_EX_TOOLWINDOW
            return True
        out.append({"hwnd": int(hwnd), "title": buf.value})
        return True

    user32.EnumWindows(cb, 0)
    return out


class WindowCapture:
    def __init__(self, clock: SessionClock, on_frame: FrameConsumer, *, hwnd: int | None = None,
                 fps: float = 1.0) -> None:
        self.clock = clock
        self.on_frame = on_frame
        self.hwnd = hwnd
        self.interval = 1.0 / max(fps, 0.1)
        self.mode = ""  # "window" | "screen"
        self._latest: np.ndarray | None = None  # WGC 最新一張（BGRA）
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._control = None
        self._mss = None
        self._thread: threading.Thread | None = None
        self.frames = 0

    def start(self) -> None:
        if self.hwnd is not None:
            try:
                self._start_wgc()
                self.mode = "window"
            except Exception as e:  # noqa: BLE001
                log.warning("無法擷取視窗 %s（%s），改抓整個螢幕", self.hwnd, e)
        if not self.mode:
            import mss

            self._mss = mss.mss
            self.mode = "screen"
        self._stop.clear()
        self._thread = threading.Thread(target=self._sample_loop, name="window-capture", daemon=True)
        self._thread.start()
        log.info("畫面擷取開始：%s（hwnd=%s，每 %.1f 秒一張）", self.mode, self.hwnd, self.interval)

    def stop(self) -> None:
        self._stop.set()
        if self._control is not None:
            try:
                self._control.stop()
            except Exception:  # noqa: BLE001
                log.debug("停止 WGC 擷取時發生例外", exc_info=True)
            self._control = None
        if self._thread is not None:
            self._thread.join(timeout=5)
        log.info("畫面擷取結束：共取樣 %d 張", self.frames)

    # ---- Windows Graphics Capture ----
    def _start_wgc(self) -> None:
        from windows_capture import WindowsCapture

        cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=self.hwnd,
                             minimum_update_interval=int(self.interval * 1000))

        def on_frame_arrived(frame, control):
            if self._stop.is_set():
                control.stop()
                return
            buf = frame.frame_buffer.copy()  # 原始 buffer 在 callback 結束後失效
            with self._lock:
                self._latest = buf

        def on_closed():
            log.warning("被擷取的視窗已關閉，畫面擷取停止")

        cap.frame_handler = on_frame_arrived
        cap.closed_handler = on_closed
        self._control = cap.start_free_threaded()

    def grab_now(self) -> np.ndarray:
        """手動擷取一張（RGB）。持續擷取中用視窗畫面；未啟動持續擷取時單次抓主螢幕。"""
        img = self._grab() if self.mode else None
        if img is None:
            import mss

            with mss.mss() as sct:
                img = np.asarray(sct.grab(sct.monitors[1]))[:, :, 2::-1]
        return np.ascontiguousarray(img)

    # ---- 取樣 ----
    def _grab(self) -> np.ndarray | None:
        if self.mode == "window":
            with self._lock:
                bgra = self._latest
            return None if bgra is None else bgra[:, :, 2::-1]  # BGRA → RGB
        with self._mss() as sct:
            shot = sct.grab(sct.monitors[1])  # 主螢幕
            return np.asarray(shot)[:, :, 2::-1]

    def _sample_loop(self) -> None:
        next_t = 0.0
        while not self._stop.wait(max(0.0, next_t - self.clock.now())):
            t = self.clock.now()
            next_t = t + self.interval
            try:
                img = self._grab()
            except Exception:  # noqa: BLE001
                log.exception("畫面取樣失敗（錄音不受影響）")
                continue
            if img is None:
                continue
            self.frames += 1
            try:
                self.on_frame(t, np.ascontiguousarray(img))
            except Exception:  # noqa: BLE001
                log.exception("投影片偵測失敗（錄音不受影響）")
