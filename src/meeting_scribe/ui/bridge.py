"""EventBus（任意 thread）→ Qt signal（主執行緒）。"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from ..events import EventBus


class EventBridge(QObject):
    event = Signal(dict)

    def __init__(self, bus: EventBus) -> None:
        super().__init__()
        # Signal 跨 thread emit 時 Qt 自動以 queued connection 送到接收者所在的主執行緒
        self._unsub = bus.subscribe(self.event.emit)

    def close(self) -> None:
        self._unsub()
