from meeting_scribe.clock import AudioTimeline, SessionClock


class FakeTime:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(sr=1000):
    ft = FakeTime()
    clock = SessionClock(ft)
    clock.start()
    return ft, AudioTimeline(sr, clock, jitter_s=0.05, idle_margin_s=0.3)


def test_clock_relative():
    ft = FakeTime()
    c = SessionClock(ft)
    assert c.now() == 0.0
    c.start()
    ft.t += 2.5
    assert c.now() == 2.5


def test_continuous_stream_no_padding():
    ft, tl = make()
    for _ in range(100):
        ft.t += 0.02
        assert tl.before_chunk(20) == 0
    assert tl.received == 2000 and tl.padded == 0


def test_gap_padded_on_resume():
    """loopback 沉默 3 秒後恢復：補上空窗，讓下一段結尾對齊現在時間。"""
    ft, tl = make()
    ft.t += 1.0
    tl.before_chunk(1000)
    ft.t += 3.0  # 無資料
    pad = tl.before_chunk(20)
    assert pad == 4000 - 1000 - 20
    assert tl.received == 4000


def test_idle_pad_keeps_margin():
    ft, tl = make()
    ft.t += 2.0
    assert tl.idle_pad() == 1700  # 補到 now - 0.3s
    assert tl.idle_pad() == 0
    ft.t += 0.5
    assert tl.idle_pad() == 500
    # 恢復後只補到現在
    pad = tl.before_chunk(20)
    assert tl.received == 2500 and pad == 2500 - 2200 - 20


def test_jitter_ignored():
    ft, tl = make()
    ft.t += 0.04
    assert tl.before_chunk(0) == 0  # 40ms < jitter


def test_finalize_aligns_lengths():
    ft, a = make()
    b = AudioTimeline(1000, a.clock)
    ft.t += 1.0
    a.before_chunk(1000)
    b.before_chunk(400)
    a.finalize(1.2)
    b.finalize(1.2)
    assert a.received == b.received == 1200
