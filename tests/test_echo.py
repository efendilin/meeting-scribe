import numpy as np

from meeting_scribe.asr.base import Segment
from meeting_scribe.asr.echo import EchoTracker, is_echo
from meeting_scribe.asr.segmenter import Job
from meeting_scribe.asr.worker import ASRWorker
from meeting_scribe.events import EventBus


def test_is_echo():
    assert is_echo("後來我們就去那間誠品", "總之我們吃完飯之後後來我們就去那間誠品書局")
    assert not is_echo("我覺得可以", "總之我們吃完飯之後")
    assert not is_echo("", "任何")


def test_tracker_mic_after_system():
    tr = EchoTracker()
    assert tr.add_system(10.0, 13.0, "後來我們就去那間誠品書局") == []
    assert tr.mic_is_echo(10.3, 13.2, "後來我們就去那間誠品書局")
    assert not tr.mic_is_echo(10.3, 13.2, "好那我們下週再追蹤")
    assert not tr.mic_is_echo(30.0, 32.0, "後來我們就去那間誠品書局")  # 超過 ±2 秒


def test_tracker_system_after_mic_retracts():
    tr = EchoTracker()
    tr.add_mic("m-0001", 10.2, 13.1, "後來我們就去那間誠品書局")
    tr.add_mic("m-0002", 14.0, 15.0, "我覺得可以")
    assert tr.add_system(10.0, 13.0, "後來我們就去那間誠品書局稍微逛了一下") == ["m-0001"]
    assert tr.add_system(13.5, 15.5, "完全不同的內容") == []


class SeqEngine:
    name = "fake"

    def __init__(self, texts):
        self.texts = list(texts)

    def load(self):
        pass

    def unload(self):
        pass

    def transcribe(self, audio, *, prompt, word_timestamps=False, beam_size=5, vad_filter=False, progress=None):
        return [Segment(0, 1, self.texts.pop(0))]


def job(ch, seg, t0, t1):
    return Job(ch, "final", seg, t0, t1, np.zeros(1600, np.float32))


def run_worker(jobs, texts):
    bus = EventBus()
    events, retracted = [], []
    bus.subscribe(events.append)
    w = ASRWorker(SeqEngine(texts), bus, blacklist=[], prompt_fn=lambda: None, now=lambda: 100.0,
                  on_retract=retracted.append)
    w.start()
    for j in jobs:
        w.submit(j)
    w.stop()
    return events, retracted


def test_worker_hides_mic_echo_when_system_first():
    events, retracted = run_worker([job("system", 1, 10, 13), job("mic", 1, 10.2, 13.1)],
                                   ["後來我們就去那間誠品書局", "後來我們就去那間誠品書局"])
    finals = [e for e in events if e["type"] == "final"]
    assert [f["channel"] for f in finals] == ["system"]
    assert any(e["type"] == "final_drop" and e.get("echo") for e in events)
    assert retracted == []


def test_worker_retracts_mic_echo_when_mic_first():
    events, retracted = run_worker([job("mic", 1, 10.2, 13.1), job("system", 1, 10, 13)],
                                   ["後來我們就去那間誠品書局", "後來我們就去那間誠品書局"])
    assert retracted == ["m-0001"]
    assert {"type": "retract", "id": "m-0001", "channel": "mic"} in events


def test_read_live_applies_retract(tmp_path):
    import json

    from meeting_scribe.post.recovery import read_live
    from meeting_scribe.session import Session

    s = Session.create(tmp_path, "x")
    rows = [
        {"type": "final", "id": "m-0001", "channel": "mic", "t0": 1, "t1": 2, "text": "回音"},
        {"type": "final", "id": "s-0001", "channel": "system", "t0": 1, "t1": 2, "text": "回音"},
        {"type": "retract", "id": "m-0001"},
    ]
    s.live_transcript.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    finals, _ = read_live(s)
    assert [f["id"] for f in finals] == ["s-0001"]
