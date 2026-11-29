import time

import numpy as np

from meeting_scribe.asr.base import Segment
from meeting_scribe.asr.segmenter import Job
from meeting_scribe.asr.worker import ASRWorker, JobQueue
from meeting_scribe.events import EventBus


def job(kind, ch="system", seg=1, t0=0.0, t1=1.0):
    return Job(ch, kind, seg, t0, t1, np.zeros(16000, np.float32))


def test_final_priority():
    q = JobQueue()
    q.put(job("partial", seg=1))
    q.put(job("partial", ch="mic", seg=1))
    q.put(job("final", ch="mic", seg=1))
    assert q.get(0).kind == "final"
    assert q.get(0).kind == "partial"
    assert q.get(0) is None


def test_partial_superseded_same_seg():
    q = JobQueue()
    a, b = job("partial", seg=1, t1=1.5), job("partial", seg=1, t1=3.0)
    q.put(a)
    q.put(b)
    assert len(q) == 1 and q.get(0) is b


def test_partial_backlog_drops_oldest():
    q = JobQueue()
    for s in range(1, 6):
        q.put(job("partial", seg=s))
    assert len(q) == 3
    assert [q.get(0).seg for _ in range(3)] == [3, 4, 5]


def test_partial_after_final_dropped():
    q = JobQueue()
    q.put(job("partial", seg=2))
    q.put(job("final", seg=2))
    q.put(job("partial", seg=2))
    assert len(q) == 1 and q.get(0).kind == "final"


class FakeEngine:
    name = "fake"

    def __init__(self, texts):
        self.texts = list(texts)

    def load(self):
        pass

    def unload(self):
        pass

    def transcribe(self, audio, *, prompt, word_timestamps=False, beam_size=5, vad_filter=False):
        return [Segment(0, 1, self.texts.pop(0))]


def test_worker_emits_normalized_final_and_filters():
    bus = EventBus()
    events = []
    bus.subscribe(events.append)
    saved = []
    w = ASRWorker(FakeEngine(["这个 lesion", "字幕由Amara.org社区提供"]), bus, blacklist=["字幕由Amara.org社群提供"],
                  prompt_fn=lambda: None, now=lambda: 2.0, on_final=saved.append)
    w.start()
    w.submit(job("final", seg=1))
    w.submit(job("final", seg=2))
    w.stop()
    finals = [e for e in events if e["type"] == "final"]
    assert len(finals) == 1
    assert finals[0]["text"] == "這個 lesion" and finals[0]["id"] == "s-0001"
    assert finals[0]["latency"] == 1.0
    assert saved == finals
    assert any(e["type"] == "final_drop" and e["seg"] == 2 for e in events)


def test_worker_load_failure_reports_error():
    class Broken(FakeEngine):
        def load(self):
            raise RuntimeError("no cuda")

    bus = EventBus()
    events = []
    bus.subscribe(events.append)
    w = ASRWorker(Broken([]), bus, blacklist=[], prompt_fn=lambda: None, now=time.monotonic)
    w.start()
    w._thread.join(2)
    assert w.load_error and events[0]["type"] == "error"
