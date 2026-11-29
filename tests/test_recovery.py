import json
import struct
from datetime import datetime

import numpy as np
import soundfile as sf

from meeting_scribe.post.recovery import export_live, find_incomplete, prepare_recovery, read_live, repair_wav
from meeting_scribe.session import Session


def crashed_wav(path, seconds=2.0, sr=16000):
    """模擬當機：寫完資料但標頭長度仍是 0。"""
    sf.write(path, np.full(int(seconds * sr), 0.1, np.float32), sr, subtype="PCM_16")
    data = bytearray(path.read_bytes())
    data[4:8] = struct.pack("<I", 0)
    i = data.index(b"data")
    data[i + 4:i + 8] = struct.pack("<I", 0)
    path.write_bytes(bytes(data))


def test_repair_wav(tmp_path):
    p = tmp_path / "a.wav"
    crashed_wav(p)
    assert repair_wav(p)
    assert abs(sf.info(str(p)).duration - 2.0) < 0.01
    assert not repair_wav(p)


def make_crashed_session(tmp_path):
    s = Session.create(tmp_path / "sessions", "週會", started=datetime(2026, 10, 24, 14, 0),
                       output_dir=str(tmp_path / "out"))
    lines = [
        {"type": "final", "id": "s-0001", "channel": "system", "t0": 1.0, "t1": 2.0, "text": "大家好"},
        {"type": "mark", "t": 2.5},
        {"type": "final", "id": "m-0001", "channel": "mic", "t0": 3.0, "t1": 4.0, "text": "你好"},
    ]
    s.live_transcript.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + '\n{"type": "fin',
                                 encoding="utf-8")
    return s


def test_find_and_prepare_crashed_session(tmp_path):
    s = make_crashed_session(tmp_path)
    crashed_wav(s.audio_system, 5.0)
    done = Session.create(tmp_path / "sessions", "ok")
    done.update(status="done")
    found = find_incomplete(tmp_path / "sessions")
    assert [x.id for x in found] == [s.id]
    prepare_recovery(found[0])
    meta = Session.load(s.folder).meta
    assert meta["status"] == "recorded" and meta["interrupted"] and abs(meta["duration"] - 5.0) < 0.01


def test_export_live_single_speaker_name(tmp_path):
    s = make_crashed_session(tmp_path)
    s.update(speaker_mode="single", speaker_name="")  # 未填名稱 → 「講者」
    md = export_live(s)[0].read_text(encoding="utf-8")
    assert "**講者** `00:00:01`" in md and "**對方**" not in md


def test_export_live_ignores_partial_last_line(tmp_path):
    s = make_crashed_session(tmp_path)
    finals, marks = read_live(s)
    assert len(finals) == 2 and marks == [2.5]
    out = export_live(s)
    md = out[0].read_text(encoding="utf-8")
    assert out[0].name == "2026-10-24_1400_週會_逐字稿(即時版).md"
    assert "**對方** `00:00:01`  \n大家好" in md and "**我** `00:00:03`  \n你好" in md and "⭐ `00:00:02`" in md
