from datetime import datetime
from pathlib import Path

import pytest

from meeting_scribe.archive import (
    INDEX_NAME, agent_allowed, archive_meeting, find_session, set_agent_access, set_tags,
)
from meeting_scribe.session import Session


def done_session(tmp_path, title="週會", with_slides=True):
    sessions = tmp_path / "sessions"
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    s = Session.create(sessions, title, started=datetime(2026, 10, 24, 14, 0), output_dir=str(out))
    md = out / f"2026-10-24_1400_{title}_逐字稿.md"
    outputs = [md]
    body = "# x\n"
    if with_slides:
        sd = out / f"2026-10-24_1400_{title}_slides"
        sd.mkdir()
        (sd / "slide_001.png").write_bytes(b"png")
        body += f"![投影片 1]({sd.name}/slide_001.png)\n"
        outputs.append(sd)
    md.write_text(body, encoding="utf-8")
    summary = out / f"2026-10-24_1400_{title}_摘要.md"
    summary.write_text("## 會議主旨\n", encoding="utf-8")
    outputs.append(summary)
    s.update(status="done", duration=3725, outputs=[str(p) for p in outputs])
    return s, sessions


def test_agent_access_default_off_and_toggle(tmp_path):
    s, sessions = done_session(tmp_path)
    assert not agent_allowed(s)
    set_agent_access(s, True)
    assert agent_allowed(find_session(sessions, s.id))


def test_find_session_rejects_path_tricks(tmp_path):
    s, sessions = done_session(tmp_path)
    for bad in ("..", "../x", "a/b", s.id + "/..", ""):
        with pytest.raises(KeyError):
            find_session(sessions, bad)


def test_set_tags_dedup(tmp_path):
    s, _ = done_session(tmp_path)
    assert set_tags(s, ["專案A", " 專案A ", "", "週會"]) == ["專案A", "週會"]


def test_archive_moves_outputs_and_builds_index(tmp_path):
    s, sessions = done_session(tmp_path)
    set_tags(s, ["專案A"])
    archive = tmp_path / "歸檔"
    moved = archive_meeting(s, archive, sessions)
    dest = archive / "2026" / "10"
    assert {p.name for p in dest.iterdir()} == {"2026-10-24_1400_週會_逐字稿.md", "2026-10-24_1400_週會_摘要.md",
                                               "2026-10-24_1400_週會_slides"}
    assert not list((tmp_path / "out").iterdir())  # 原位置已移走
    assert (dest / "2026-10-24_1400_週會_slides" / "slide_001.png").exists()
    assert Session.load(s.folder).meta["outputs"] == [str(p) for p in moved]
    index = (archive / INDEX_NAME).read_text(encoding="utf-8")
    assert "| 2026-10-24 14:00 | 週會 | 01:02:05 | 專案A | [逐字稿](2026/10/2026-10-24_1400_週會_逐字稿.md)" in index
    assert "[摘要](2026/10/2026-10-24_1400_週會_摘要.md)" in index
    # 再歸檔一次不會重複移動
    assert archive_meeting(Session.load(s.folder), archive, sessions) == moved


def test_archive_never_overwrites_and_fixes_slide_links(tmp_path):
    archive = tmp_path / "歸檔"
    dest = archive / "2026" / "10"
    dest.mkdir(parents=True)
    (dest / "2026-10-24_1400_週會_逐字稿.md").write_text("舊的", encoding="utf-8")
    (dest / "2026-10-24_1400_週會_slides").mkdir()
    s, sessions = done_session(tmp_path)
    moved = archive_meeting(s, archive, sessions)
    assert (dest / "2026-10-24_1400_週會_逐字稿.md").read_text(encoding="utf-8") == "舊的"
    md = next(p for p in moved if p.name.endswith("_逐字稿_2.md"))
    assert "](2026-10-24_1400_週會_slides_2/slide_001.png)" in md.read_text(encoding="utf-8")


def test_archive_ignores_files_outside_output_dir(tmp_path):
    s, sessions = done_session(tmp_path, with_slides=False)
    outside = tmp_path / "其他資料" / "重要.docx"
    outside.parent.mkdir()
    outside.write_bytes(b"x")
    s.update(outputs=s.meta["outputs"] + [str(outside)])
    archive_meeting(s, tmp_path / "歸檔", sessions)
    assert outside.exists()


def fake_trash(bin_dir):
    import shutil

    bin_dir.mkdir(exist_ok=True)

    def trash(path):
        shutil.move(path, bin_dir / f"{len(list(bin_dir.iterdir()))}_{Path(path).name}")
    return trash


def test_hide_does_not_touch_files(tmp_path):
    from meeting_scribe.archive import set_hidden

    s, _ = done_session(tmp_path)
    set_hidden(s, True)
    assert Session.load(s.folder).meta["hidden"] is True
    assert all(Path(p).exists() for p in s.meta["outputs"])


def test_delete_keeps_outputs_by_default(tmp_path):
    from meeting_scribe.archive import delete_session

    s, sessions = done_session(tmp_path)
    removed = delete_session(s, include_outputs=False, trash=fake_trash(tmp_path / "bin"))
    assert removed == [s.folder] and not s.folder.exists()
    assert all(Path(p).exists() for p in s.meta["outputs"])
    assert len(list((tmp_path / "bin").iterdir())) == 1


def test_delete_with_outputs_and_index_updated(tmp_path):
    from meeting_scribe.archive import delete_session

    s, sessions = done_session(tmp_path)
    archive = tmp_path / "歸檔"
    archive_meeting(s, archive, sessions)
    s = Session.load(s.folder)
    outside = tmp_path / "其他" / "a.md"
    outside.parent.mkdir()
    outside.write_text("x", encoding="utf-8")
    s.update(outputs=s.meta["outputs"] + [str(outside)])
    delete_session(s, include_outputs=True, archive_dir=archive, sessions_dir=sessions,
                   trash=fake_trash(tmp_path / "bin"))
    assert not list((archive / "2026" / "10").iterdir())
    assert outside.exists()  # 不在輸出／歸檔目錄內的檔案不動
    assert "週會" not in (archive / INDEX_NAME).read_text(encoding="utf-8")


def test_delete_refuses_busy_session(tmp_path):
    from meeting_scribe.archive import delete_session

    s, _ = done_session(tmp_path)
    s.update(status="postprocessing")
    with pytest.raises(RuntimeError, match="不能刪除"):
        delete_session(s, include_outputs=False, trash=fake_trash(tmp_path / "bin"))
    assert s.folder.exists()


def test_archive_requires_outputs(tmp_path):
    s = Session.create(tmp_path / "sessions", "空的")
    with pytest.raises(FileNotFoundError):
        archive_meeting(s, tmp_path / "歸檔", tmp_path / "sessions")
