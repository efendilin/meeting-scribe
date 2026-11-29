"""降混 + soxr 串流重取樣。"""
from __future__ import annotations

import numpy as np
import soxr

TARGET_SR = 16000


def to_mono(frames: np.ndarray) -> np.ndarray:
    if frames.ndim == 1:
        return frames.astype(np.float32, copy=False)
    return frames.mean(axis=1, dtype=np.float32)


def match_channels(frames: np.ndarray, channels: int) -> np.ndarray:
    """把 (n, c) 轉成 (n, channels)：降混或複製。"""
    if frames.ndim == 1:
        frames = frames[:, None]
    if frames.shape[1] == channels:
        return frames
    mono = frames.mean(axis=1, keepdims=True, dtype=np.float32)
    return np.repeat(mono, channels, axis=1)


class StreamResampler:
    """維持狀態的串流重取樣器；同取樣率時直接回傳。"""

    def __init__(self, in_rate: int, out_rate: int, channels: int = 1) -> None:
        self.in_rate, self.out_rate, self.channels = in_rate, out_rate, channels
        self._rs = None if in_rate == out_rate else soxr.ResampleStream(in_rate, out_rate, channels, dtype="float32", quality="HQ")

    def __call__(self, x: np.ndarray, last: bool = False) -> np.ndarray:
        x = np.ascontiguousarray(x, dtype=np.float32)
        if self._rs is None:
            return x
        return self._rs.resample_chunk(x, last=last)


def resample_file_audio(audio: np.ndarray, sr: int, target_sr: int = TARGET_SR) -> np.ndarray:
    """整段音訊轉 16k mono float32（離線辨識用）。"""
    mono = to_mono(audio)
    if sr == target_sr:
        return mono
    return soxr.resample(mono, sr, target_sr, quality="HQ").astype(np.float32)
