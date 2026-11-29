"""GUI 流程：錄製停止（stopped 事件）→ 自動開始會後處理。用 offscreen Qt，不載入模型。"""
import os
import threading
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from meeting_scribe.config import Settings  # noqa: E402
from meeting_scribe.session import Session  # noqa: E402
from meeting_scribe.ui import main_window  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakePost:
    started = threading.Event()

    def __init__(self, settings, bus, session, memory_audio=None):
        self.session = session

    def run(self, from_step=1):
        FakePost.started.set()
        return True


def test_stopped_event_with_str_folder_starts_post(app, tmp_path, monkeypatch):
    monkeypatch.setattr(main_window, "PostProcessor", FakePost)
    monkeypatch.setattr(main_window.MainWindow, "check_recovery", lambda self: None)
    st = Settings()
    st.storage.sessions_dir = tmp_path / "sessions"
    s = Session.create(st.storage.sessions_dir, "週會", started=datetime(2026, 10, 25, 13, 11),
                       output_dir=str(tmp_path / "out"))
    s.update(status="recorded", duration=60.0, audio_in_memory=True)
    w = main_window.MainWindow(st)
    # 事件中的 folder 是字串（Recorder 發出的格式）
    w.on_event({"type": "stopped", "session": s.id, "folder": str(s.folder), "duration": 60.0,
                "audio_in_memory": True, "memory_mb": 1.8})
    assert w.stack.currentWidget() is w.post
    assert FakePost.started.wait(5)
    w.close()


def test_history_hide_and_show_hidden(app, tmp_path):
    from meeting_scribe.ui.history_page import HistoryPage

    st = Settings()
    st.storage.sessions_dir = tmp_path / "sessions"
    a = Session.create(st.storage.sessions_dir, "A", started=datetime(2026, 10, 25, 9, 0))
    b = Session.create(st.storage.sessions_dir, "B", started=datetime(2026, 10, 25, 10, 0))
    for s in (a, b):
        s.update(status="done", duration=60)
    page = HistoryPage(st)
    page.reload()
    assert page.table.rowCount() == 2
    page.table.selectRow([x.id for x in page.sessions].index(b.id))
    page._action("hide")
    assert page.table.rowCount() == 1 and Session.load(b.folder).meta["hidden"]
    page.show_hidden.setChecked(True)
    assert page.table.rowCount() == 2
    row = [x.id for x in page.sessions].index(b.id)
    assert page.table.item(row, 1).text() == "B（已隱藏）"
    assert b.folder.exists()


def test_post_start_failure_is_visible(app, tmp_path, monkeypatch):
    class Broken(FakePost):
        def __init__(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr(main_window, "PostProcessor", Broken)
    monkeypatch.setattr(main_window.MainWindow, "check_recovery", lambda self: None)
    st = Settings()
    st.storage.sessions_dir = tmp_path / "sessions"
    s = Session.create(st.storage.sessions_dir, "x", output_dir=str(tmp_path / "out"))
    s.update(status="recorded", duration=5.0)
    w = main_window.MainWindow(st)
    w.on_event({"type": "stopped", "session": s.id, "folder": str(s.folder), "duration": 5.0})
    assert w.stack.currentWidget() is w.post
    assert w.post.retry_btn.isVisibleTo(w.post) and "boom" in w.post.current.text()
    assert w.post.live_btn.isEnabled()
    w.close()
