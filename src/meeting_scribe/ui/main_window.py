"""主視窗：設定頁 → 錄製中 → 會後處理。啟動時檢查異常中斷的 session。"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtWidgets import QMainWindow, QMessageBox, QStackedWidget

from ..capture.base import AudioCaptureError
from ..config import Settings
from ..events import EventBus
from ..post.merge import system_label
from ..post.pipeline import STEPS, PostProcessor
from ..post.recovery import export_live, find_incomplete, has_audio, prepare_recovery
from ..recorder import Recorder, RecordOptions
from ..session import Session
from .bridge import EventBridge
from .history_page import HistoryPage
from .live_page import LivePage
from .post_page import PostPage
from .setup_page import SetupPage

log = logging.getLogger(__name__)


def fmt_dur(d: float) -> str:
    d = int(d)
    return f"{d // 3600:02d}:{d % 3600 // 60:02d}:{d % 60:02d}"


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.setWindowTitle("Meeting Scribe")
        self.resize(1200, 760)
        self.settings = settings
        self.qs = QSettings("MeetingScribe", "MeetingScribe")
        self.bus = EventBus()
        self.bridge = EventBridge(self.bus)
        self.recorder = Recorder(settings, self.bus)
        self._stopping = False
        self._closing = False
        self._post_thread: threading.Thread | None = None
        self._post_session: Session | None = None

        self.setup = SetupPage(settings, self.qs)
        self.live = LivePage()
        self.post = PostPage()
        self.history = HistoryPage(settings)
        self.stack = QStackedWidget()
        for w in (self.setup, self.live, self.post, self.history):
            self.stack.addWidget(w)
        self.setCentralWidget(self.stack)

        self.setup.start_requested.connect(self.start_recording)
        self.live.stop_requested.connect(self.stop_recording)
        self.live.mark_requested.connect(self.recorder.add_mark)
        self.post.retry_requested.connect(self.run_post)
        self.post.live_export_requested.connect(self.export_live_version)
        self.post.home_requested.connect(lambda: self.stack.setCurrentWidget(self.setup))
        self.setup.history_requested.connect(self.show_history)
        self.setup.remote_toggled.connect(self.set_remote)
        self.setup.remote_dialog_requested.connect(self.show_remote_dialog)
        self.live.remote_requested.connect(self.show_remote_dialog)
        self.live.snapshot_requested.connect(self.take_snapshot)
        self.remote = None  # RemoteServer（允許手機連線時）
        if self.setup.remote.isChecked():
            QTimer.singleShot(0, lambda: self.set_remote(True))
        self.history.home_requested.connect(lambda: self.stack.setCurrentWidget(self.setup))
        self.history.rerun_requested.connect(lambda s, step: self.run_post(step, s))
        self.bridge.event.connect(self.on_event)
        QTimer.singleShot(300, self.check_recovery)

    @property
    def post_running(self) -> bool:
        return self._post_thread is not None and self._post_thread.is_alive()

    # ---- 錄製 ----
    def start_recording(self, opts: RecordOptions) -> None:
        if self.post_running:
            QMessageBox.information(self, "會後處理中", "上一場的會後處理還在進行，請等它完成後再開始錄製。")
            return
        if self.recorder.memory_audio and self._post_session is not None \
                and self._post_session.meta.get("status") == "post_failed":
            r = QMessageBox.question(self, "上一場尚未完成", "上一場的會後處理失敗，記憶體中的錄音開始新錄製後會清除，"
                                     "之後只能輸出即時版逐字稿。要繼續嗎？")
            if r != QMessageBox.Yes:
                return
        try:
            self.recorder.start(opts)
        except AudioCaptureError as e:
            QMessageBox.critical(self, "無法開始錄製", str(e))
            return
        except Exception as e:  # noqa: BLE001
            log.exception("開始錄製失敗")
            QMessageBox.critical(self, "無法開始錄製", f"{type(e).__name__}: {e}")
            return
        self.live.begin(opts.title, opts.use_mic and len(self.recorder.captures) > 1,
                        system_label(self.recorder.session.meta))
        self.stack.setCurrentWidget(self.live)

    def stop_recording(self) -> None:
        if self._stopping or not self.recorder.recording:
            return
        self._stopping = True
        self.live.stopping()
        # 等待剩餘 final 辨識可能要數秒，放背景避免凍結 UI；完成後送出 stopped 事件
        self._stop_thread = threading.Thread(target=self.recorder.stop, name="stop", daemon=True)
        self._stop_thread.start()

    # ---- 手機連線（Phase 6） ----
    def set_remote(self, on: bool) -> None:
        if on and self.remote is None:
            from ..server.remote import RemoteServer  # lazy：沒開手機連線時不載入伺服器

            server = RemoteServer(self.bus, self.recorder, port=self.settings.server.port)
            if server.start():
                self.remote = server
            else:
                QMessageBox.warning(self, "無法開啟手機連線", server.error or "伺服器啟動失敗")
        elif not on and self.remote is not None:
            self.remote.stop()
            self.remote = None
        running = self.remote is not None
        self.setup.set_remote_running(running)
        self.live.remote_btn.setVisible(running)

    def show_remote_dialog(self) -> None:
        if self.remote is None:
            return
        from .remote_dialog import RemoteDialog

        RemoteDialog(self.remote.urls(), self).exec()

    def take_snapshot(self) -> None:
        if not self.recorder.recording:
            return

        def run():
            try:
                info = self.recorder.snapshot()
                log.info("桌面手動擷取：%s", info)
            except Exception as e:  # noqa: BLE001
                log.exception("擷取畫面失敗")
                self.bus.publish({"type": "error", "message": f"擷取畫面失敗：{e}"})

        threading.Thread(target=run, name="snapshot", daemon=True).start()

    def show_history(self) -> None:
        self.history.reload()
        self.stack.setCurrentWidget(self.history)

    # ---- 會後處理 ----
    def run_post(self, from_step: int = 1, session: Session | None = None) -> None:
        if self.post_running:
            QMessageBox.information(self, "會後處理中", "另一場的會後處理還在進行，請稍候。")
            return
        if self.recorder.recording:
            QMessageBox.information(self, "錄製中", "錄製中不能執行會後處理，請先停止錄製。")
            return
        session = session or self._post_session
        if session is None:
            return
        self._post_session = session = Session.load(session.folder)  # 讀最新 meta
        meta = session.meta
        where = (f"錄音暫存於記憶體（{sum(b.nbytes for b in self.recorder.memory_audio.values()) / 2**20:.0f} MB），"
                 "未寫入硬碟" if meta.get("audio_in_memory") else f"工作資料夾：{session.folder}")
        info = f"長度 {fmt_dur(meta.get('duration') or 0)}　·　{where}　·　輸出到：{meta.get('output_dir')}"
        self.post.begin(meta.get("title") or "會議", info, meta.get("output_dir") or "", from_step, session)
        self.stack.setCurrentWidget(self.post)
        memory = self.recorder.memory_audio if meta.get("audio_in_memory") else None
        pp = PostProcessor(self.settings, self.bus, session, memory_audio=memory)
        self._post_thread = threading.Thread(target=pp.run, args=(from_step,), name="postprocess", daemon=True)
        self._post_thread.start()

    def export_live_version(self) -> None:
        if self._post_session is None:
            return
        try:
            outputs = export_live(Session.load(self._post_session.folder))
        except Exception as e:  # noqa: BLE001
            log.exception("即時版輸出失敗")
            QMessageBox.critical(self, "輸出失敗", str(e))
            return
        self.post.show_outputs([str(p) for p in outputs], "已輸出即時版")

    # ---- 事件 ----
    def on_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "error":
            self.statusBar().showMessage(ev["message"], 15000)
            log.warning("UI 收到錯誤：%s", ev["message"])
        if t == "stopped":
            self._stopping = False
            if not self._closing:
                try:
                    self.run_post(1, Session.load(ev["folder"]))
                except Exception as e:  # noqa: BLE001
                    # 不可無聲失敗：記憶體錄音還在，切到會後頁讓使用者可重試或輸出即時版
                    log.exception("無法開始會後處理")
                    self._post_session = Session.load(ev["folder"])
                    self.stack.setCurrentWidget(self.post)
                    self.post.on_event({"type": "post_failed", "step": 1, "total": len(STEPS),
                                        "message": f"無法開始會後處理：{e}"})
            return
        if t in ("post", "post_done", "post_failed"):
            self.post.on_event(ev)
            if t == "post_done" and self.recorder.memory_audio:
                self.recorder.release_memory_audio()
            if t == "post_failed" and self.recorder.memory_audio:
                self.statusBar().showMessage("錄音仍在記憶體中，可重試；關閉程式後只能輸出即時版。", 30000)
            return
        if self.stack.currentWidget() is self.live:
            self.live.on_event(ev)

    # ---- 異常中斷復原 ----
    def check_recovery(self) -> None:
        # 每次啟動只提示最近一場（資料夾名稱以日期開頭）；CLI 錄的不提示
        pending = [s for s in find_incomplete(self.settings.storage.sessions_dir) if s.meta.get("source") != "cli"]
        for s in pending[-1:]:
            crashed = s.meta.get("status") == "recording"
            prepare_recovery(s)
            s = Session.load(s.folder)
            can_refine = has_audio(s)
            what = "錄製中程式異常結束" if crashed else "會後處理沒有完成"
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle("發現未完成的會議")
            box.setText(f"「{s.meta.get('title')}」（{s.meta.get('started_at', '')[:16].replace('T', ' ')}）{what}。")
            box.setInformativeText("要重跑會後精修，還是用即時字幕產出「即時版」逐字稿？" if can_refine
                                   else "錄音不在硬碟上（記憶體錄音或檔案遺失），只能用即時字幕產出「即時版」逐字稿。")
            refine = box.addButton("重跑精修", QMessageBox.AcceptRole) if can_refine else None
            live = box.addButton("產出即時版", QMessageBox.ActionRole)
            box.addButton("稍後", QMessageBox.RejectRole)
            dismiss = box.addButton("不再提醒", QMessageBox.DestructiveRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is refine:
                step = s.meta.get("failed_step") or 1
                self.run_post(step if s.meta.get("status") == "post_failed" else 1, s)
            if clicked is live:
                try:
                    outputs = export_live(s)
                    s.update(status="done_live")
                    QMessageBox.information(self, "已輸出", f"即時版逐字稿：\n{outputs[0]}")
                except Exception as e:  # noqa: BLE001
                    log.exception("即時版輸出失敗")
                    QMessageBox.critical(self, "輸出失敗", str(e))
            elif clicked is dismiss:
                s.update(recovery_dismissed=True)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        on_live = self.stack.currentWidget() is self.live and e.modifiers() == Qt.ControlModifier
        if on_live and e.key() == Qt.Key_M:
            self.recorder.add_mark()
        elif on_live and e.key() == Qt.Key_P:  # Ctrl+P 擷取畫面
            self.take_snapshot()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e) -> None:  # noqa: N802
        if self.recorder.recording or self._stopping:
            r = QMessageBox.question(self, "錄製中", "正在錄製，要停止並關閉嗎？")
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self._closing = True  # 不自動開始會後處理；下次啟動時提示復原
            if self._stopping:
                self._stop_thread.join(timeout=70)
            else:
                self.recorder.stop()
        elif self.post_running:
            msg = "會後處理還在進行，現在關閉會中斷處理。"
            msg += "記憶體中的錄音會消失，下次只能輸出即時版。" if self.recorder.memory_audio \
                else "下次啟動時可以重跑。"
            if QMessageBox.question(self, "會後處理中", msg + "\n確定要關閉嗎？") != QMessageBox.Yes:
                e.ignore()
                return
        if self.remote is not None:
            self.remote.stop()
        self.bridge.close()
        super().closeEvent(e)
