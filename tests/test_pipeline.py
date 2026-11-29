import json
from datetime import datetime

import numpy as np
import soundfile as sf

from meeting_scribe.asr.base import Segment, Word
from meeting_scribe.config import Settings
from meeting_scribe.events import EventBus
from meeting_scribe.post.diarize import DiarizationUnavailable, Turn
from meeting_scribe.post.pipeline import STEPS, PostProcessor
from meeting_scribe.session import Session


class FakeEngine:
    name = "fake"

    def __init__(self, texts):
        self.texts = texts
        self.loaded = False

    def load(self):
        self.loaded = True

    def unload(self):
        self.loaded = False

    def transcribe(self, audio, *, prompt, word_timestamps=False, beam_size=5, vad_filter=False, progress=None):
        segs = []
        for start, words in self.texts.pop(0):
            ws = [Word(start + i, start + i + 1, w) for i, w in enumerate(words)]
            segs.append(Segment(ws[0].start, ws[-1].end, "".join(words), -0.2, 0.01, 1.2, ws))
            if progress:
                progress(ws[-1].end)
        return segs


def make_session(tmp_path, mic=True):
    s = Session.create(tmp_path / "sessions", "週會", started=datetime(2026, 10, 24, 14, 0),
                       output_dir=str(tmp_path / "out"), glossary=["KPI"])
    sf.write(s.audio_system, np.zeros((16000 * 10, 2), np.float32), 16000)
    if mic:
        sf.write(s.audio_mic, np.zeros(16000 * 10, np.float32), 16000)
    s.update(duration=10.0, marks=[4.5])
    return s


def settings(tmp_path):
    st = Settings()
    st.diarization.hf_token = "x"
    st.output.dir = tmp_path / "out"
    return st


def run(tmp_path, diarize_fn, mic=True, from_step=1, session=None, texts=None):
    s = session or make_session(tmp_path, mic)
    bus = EventBus()
    events = []
    bus.subscribe(events.append)
    texts = texts or [[(0.0, ["大家", "好"]), (5.0, ["我", "反對"])], [(3.0, ["嗯"])]]
    pp = PostProcessor(settings(tmp_path), bus, s, engine_factory=lambda m: FakeEngine(texts), diarize_fn=diarize_fn)
    return pp.run(from_step), s, events


def two_speakers(audio, **kw):
    return [Turn(0, 3, "S0"), Turn(4, 8, "S1")]


def test_full_pipeline(tmp_path):
    ok, s, events = run(tmp_path, two_speakers)
    assert ok
    meta = Session.load(s.folder).meta
    assert meta["status"] == "done"
    assert all(meta["steps"][n]["status"] == "done" for n, _ in STEPS if n != "summarize")
    assert meta["steps"]["summarize"]["status"] == "skipped"  # 預設不產生摘要
    md = (tmp_path / "out" / "2026-10-24_1400_週會_逐字稿.md").read_text(encoding="utf-8")
    assert "**講者A** `00:00:00`  \n大家好" in md
    assert "**我** `00:00:03`  \n嗯" in md
    assert "**講者B** `00:00:05`  \n我反對" in md
    assert "⭐ `00:00:04` 重點標記" in md
    assert any(e["type"] == "post" and "fraction" in e for e in events)
    assert events[-1]["type"] == "post_done"


def test_no_mic_and_no_token_are_skips(tmp_path):
    def no_token(audio, **kw):
        raise DiarizationUnavailable("未設定 token")

    ok, s, _ = run(tmp_path, no_token, mic=False, texts=[[(0.0, ["大家", "好"])]])
    assert ok
    steps = Session.load(s.folder).meta["steps"]
    assert steps["asr_mic"]["status"] == "skipped" and steps["diarize"]["status"] == "skipped"
    md = next((tmp_path / "out").glob("*.md")).read_text(encoding="utf-8")
    assert "**對方** `00:00:00`" in md


def test_single_speaker_mode_skips_diarization(tmp_path):
    def must_not_run(audio, **kw):
        raise AssertionError("單一講者模式不應執行說話者分離")

    s = make_session(tmp_path)
    s.update(speaker_mode="single", speaker_name="王老師")
    (s.folder / "diarization.json").write_text("[]", encoding="utf-8")  # 先前多人模式留下的結果
    ok, s, _ = run(tmp_path, must_not_run, session=s)
    assert ok
    meta = Session.load(s.folder).meta
    assert meta["steps"]["diarize"]["status"] == "skipped" and "王老師" in meta["steps"]["diarize"]["message"]
    assert not (s.folder / "diarization.json").exists()
    md = (tmp_path / "out" / "2026-10-24_1400_週會_逐字稿.md").read_text(encoding="utf-8")
    assert "**王老師** `00:00:00`  \n大家好" in md and "**我** `00:00:03`" in md
    assert "speakers: [王老師, 我]" in md


class FakeChat:
    model = "fake-llm"

    def __init__(self, fail=False):
        self.fail = fail

    def chat(self, prompt, *, keep_alive="5m"):
        if self.fail:
            raise RuntimeError("Ollama 500")
        assert "大家好" in prompt and "⭐" in prompt
        return "## 會議主旨\n測試會議"


def run_with_chat(tmp_path, session, chat, from_step=1):
    pp = PostProcessor(settings(tmp_path), EventBus(), session, diarize_fn=two_speakers, chat_factory=lambda: chat,
                       engine_factory=lambda m: FakeEngine([[(0.0, ["大家", "好"])], [(3.0, ["嗯"])]]))
    return pp.run(from_step)


def test_summary_step_writes_summary_md(tmp_path):
    s = make_session(tmp_path)
    s.update(summarize=True)
    assert run_with_chat(tmp_path, s, FakeChat())
    meta = Session.load(s.folder).meta
    outs = [p for p in meta["outputs"]]
    assert outs[0].endswith("_逐字稿.md") and outs[-1].endswith("_摘要.md")
    summary = (tmp_path / "out" / "2026-10-24_1400_週會_摘要.md").read_text(encoding="utf-8")
    assert "summary_model: fake-llm" in summary and "## 會議主旨\n測試會議" in summary
    assert "[逐字稿](2026-10-24_1400_週會_逐字稿.md)" in summary


def test_summary_failure_keeps_transcript_and_retry_from_step_7(tmp_path):
    s = make_session(tmp_path)
    s.update(summarize=True)
    assert not run_with_chat(tmp_path, s, FakeChat(fail=True))
    meta = Session.load(s.folder).meta
    assert meta["failed_step"] == 7 and meta["outputs"][0].endswith("_逐字稿.md")
    assert run_with_chat(tmp_path, Session.load(s.folder), FakeChat(), from_step=7)
    meta = Session.load(s.folder).meta
    assert meta["outputs"][0].endswith("_逐字稿.md") and meta["outputs"][1].endswith("_摘要.md")
    assert len(list((tmp_path / "out").glob("*_逐字稿*.md"))) == 1  # 重試不會重複輸出逐字稿


def test_failure_then_retry_from_failed_step(tmp_path):
    def boom(audio, **kw):
        raise RuntimeError("CUDA OOM")

    ok, s, events = run(tmp_path, boom)
    assert not ok
    meta = Session.load(s.folder).meta
    assert meta["status"] == "post_failed" and meta["failed_step"] == 4
    assert meta["steps"]["asr_system"]["status"] == "done"
    assert events[-1]["type"] == "post_failed"
    assert not (tmp_path / "out").exists()
    # 從第 4 步重跑：不需要再辨識（texts 給空清單，若被呼叫會出錯）
    ok, s, _ = run(tmp_path, two_speakers, session=Session.load(s.folder), from_step=4, texts=[[]])
    assert ok
    assert json.loads((s.folder / "transcript.json").read_text(encoding="utf-8"))["diarized"]
