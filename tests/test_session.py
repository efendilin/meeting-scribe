from datetime import datetime

from meeting_scribe.session import Session, sanitize_filename, unique_path


def test_sanitize():
    assert sanitize_filename('a\\b/c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j"
    assert sanitize_filename("  會議.  ") == "會議"
    assert sanitize_filename("") == "untitled"


def test_unique_path(tmp_path):
    p = tmp_path / "x.md"
    assert unique_path(p) == p
    p.write_text("1")
    assert unique_path(p) == tmp_path / "x_2.md"
    (tmp_path / "x_2.md").write_text("2")
    assert unique_path(p) == tmp_path / "x_3.md"


def test_discard_audio_keeps_transcript(tmp_path):
    s = Session.create(tmp_path, "x")
    s.audio_system.write_bytes(b"RIFF")
    s.audio_mic.write_bytes(b"RIFF")
    s.live_transcript.write_text("{}\n", encoding="utf-8")
    assert sorted(s.discard_audio()) == ["audio_mic.wav", "audio_system.wav"]
    assert not s.audio_system.exists() and not s.audio_mic.exists()
    assert s.live_transcript.exists()
    assert Session.load(s.folder).meta["audio_discarded"] is True


def test_session_create_and_load(tmp_path):
    s = Session.create(tmp_path, "腫瘤聯合討論會: 10/24", started=datetime(2026, 10, 24, 14, 0))
    assert s.id == "2026-10-24_1400_腫瘤聯合討論會_ 10_24"
    s.update(status="done")
    assert Session.load(s.folder).meta["status"] == "done"
    s2 = Session.create(tmp_path, "腫瘤聯合討論會: 10/24", started=datetime(2026, 10, 24, 14, 0))
    assert s2.id.endswith("_2")
