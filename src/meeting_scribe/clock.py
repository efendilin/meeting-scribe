"""SessionClock 與音訊時間軸（補零邏輯）。

音訊時間以「已接收樣本數 / 取樣率」為準；perf_counter 只用來判斷要不要補零。
"""
from __future__ import annotations

import threading
import time
from typing import Callable


class SessionClock:
    def __init__(self, time_fn: Callable[[], float] = time.perf_counter) -> None:
        self._time_fn = time_fn
        self._t0: float | None = None

    def start(self) -> None:
        self._t0 = self._time_fn()

    @property
    def started(self) -> bool:
        return self._t0 is not None

    def now(self) -> float:
        """錄製開始後的相對秒數；尚未開始時為 0。"""
        if self._t0 is None:
            return 0.0
        return self._time_fn() - self._t0


class AudioTimeline:
    """追蹤單一音訊串流的樣本數，計算需要補多少靜音才能對齊 SessionClock。

    - before_chunk(n)：資料到達時呼叫。若「現在時間」比（已收樣本+本段）多出 jitter_s 以上，
      代表前面有空窗（例如 WASAPI loopback 在沒有聲音時不送資料），回傳要先補的零樣本數。
    - idle_pad()：沒有資料流入時由 watchdog 定期呼叫，補到 now - idle_margin_s。
    - finalize(end_t)：停止時補到指定秒數，讓兩聲道長度一致。
    呼叫端需自行加鎖，讓「計算補零 → 送入佇列」與資料送入保持同一順序。
    """

    def __init__(self, sample_rate: int, clock: SessionClock, *, jitter_s: float = 0.05, idle_margin_s: float = 0.3) -> None:
        self.sample_rate = sample_rate
        self.clock = clock
        self.jitter = int(jitter_s * sample_rate)
        self.idle_margin_s = idle_margin_s
        self.received = 0
        self.padded = 0
        self.lock = threading.Lock()

    @property
    def seconds(self) -> float:
        return self.received / self.sample_rate

    def _expected(self, t: float) -> int:
        return int(t * self.sample_rate)

    def _take(self, pad: int) -> int:
        if pad <= 0:
            return 0
        self.received += pad
        self.padded += pad
        return pad

    def before_chunk(self, n: int) -> int:
        deficit = self._expected(self.clock.now()) - (self.received + n)
        pad = self._take(deficit) if deficit > self.jitter else 0
        self.received += n
        return pad

    def idle_pad(self) -> int:
        return self._take(self._expected(self.clock.now() - self.idle_margin_s) - self.received)

    def finalize(self, end_t: float) -> int:
        return self._take(self._expected(end_t) - self.received)
