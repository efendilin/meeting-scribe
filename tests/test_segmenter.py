"""切段狀態機：用合成音訊 + 以振幅判斷的假 VAD。"""
import numpy as np
import pytest

from meeting_scribe.asr.segmenter import FRAME, Segmenter

SR = 16000


def fake_vad(frame):
    return 1.0 if np.abs(frame).mean() > 0.05 else 0.0


def tone(sec):
    t = np.arange(int(sec * SR)) / SR
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(sec):
    return np.zeros(int(sec * SR), np.float32)


def run(chunks, chunk=1600, **kw):
    jobs = []
    seg = Segmenter("system", fake_vad, jobs.append, **kw)
    audio = np.concatenate(chunks)
    for i in range(0, len(audio), chunk):
        seg.feed(i / SR, audio[i:i + chunk])
    seg.flush()
    return jobs


def finals(jobs):
    return [j for j in jobs if j.kind == "final"]


def test_single_utterance_final_after_silence():
    jobs = run([silence(1), tone(2), silence(1)])
    f = finals(jobs)
    assert len(f) == 1
    assert f[0].t0 == pytest.approx(1 - 0.3, abs=0.05)  # 含 pre-roll
    # 尾端保留約 200ms 靜音
    assert f[0].t1 == pytest.approx(3.2, abs=0.08)


def test_partials_every_1_5s_of_speech():
    jobs = run([silence(0.5), tone(5), silence(1)])
    partials = [j for j in jobs if j.kind == "partial"]
    assert len(partials) == 3  # 1.5, 3.0, 4.5 秒
    assert all(p.seg == 1 for p in partials)
    assert len(finals(jobs)) == 1


def test_short_blip_discarded():
    jobs = run([silence(1), tone(0.2), silence(1)])
    assert finals(jobs) == []


def test_short_pause_does_not_split():
    jobs = run([tone(1), silence(0.4), tone(1), silence(1)])
    assert len(finals(jobs)) == 1


def test_long_pause_splits():
    jobs = run([tone(1), silence(0.8), tone(1), silence(1)])
    f = finals(jobs)
    assert len(f) == 2 and f[0].seg == 1 and f[1].seg == 2
    assert f[1].t0 > f[0].t1


def test_max_segment_forces_cut_and_continues():
    jobs = run([tone(32), silence(1)])
    f = finals(jobs)
    assert len(f) == 3
    assert all(len(j.audio) <= 15 * SR + FRAME for j in f)
    # 時間連續
    assert f[1].t0 == pytest.approx(f[0].t1, abs=0.01)


def test_flush_on_stop():
    jobs = run([silence(0.5), tone(2)])
    assert len(finals(jobs)) == 1


def test_silence_only_no_jobs():
    assert run([silence(60)]) == []


def test_odd_chunk_sizes_keep_time():
    jobs = run([silence(2), tone(1), silence(1)], chunk=777)
    assert finals(jobs)[0].t0 == pytest.approx(1.7, abs=0.05)
