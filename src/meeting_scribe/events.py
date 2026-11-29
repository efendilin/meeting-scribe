"""執行緒安全的事件匯流排。

事件是 dict，格式同規格 §4.7 的 WebSocket 事件（partial / final / slide / status / post / error / mark）。
訂閱者在發布者的 thread 被呼叫；GUI 端用 Qt signal 轉回主執行緒。
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)
Event = dict
Subscriber = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._subs: list[Subscriber] = []
        self._lock = threading.Lock()

    def subscribe(self, fn: Subscriber) -> Callable[[], None]:
        with self._lock:
            self._subs.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)

        return unsubscribe

    def publish(self, event: Event) -> None:
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event)
            except Exception:  # noqa: BLE001
                log.exception("事件處理失敗：%s", event.get("type"))
