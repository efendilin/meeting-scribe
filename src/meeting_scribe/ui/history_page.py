"""歷史紀錄頁：列出場次、開啟輸出、重跑精修／摘要、AI 存取授權、標籤、歸檔。"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..archive import (
    BUSY, archive_meeting, delete_session, deletable_outputs, list_sessions, set_hidden, set_tags,
)
from ..config import Settings
from ..post.recovery import export_live
from ..session import Session
from .consent import confirm_and_set

log = logging.getLogger(__name__)

STATUS = {"done": "完成", "done_live": "即時版", "post_failed": "精修失敗", "recorded": "待精修",
          "postprocessing": "處理中", "recording": "錄音中／中斷", "interrupted": "已中斷", "failed": "失敗"}
COLS = ["日期", "標題", "長度", "狀態", "標籤", "AI 存取"]
AI_COL = 5


class HistoryPage(QWidget):
    home_requested = Signal()
    rerun_requested = Signal(object, int)  # (Session, from_step)

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.sessions: list[Session] = []
        self._loading = False

        title = QLabel("歷史紀錄")
        title.setObjectName("header")
        self.search = QLineEdit(placeholderText="🔍 搜尋標題或標籤")
        self.search.textChanged.connect(self._filter)
        refresh = QPushButton("重新整理")
        refresh.clicked.connect(self.reload)
        home = QPushButton("回到首頁")
        home.clicked.connect(self.home_requested)
        self.show_hidden = QCheckBox("顯示已隱藏")
        self.show_hidden.toggled.connect(lambda _: self.reload())
        top = QHBoxLayout()
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(self.search, 2)
        top.addWidget(self.show_hidden)
        top.addWidget(refresh)
        top.addWidget(home)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        for c in (0, 2, 3, 4, AI_COL):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.itemDoubleClicked.connect(lambda _: self._open("transcript"))

        self.btn = {}
        row = QHBoxLayout()
        for key, label in [("transcript", "開啟逐字稿"), ("summary", "開啟摘要"), ("folder", "開啟資料夾"),
                           ("rerun", "重跑精修"), ("summarize", "產生摘要"), ("live", "輸出即時版"),
                           ("tags", "編輯標籤"), ("archive", "歸檔")]:
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=key: self._action(k))
            self.btn[key] = b
            row.addWidget(b)
        row.addStretch(1)
        for key, label in [("hide", "隱藏"), ("delete", "刪除…")]:
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, k=key: self._action(k))
            self.btn[key] = b
            row.addWidget(b)
        self.btn["delete"].setObjectName("danger")
        self.btn["delete"].setToolTip("移到資源回收筒（可還原）")
        self.hint = QLabel("「AI 存取」打勾的場次，才能被透過 MCP 連接的 AI 助理讀取或整理。")
        self.hint.setObjectName("muted")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.addLayout(top)
        lay.addWidget(self.table, 1)
        lay.addLayout(row)
        lay.addWidget(self.hint)
        self._update_buttons()

    # ---- 資料 ----
    def reload(self) -> None:
        self._loading = True
        show_hidden = self.show_hidden.isChecked()
        self.sessions = [s for s in list_sessions(self.settings.storage.sessions_dir)
                         if s.meta.get("source") != "cli" and (show_hidden or not s.meta.get("hidden"))]
        self.table.setRowCount(len(self.sessions))
        for r, s in enumerate(self.sessions):
            m = s.meta
            d = int(m.get("duration") or 0)
            title = (m.get("title") or "") + ("（已隱藏）" if m.get("hidden") else "")
            cells = [m.get("started_at", "")[:16].replace("T", " "), title,
                     f"{d // 3600:02d}:{d % 3600 // 60:02d}:{d % 60:02d}", STATUS.get(m.get("status"), m.get("status")),
                     "、".join(m.get("tags") or [])]
            for c, text in enumerate(cells):
                self.table.setItem(r, c, QTableWidgetItem(text))
            ai = QTableWidgetItem("允許" if m.get("agent_access") else "")
            ai.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            ai.setCheckState(Qt.Checked if m.get("agent_access") else Qt.Unchecked)
            self.table.setItem(r, AI_COL, ai)
        self._loading = False
        self._filter(self.search.text())
        self._update_buttons()

    def _filter(self, q: str) -> None:
        q = q.strip().lower()
        for r, s in enumerate(self.sessions):
            text = ((s.meta.get("title") or "") + " " + " ".join(s.meta.get("tags") or [])).lower()
            self.table.setRowHidden(r, bool(q) and q not in text)

    def _current(self) -> Session | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        return Session.load(self.sessions[rows[0].row()].folder)

    @staticmethod
    def _outputs(s: Session) -> list[Path]:
        return [Path(p) for p in (s.meta.get("outputs") or []) + (s.meta.get("live_outputs") or []) if Path(p).exists()]

    def _update_buttons(self) -> None:
        s = self._current()
        outs = self._outputs(s) if s else []
        has_audio = bool(s) and s.audio_system.exists()
        enable = {
            "transcript": any(p.suffix == ".md" and "_摘要" not in p.name for p in outs),
            "summary": any("_摘要" in p.name for p in outs),
            "folder": bool(outs) or bool(s),
            "rerun": has_audio,
            "summarize": bool(s) and (s.folder / "transcript.json").exists(),
            "live": bool(s) and s.live_transcript.exists(),
            "tags": bool(s),
            "archive": bool(outs),
            "hide": bool(s),
            "delete": bool(s) and s.meta.get("status") not in BUSY,
        }
        for k, b in self.btn.items():
            b.setEnabled(enable[k])
        self.btn["hide"].setText("取消隱藏" if s and s.meta.get("hidden") else "隱藏")
        self.btn["rerun"].setToolTip("" if has_audio else "這場沒有保留錄音檔，無法重跑精修")

    # ---- 動作 ----
    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != AI_COL:
            return
        s = Session.load(self.sessions[item.row()].folder)
        want = item.checkState() == Qt.Checked
        got = confirm_and_set(self, s, want)
        self._loading = True
        item.setCheckState(Qt.Checked if got else Qt.Unchecked)
        item.setText("允許" if got else "")
        self._loading = False

    def _open(self, kind: str) -> None:
        s = self._current()
        if not s:
            return
        outs = self._outputs(s)
        if kind == "transcript":
            target = next((p for p in outs if p.suffix == ".md" and "_摘要" not in p.name), None)
        elif kind == "summary":
            target = next((p for p in outs if "_摘要" in p.name), None)
        else:
            target = outs[0].parent if outs else s.folder
        if target:
            os.startfile(target)

    def _delete(self, s: Session) -> None:
        outs = deletable_outputs(s, Path(self.settings.output.archive_dir))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("刪除會議")
        box.setText(f"把「{s.meta.get('title')}」（{s.meta.get('started_at', '')[:16].replace('T', ' ')}）移到資源回收筒？")
        detail = [f"工作資料夾（錄音、即時字幕紀錄、中間檔）：\n  {s.folder}"]
        if outs:
            detail.append("輸出檔（勾選下方選項才會一起刪除）：\n" + "\n".join(f"  {p}" for p in outs))
        box.setInformativeText("可以從 Windows 資源回收筒還原。")
        box.setDetailedText("\n\n".join(detail))
        include = QCheckBox("同時刪除輸出的逐字稿、摘要、投影片")
        if outs:
            box.setCheckBox(include)
        delete_btn = box.addButton("移到資源回收筒", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not delete_btn:
            return
        delete_session(s, include_outputs=bool(outs) and include.isChecked(),
                       archive_dir=Path(self.settings.output.archive_dir),
                       sessions_dir=Path(self.settings.storage.sessions_dir))

    def _action(self, key: str) -> None:
        s = self._current()
        if not s:
            return
        try:
            if key in ("transcript", "summary", "folder"):
                self._open(key)
            elif key == "rerun":
                self.rerun_requested.emit(s, 1)
            elif key == "summarize":
                s.update(summarize=True)
                self.rerun_requested.emit(s, 7)
            elif key == "live":
                out = export_live(s)
                QMessageBox.information(self, "已輸出", f"即時版逐字稿：\n{out[0]}")
            elif key == "tags":
                text, ok = QInputDialog.getText(self, "編輯標籤", "以逗號分隔：", text="、".join(s.meta.get("tags") or []))
                if ok:
                    set_tags(s, [t for t in text.replace("，", ",").replace("、", ",").split(",")])
            elif key == "hide":
                set_hidden(s, not s.meta.get("hidden"))
            elif key == "delete":
                self._delete(s)
            elif key == "archive":
                dest = Path(self.settings.output.archive_dir)
                if QMessageBox.question(self, "歸檔", f"把這場的逐字稿、摘要、投影片移到：\n{dest}\\年\\月\\\n"
                                        "並更新「會議索引.md」？") == QMessageBox.Yes:
                    moved = archive_meeting(s, dest, self.settings.storage.sessions_dir)
                    QMessageBox.information(self, "已歸檔", "\n".join(str(p) for p in moved))
        except Exception as e:  # noqa: BLE001
            log.exception("歷史紀錄動作失敗：%s", key)
            QMessageBox.critical(self, "失敗", str(e))
        self.reload()
