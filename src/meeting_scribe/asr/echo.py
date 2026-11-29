"""回音去重：用喇叭或混音器 loopback 時，麥克風會收到對方聲音，造成「我」重複對方的話。

規則（規格 §3.2）：mic 片段與 ±window 秒內 system 文字相似度 > threshold 視為回音。
以 rapidfuzz.partial_ratio 比對，mic 片段跨越多個 system 片段時也能抓到。
會後精修（post.merge.drop_echo）與即時字幕（EchoTracker）共用 is_echo()。
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass

_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)


def _norm(text: str) -> str:
    return _PUNCT.sub("", text).lower()


def is_echo(mic_text: str, system_text: str, threshold: float = 0.7) -> bool:
    from rapidfuzz import fuzz

    a, b = _norm(mic_text), _norm(system_text)
    return bool(a and b) and fuzz.partial_ratio(a, b) / 100 > threshold


@dataclass
class _Item:
    t0: float
    t1: float
    text: str
    id: str = ""


class EchoTracker:
    """即時字幕用。兩聲道的 final 完成順序不固定：
    - mic 先到：若與已到的 system 相符 → mic_is_echo() 為 True，直接不顯示
    - system 後到：add_system() 回傳要撤回（retract）的 mic final id
    """

    def __init__(self, window: float = 2.0, threshold: float = 0.7, keep_s: float = 60.0) -> None:
        self.window, self.threshold, self.keep_s = window, threshold, keep_s
        self._system: list[_Item] = []
        self._mic: list[_Item] = []
        self._lock = threading.Lock()

    def _near(self, items: list[_Item], t0: float, t1: float) -> list[_Item]:
        return [i for i in items if i.t1 >= t0 - self.window and i.t0 <= t1 + self.window]

    def _prune(self, now_t: float) -> None:
        self._system = [i for i in self._system if i.t1 >= now_t - self.keep_s]
        self._mic = [i for i in self._mic if i.t1 >= now_t - self.keep_s]

    def mic_is_echo(self, t0: float, t1: float, text: str) -> bool:
        with self._lock:
            near = "".join(i.text for i in self._near(self._system, t0, t1))
        return is_echo(text, near, self.threshold)

    def add_mic(self, id_: str, t0: float, t1: float, text: str) -> None:
        with self._lock:
            self._mic.append(_Item(t0, t1, text, id_))
            self._prune(t1)

    def add_system(self, t0: float, t1: float, text: str) -> list[str]:
        with self._lock:
            self._system.append(_Item(t0, t1, text))
            self._prune(t1)
            retract = []
            for m in self._near(self._mic, t0, t1):
                near = "".join(i.text for i in self._near(self._system, m.t0, m.t1))
                if is_echo(m.text, near, self.threshold):
                    retract.append(m.id)
            self._mic = [m for m in self._mic if m.id not in retract]
            return retract
