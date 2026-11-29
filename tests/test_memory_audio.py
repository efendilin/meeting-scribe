import numpy as np

from meeting_scribe.capture.memory_audio import MemoryAudioBuffer, MemoryBudget


def test_stores_int16_and_roundtrips():
    buf = MemoryAudioBuffer(MemoryBudget(10_000_000))
    x = np.linspace(-1, 1, 16000, dtype=np.float32)
    buf(0.0, x)
    buf(1.0, x)
    assert buf.seconds == 2.0 and buf.nbytes == 64000
    y = buf.to_float32()
    assert len(y) == 32000 and np.abs(y[:16000] - x).max() < 1e-4


def test_shared_budget_stops_and_notifies_once():
    calls = []
    budget = MemoryBudget(48000, on_full=lambda: calls.append(1))  # 1.5 秒 16k int16
    a, b = MemoryAudioBuffer(budget), MemoryAudioBuffer(budget)
    chunk = np.zeros(8000, np.float32)  # 16000 bytes
    a(0, chunk)
    b(0, chunk)
    a(0.5, chunk)
    b(0.5, chunk)  # 超過上限
    a(1.0, chunk)
    assert calls == [1]
    assert a.nbytes + b.nbytes == 48000
    a.clear()
    assert budget.used == 16000
