"""錄製結束後：會後精修進度、失敗重試、逐字稿與摘要預覽、AI 存取授權。"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)

from ..post.pipeline import STEPS
from ..session import Session
from .consent import confirm_and_set

ICON = {"pending": "○", "running": "◐", "done": "✓", "skipped": "–", "failed": "✗"}


def _read_md(path: str) -> str:
    text = Path(path).read_text(encoding="utf-8")
    return text.split("---", 2)[-1] if text.startswith("---") else text  # 預覽時去掉 front matter


class PostPage(QWidget):
    retry_requested = Signal(int)  # from_step
    live_export_requested = Signal()
    home_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.title = QLabel("會後處理")
        self.title.setObjectName("header")
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setObjectName("muted")
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.progress = QProgressBar(maximum=1000, textVisible=False, fixedHeight=8)
        self.current = QLabel("")
        self.steps = QListWidget()
        self.steps.setFixedHeight(len(STEPS) * 26 + 6)
        self.steps.setFocusPolicy(Qt.NoFocus)
        self.tabs = QTabWidget()
        self.preview = QTextBrowser()
        self.summary_view = QTextBrowser()
        self.tabs.addTab(self.preview, "逐字稿")
        self.tabs.addTab(self.summary_view, "摘要")

        self.agent = QCheckBox("允許 AI 助理（MCP）存取這場會議")
        self.agent.setToolTip("允許後，透過 MCP 連接的 AI 助理可讀取逐字稿並協助摘要、整理、歸檔")
        self.agent.clicked.connect(self._toggle_agent)

        self.retry_btn = QPushButton("重試")
        self.retry_btn.setObjectName("primary")
        self.live_btn = QPushButton("只輸出即時版逐字稿")
        self.open_md_btn = QPushButton("開啟逐字稿")
        self.open_summary_btn = QPushButton("開啟摘要")
        self.open_dir_btn = QPushButton("開啟輸出資料夾")
        self.home_btn = QPushButton("回到首頁")
        self.retry_btn.clicked.connect(lambda: self.retry_requested.emit(self._failed_step))
        self.live_btn.clicked.connect(self.live_export_requested)
        self.home_btn.clicked.connect(self.home_requested)
        self.open_md_btn.clicked.connect(lambda: self._md and os.startfile(self._md))
        self.open_summary_btn.clicked.connect(lambda: self._summary and os.startfile(self._summary))
        self.open_dir_btn.clicked.connect(lambda: self._out_dir and os.startfile(self._out_dir))
        btns = QHBoxLayout()
        for b in (self.retry_btn, self.live_btn, self.open_md_btn, self.open_summary_btn, self.open_dir_btn):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.agent)
        btns.addSpacing(12)
        btns.addWidget(self.home_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 24, 32, 16)
        lay.addWidget(self.title)
        lay.addWidget(self.info)
        lay.addSpacing(8)
        lay.addWidget(self.progress)
        lay.addWidget(self.current)
        lay.addWidget(self.steps)
        lay.addWidget(self.tabs, 1)
        lay.addLayout(btns)
        self._failed_step = 1
        self._md: str | None = None
        self._summary: str | None = None
        self._out_dir: str | None = None
        self._session: Session | None = None

    # ---- 狀態 ----
    def begin(self, title: str, info: str, out_dir: str, from_step: int = 1, session: Session | None = None) -> None:
        self.title.setText(f"會後處理：{title}")
        self.info.setText(info)
        self._out_dir = out_dir
        self._md = self._summary = None
        self._session = session
        self.agent.setChecked(bool(session and session.meta.get("agent_access")))
        self.agent.setEnabled(session is not None)
        self.preview.clear()
        self.summary_view.clear()
        self.tabs.setCurrentIndex(0)
        self.steps.clear()
        for i, (_, label) in enumerate(STEPS, 1):
            it = QListWidgetItem(f"{ICON['done' if i < from_step else 'pending']}  {i}. {label}")
            self.steps.addItem(it)
        self.progress.setValue(int((from_step - 1) / len(STEPS) * 1000))
        self.current.setText("準備中…")
        self._set_running(True)

    def _toggle_agent(self, checked: bool) -> None:
        if self._session is None:
            return
        self._session = Session.load(self._session.folder)
        self.agent.setChecked(confirm_and_set(self, self._session, checked))

    def _set_running(self, running: bool) -> None:
        self.retry_btn.setVisible(False)
        self.home_btn.setEnabled(not running)
        self.live_btn.setEnabled(not running)
        self.open_md_btn.setEnabled(False)
        self.open_summary_btn.setEnabled(False)

    def _mark(self, step: int, state: str, extra: str = "") -> None:
        it = self.steps.item(step - 1)
        if it is None:
            return
        label = STEPS[step - 1][1]
        it.setText(f"{ICON[state]}  {step}. {label}{('　' + extra) if extra else ''}")

    def on_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "post":
            step, total = ev["step"], ev["total"]
            for i in range(1, step):
                it = self.steps.item(i - 1)
                if it and it.text().startswith((ICON["pending"], ICON["running"])):
                    self._mark(i, "done")
            if "略過" in ev["message"]:
                self._mark(step, "skipped", ev["message"].split("：", 1)[-1])
            else:
                self._mark(step, "running")
            frac = ev.get("fraction", 0.0)
            self.progress.setValue(int((step - 1 + frac) / total * 1000))
            self.current.setText(ev["message"] + (f"　{frac * 100:.0f}%" if "fraction" in ev else ""))
        elif t == "post_failed":
            self._failed_step = ev["step"]
            self._mark(ev["step"], "failed")
            self.current.setText(f"❌ {ev['message']}")
            self._set_running(False)
            self.retry_btn.setText(f"從第 {ev['step']} 步重試")
            self.retry_btn.setVisible(True)
        elif t == "post_done":
            for i in range(1, len(STEPS) + 1):
                it = self.steps.item(i - 1)
                if it and it.text().startswith((ICON["pending"], ICON["running"])):
                    self._mark(i, "done")
            self.progress.setValue(1000)
            self._set_running(False)
            self.show_outputs(ev["outputs"], "✅ 完成")

    def show_outputs(self, outputs: list[str], status: str) -> None:
        mds = [p for p in outputs if p.endswith(".md")]
        md = next((p for p in mds if "_摘要" not in Path(p).name), None)
        summary = next((p for p in mds if "_摘要" in Path(p).name), None)
        self._md, self._summary = md, summary
        self.open_md_btn.setEnabled(bool(md))
        self.open_summary_btn.setEnabled(bool(summary))
        self.tabs.setTabEnabled(1, bool(summary))
        if md:
            self._out_dir = str(Path(md).parent)
            self.current.setText(f"{status}：{md}")
            self.preview.setSearchPaths([self._out_dir])  # 讓投影片圖片的相對路徑可顯示
            try:
                self.preview.setMarkdown(_read_md(md))
            except OSError:
                pass
        if summary:
            try:
                self.summary_view.setMarkdown(_read_md(summary))
            except OSError:
                pass
