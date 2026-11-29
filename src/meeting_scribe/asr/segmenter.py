"""每聲道一個的切段狀態機。

- VAD 逐 frame（512 樣本 / 32ms）判斷語音
- 語音開始 → 累積 buffer（含 ~300ms pre-roll，避免切掉字頭）
- 每累積 partial_interval_s 新語音 → partial job
- 靜音 ≥ min_silence_ms 或 buffer ≥ max_segment_s → final job，清空 buffer
- 實際語音 < min_speech_ms 的片段丟棄
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable, Literal

import numpy as np

from .base import SAMPLE_RATE

FRAME = 512


@dataclass
class Job:
    channel: str
    kind: Literal["partial", "final"]
    seg: int  # 該聲道第幾句，partial 與 final 共用
    t0: float
    t1: float
    audio: np.ndarray
    created: float = 0.0  # 送出當下的 session 時間，用來算延遲


class Segmenter:
    def __init__(self, channel: str, vad: Callable[[np.ndarray], float], emit: Callable[[Job], None], *,
                 min_silence_ms: int = 600, max_segment_s: float = 15, partial_interval_s: float = 1.5,
                 min_speech_ms: int = 300, start_thresh: float = 0.5, end_thresh: float = 0.35,
                 preroll_ms: int = 300, tail_ms: int = 200, now: Callable[[], float] | None = None) -> None:
        self.channel = channel
        self.vad = vad
        self.emit = emit
        self.now = now or (lambda: 0.0)
        ms = SAMPLE_RATE // 1000
        self.min_silence_frames = max(1, min_silence_ms * ms // FRAME)
        self.max_samples = int(max_segment_s * SAMPLE_RATE)
        self.partial_samples = int(partial_interval_s * SAMPLE_RATE)
        self.min_speech_frames = max(1, min_speech_ms * ms // FRAME)
        self.tail_frames = tail_ms * ms // FRAME
        self.start_thresh, self.end_thresh = start_thresh, end_thresh
        self._preroll: deque[np.ndarray] = deque(maxlen=max(1, preroll_ms * ms // FRAME))
        self._pending = np.zeros(0, np.float32)
        self._pending_t0 = 0.0  # _pending 第一個樣本的時間
        self._frames: list[np.ndarray] = []
        self._seg_t0 = 0.0
        self._in_speech = False
        self._voiced = 0
        self._silence = 0
        self._since_partial = 0
        self.seg_counter = 0

    # ---- 輸入 ----
    def feed(self, t0: float, audio: np.ndarray) -> None:
        """t0：audio 第一個樣本的 session 秒數（由 AudioCapture 提供，連續）。"""
        if len(self._pending) == 0:
            self._pending_t0 = t0
        self._pending = np.concatenate([self._pending, audio.astype(np.float32, copy=False)])
        n = len(self._pending) // FRAME
        for i in range(n):
            frame = self._pending[i * FRAME:(i + 1) * FRAME]
            self._step(frame, self._pending_t0 + i * FRAME / SAMPLE_RATE)
        self._pending = self._pending[n * FRAME:]
        self._pending_t0 += n * FRAME / SAMPLE_RATE

    def flush(self) -> None:
        """停止錄製時把進行中的句子送 final。"""
        if self._in_speech:
            self._finalize(trim_tail=False)

    # ---- 狀態機 ----
    def _step(self, frame: np.ndarray, t: float) -> None:
        prob = self.vad(frame)
        if not self._in_speech:
            if prob >= self.start_thresh:
                self._in_speech = True
                self._frames = list(self._preroll)
                self._seg_t0 = t - len(self._frames) * FRAME / SAMPLE_RATE
                self._preroll.clear()
                self._voiced = self._silence = self._since_partial = 0
                self.seg_counter += 1
                self._append(frame, voiced=True)
            else:
                self._preroll.append(frame)
            return

        self._append(frame, voiced=prob >= self.end_thresh)
        if self._silence >= self.min_silence_frames:
            self._finalize(trim_tail=True)
        elif len(self._frames) * FRAME >= self.max_samples:
            self._finalize(trim_tail=False, keep_going=True)
        elif self._since_partial >= self.partial_samples:
            self._since_partial = 0
            self._send("partial", self._frames)

    def _append(self, frame: np.ndarray, voiced: bool) -> None:
        self._frames.append(frame)
        if voiced:
            self._voiced += 1
            self._silence = 0
            self._since_partial += FRAME
        else:
            self._silence += 1

    def _finalize(self, trim_tail: bool, keep_going: bool = False) -> None:
        frames = self._frames
        if trim_tail and self._silence > self.tail_frames:
            frames = frames[: len(frames) - (self._silence - self.tail_frames)]
        if self._voiced >= self.min_speech_frames:
            self._send("final", frames)
        if keep_going:
            # 超過最長長度強制切段，語音仍在進行 → 直接開新句
            self._seg_t0 += len(self._frames) * FRAME / SAMPLE_RATE
            self._frames = []
            self._voiced = self._silence = self._since_partial = 0
            self.seg_counter += 1
        else:
            self._in_speech = False
            self._frames = []
            self._preroll.clear()

    def _send(self, kind: str, frames: list[np.ndarray]) -> None:
        if not frames:
            return
        audio = np.concatenate(frames)
        self.emit(Job(self.channel, kind, self.seg_counter, self._seg_t0,
                      self._seg_t0 + len(audio) / SAMPLE_RATE, audio, self.now()))
