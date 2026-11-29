"""Whisper 幻覺過濾。輸入的 Segment.text 應已經過 textnorm.normalize。"""
from __future__ import annotations

import re
from collections import deque
from typing import Iterable

from .base import Segment
from .textnorm import to_traditional

# 比對時忽略空白與標點
_STRIP = re.compile(r"[\s\W_]+", re.UNICODE)
# 同一片段（≥1 字）連續出現 ≥3 次
_REPEAT = re.compile(r"(.{1,30}?)\1{2,}", re.DOTALL)


def _key(text: str) -> str:
    return _STRIP.sub("", text).lower()


def is_repetitive(text: str, coverage: float = 0.6, min_len: int = 8) -> bool:
    """文字主要由同一片段連續重複 ≥3 次構成。

    重複區段需 ≥ min_len 字，避免把「對對對」「好的好的好的」這類正常口語當成幻覺。
    """
    k = _key(text)
    if len(k) < min_len:
        return False
    covered = sum(len(m.group(0)) for m in _REPEAT.finditer(k) if len(m.group(0)) >= min_len)
    return covered / len(k) >= coverage


class HallucinationFilter:
    def __init__(self, blacklist: Iterable[str] = (), *, no_speech_thresh: float = 0.6, logprob_thresh: float = -1.0,
                 compression_thresh: float = 2.4, max_repeats: int = 2) -> None:
        self.blacklist = [k for k in {_key(to_traditional(p)) for p in blacklist} if k]
        self.no_speech_thresh = no_speech_thresh
        self.logprob_thresh = logprob_thresh
        self.compression_thresh = compression_thresh
        self.max_repeats = max_repeats
        self._recent: deque[str] = deque(maxlen=max_repeats)

    def reason(self, seg: Segment) -> str | None:
        """回傳丟棄原因；保留則回傳 None。不改變跨句狀態。"""
        k = _key(seg.text)
        if not k:
            return "empty"
        if (seg.no_speech_prob is not None and seg.avg_logprob is not None
                and seg.no_speech_prob > self.no_speech_thresh and seg.avg_logprob < self.logprob_thresh):
            return "no_speech"
        if seg.compression_ratio is not None and seg.compression_ratio > self.compression_thresh:
            return "compression"
        if any(b in k for b in self.blacklist):
            return "blacklist"
        if is_repetitive(seg.text):
            return "repetitive"
        return None

    def accept(self, seg: Segment) -> bool:
        """單句檢查 + 跨句重複檢查（同一句連續出現第 3 次起丟棄）。"""
        if self.reason(seg) is not None:
            return False
        k = _key(seg.text)
        if len(self._recent) == self.max_repeats and all(r == k for r in self._recent):
            return False
        self._recent.append(k)
        return True

    def filter(self, segments: Iterable[Segment]) -> list[Segment]:
        return [s for s in segments if self.accept(s)]
