"""音訊擷取共用骨架：裝置 callback → 佇列 → writer thread（寫 WAV、補零、轉 16k 送出）。

錄音寫檔是最高優先：callback 只做格式轉換與入列；寫檔與下游處理都在 writer thread，
下游（ASR 等）的例外不會中斷寫檔。
"""
from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

from ..clock import AudioTimeline, SessionClock
from .resample import TARGET_SR, StreamResampler, match_channels, to_mono

log = logging.getLogger(__name__)

# 下游 callback：(t0 秒, 16k mono float32)
ChunkConsumer = Callable[[float, np.ndarray], None]


class AudioCaptureError(RuntimeError):
    pass


class AudioCapture:
    channel_name = "audio"

    def __init__(self, clock: SessionClock, wav_path: Path | None) -> None:
        self.clock = clock
        self.wav_path = wav_path
        self.consumers: list[ChunkConsumer] = []
        self.file_rate: int = 0
        self.file_channels: int = 0
        self.level = 0.0  # 最近一段的 RMS（UI 音量表）
        self.timeline: AudioTimeline | None = None
        self._q: queue.Queue[np.ndarray | None] = queue.Queue()
        self._writer: threading.Thread | None = None
        self._wav: sf.SoundFile | None = None
        self._to_file: StreamResampler | None = None  # 裝置格式改變時轉回檔案格式
        self._to_16k: StreamResampler | None = None
        self._out16_samples = 0
        self._running = False

    # ---- 子類別實作 ----
    def _open_stream(self) -> tuple[int, int]:
        """開啟裝置串流並回傳 (sample_rate, channels)。"""
        raise NotImplementedError

    def _close_stream(self) -> None:
        raise NotImplementedError

    # ---- 公用 ----
    def add_consumer(self, fn: ChunkConsumer) -> None:
        self.consumers.append(fn)

    def start(self) -> None:
        rate, ch = self._open_stream()
        self.file_rate, self.file_channels = rate, ch
        self._device_rate, self._device_channels = rate, ch
        self.timeline = AudioTimeline(rate, self.clock)
        self._to_16k = StreamResampler(rate, TARGET_SR)
        if self.wav_path is not None:
            self.wav_path.parent.mkdir(parents=True, exist_ok=True)
            self._wav = sf.SoundFile(self.wav_path, "w", samplerate=rate, channels=ch, subtype="PCM_16")
        self._running = True
        self._writer = threading.Thread(target=self._writer_loop, name=f"{self.channel_name}-writer", daemon=True)
        self._writer.start()
        log.info("%s 擷取開始：%d Hz、%d 聲道 → %s", self.channel_name, rate, ch, self.wav_path)

    def stop(self, end_t: float | None = None) -> None:
        """停止串流；end_t 指定時補零到該秒數（讓所有聲道長度一致）。"""
        if not self._running:
            return
        try:
            self._close_stream()
        except Exception:  # noqa: BLE001
            log.exception("%s 關閉串流失敗", self.channel_name)
        assert self.timeline is not None
        with self.timeline.lock:
            pad = self.timeline.finalize(end_t if end_t is not None else self.clock.now())
            if pad:
                self._q.put(np.zeros((pad, self.file_channels), np.float32))
        self._running = False
        self._q.put(None)
        if self._writer:
            self._writer.join(timeout=10)
        if self._wav is not None:
            self._wav.close()
            self._wav = None
        log.info("%s 擷取結束：%.2f 秒（其中補零 %.2f 秒）", self.channel_name, self.timeline.seconds,
                 self.timeline.padded / self.file_rate)

    @property
    def duration(self) -> float:
        return self.timeline.seconds if self.timeline else 0.0

    def set_device_format(self, rate: int, channels: int) -> None:
        """裝置重開後格式改變（例如換成藍牙耳機）時呼叫，之後的資料會轉回檔案格式。"""
        self._device_rate, self._device_channels = rate, channels
        self._to_file = None if rate == self.file_rate else StreamResampler(rate, self.file_rate, self.file_channels)

    def _ingest(self, frames: np.ndarray) -> None:
        """由裝置 callback 呼叫；frames 為 (n, device_channels) float32。"""
        if not self._running or self.timeline is None:
            return
        frames = match_channels(frames, self.file_channels)
        if self._to_file is not None:
            frames = self._to_file(frames)
            if len(frames) == 0:
                return
        with self.timeline.lock:
            pad = self.timeline.before_chunk(len(frames))
            if pad:
                self._q.put(np.zeros((pad, self.file_channels), np.float32))
            self._q.put(frames.copy())

    def _writer_loop(self) -> None:
        assert self.timeline is not None
        while True:
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                # 沒有資料流入：補零也走佇列，確保與 callback 送入的資料順序一致
                if self._running:
                    with self.timeline.lock:
                        pad = self.timeline.idle_pad()
                        if pad:
                            self._q.put(np.zeros((pad, self.file_channels), np.float32))
                continue
            if item is None:
                self._flush_16k()
                return
            self._write(item)

    def _write(self, frames: np.ndarray) -> None:
        if self._wav is not None:
            try:
                self._wav.write(frames)
            except Exception:  # noqa: BLE001
                log.exception("%s 寫入 WAV 失敗", self.channel_name)
        mono = to_mono(frames)
        self.level = float(np.sqrt(np.mean(mono**2))) if len(mono) else 0.0
        assert self._to_16k is not None
        self._emit(self._to_16k(mono))

    def _flush_16k(self) -> None:
        if self._to_16k is not None:
            self._emit(self._to_16k(np.zeros(0, np.float32), last=True))

    def _emit(self, out: np.ndarray) -> None:
        if len(out) == 0:
            return
        t0 = self._out16_samples / TARGET_SR
        self._out16_samples += len(out)
        for fn in self.consumers:
            try:
                fn(t0, out)
            except Exception:  # noqa: BLE001
                log.exception("%s 下游處理失敗（錄音不受影響）", self.channel_name)
