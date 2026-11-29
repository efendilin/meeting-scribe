"""「不保留錄音檔」模式：錄音只以 16 kHz 單聲道 int16 存在記憶體，不寫入硬碟。

所有聲道共用一個上限（MemoryBudget）。達到上限後停止累積（即時字幕不受影響），
並透過 on_full 通知一次；會後精修只涵蓋上限之前的部分。
"""
from __future__ import annotations

import threading
from typing import Callable

import numpy as np

from .resample import TARGET_SR


class MemoryBudget:
    def __init__(self, limit_bytes: int, on_full: Callable[[], None] | None = None) -> None:
        self.limit = limit_bytes
        self.used = 0
        self.full = False
        self.on_full = on_full
        self._lock = threading.Lock()

    def reserve(self, nbytes: int) -> bool:
        notify = False
        with self._lock:
            if self.full:
                return False
            if self.used + nbytes > self.limit:
                self.full = notify = True
            else:
                self.used += nbytes
        if notify and self.on_full:
            self.on_full()
        return not notify

    def release(self, nbytes: int) -> None:
        with self._lock:
            self.used = max(0, self.used - nbytes)


class MemoryAudioBuffer:
    """接在 AudioCapture 的 16k 輸出後（add_consumer），t0 連續。"""

    def __init__(self, budget: MemoryBudget) -> None:
        self.budget = budget
        self._chunks: list[np.ndarray] = []
        self._samples = 0
        self._lock = threading.Lock()

    def __call__(self, t0: float, audio: np.ndarray) -> None:
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
        if not self.budget.reserve(pcm.nbytes):
            return
        with self._lock:
            self._chunks.append(pcm)
            self._samples += len(pcm)

    @property
    def seconds(self) -> float:
        return self._samples / TARGET_SR

    @property
    def nbytes(self) -> int:
        return self._samples * 2

    def to_float32(self) -> np.ndarray:
        """整段 16k float32（給會後精修）。"""
        with self._lock:
            if not self._chunks:
                return np.zeros(0, np.float32)
            self._chunks = [np.concatenate(self._chunks)]
            return self._chunks[0].astype(np.float32) / 32767

    def clear(self) -> None:
        with self._lock:
            nbytes = self._samples * 2
            self._chunks = []
            self._samples = 0
        self.budget.release(nbytes)
