"""用假裝置測 AudioCapture：WAV 寫檔、補零、16k 輸出、裝置格式改變。"""
import time

import numpy as np
import soundfile as sf

from meeting_scribe.capture.base import AudioCapture
from meeting_scribe.clock import SessionClock


class FakeCapture(AudioCapture):
    channel_name = "fake"

    def __init__(self, clock, wav_path, rate=48000, ch=2):
        super().__init__(clock, wav_path)
        self.rate, self.ch = rate, ch

    def _open_stream(self):
        return self.rate, self.ch

    def _close_stream(self):
        pass

    def push(self, seconds, value=0.1, rate=None, ch=None):
        n = int(seconds * (rate or self.rate))
        self._ingest(np.full((n, ch or self.ch), value, np.float32))


def test_wav_written_and_gap_filled(tmp_path):
    clock = SessionClock()
    cap = FakeCapture(clock, tmp_path / "a.wav")
    got = []
    cap.add_consumer(lambda t0, x: got.append((t0, len(x))))
    clock.start()
    cap.start()
    cap.push(0.1)
    time.sleep(0.8)  # 模擬 loopback 沒資料 → watchdog 補零
    cap.push(0.1)
    end = clock.now()
    cap.stop(end)
    info = sf.info(str(tmp_path / "a.wav"))
    assert info.samplerate == 48000 and info.channels == 2
    assert abs(info.duration - end) < 0.06
    assert cap.timeline.padded > 0
    total16 = sum(n for _, n in got)
    assert abs(total16 / 16000 - info.duration) < 0.02
    # t0 連續
    t = 0.0
    for t0, n in got:
        assert abs(t0 - t) < 1e-9
        t += n / 16000


def test_consumer_exception_does_not_stop_recording(tmp_path):
    clock = SessionClock()
    cap = FakeCapture(clock, tmp_path / "b.wav", rate=16000, ch=1)

    def boom(t0, x):
        raise RuntimeError("asr crashed")

    cap.add_consumer(boom)
    clock.start()
    cap.start()
    cap.push(0.5)
    time.sleep(0.1)
    cap.stop(0.5)
    assert sf.info(str(tmp_path / "b.wav")).frames >= 8000


def test_device_format_change(tmp_path):
    clock = SessionClock()
    cap = FakeCapture(clock, tmp_path / "c.wav", rate=48000, ch=2)
    clock.start()
    cap.start()
    cap.push(0.2)
    cap.set_device_format(44100, 1)
    cap.push(0.2, rate=44100, ch=1)
    time.sleep(0.1)
    cap.stop(clock.now())
    info = sf.info(str(tmp_path / "c.wav"))
    assert info.samplerate == 48000 and info.channels == 2
