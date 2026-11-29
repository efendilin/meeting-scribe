"""錄製中頁面：左「目前字幕」大字、右「歷史字幕」可捲動、下方狀態列。"""
from __future__ import annotations

import bisect
import html
import math

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
    QSplitter, QVBoxLayout, QWidget,
)

THUMB = QSize(160, 90)
SPEAKER = {"system": "對方", "mic": "我"}
COLOR = {"system": "#2f6fdb", "mic": "#1f9d55"}
FADE_MS = 5000


def fmt_ts(t: float) -> str:
    t = int(t)
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


class CaptionBox(QFrame):
    """單一聲道的目前字幕：partial 灰色斜體、final 正常字體，數秒後淡出。"""

    def __init__(self, channel: str) -> None:
        super().__init__()
        self.channel = channel
        self.setObjectName("caption")
        self.seg = 0
        self.name = name = QLabel(SPEAKER[channel])
        name.setStyleSheet(f"color:{COLOR[channel]}; font-weight:600; font-size:15px;")
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.text.setObjectName("captionText")
        self.text.setMinimumHeight(90)
        lay = QVBoxLayout(self)
        lay.addWidget(name)
        lay.addWidget(self.text, 1)
        self._fade = QTimer(self, singleShot=True, interval=FADE_MS)
        self._fade.timeout.connect(self.clear)

    def partial(self, seg: int, text: str) -> None:
        if seg < self.seg:
            return
        self.seg = seg
        self._fade.stop()
        self.text.setText(f'<span style="color:gray; font-style:italic;">{html.escape(text)}</span>')

    def final(self, seg: int, text: str) -> None:
        if seg < self.seg:
            return
        self.seg = seg
        self.text.setText(html.escape(text))
        self._fade.start()

    def drop(self, seg: int) -> None:
        if seg == self.seg:
            self.clear()

    def clear(self) -> None:
        self.text.setText("")


class HistoryPanel(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.search = QLineEdit(placeholderText="🔍 搜尋歷史字幕")
        self.search.textChanged.connect(self._apply_filter)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.list.setObjectName("history")
        self.latest_btn = QPushButton("↓ 回到最新")
        self.latest_btn.setObjectName("latest")
        self.latest_btn.hide()
        self.latest_btn.clicked.connect(self._to_bottom)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scroll)
        title = QLabel("歷史字幕")
        title.setObjectName("sectionTitle")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(title)
        lay.addWidget(self.search)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.latest_btn)
        self.list.setIconSize(THUMB)
        self.list.itemDoubleClicked.connect(self._open_item)
        self._times: list[float] = []
        self._slides: dict[int, QListWidgetItem] = {}
        self._finals: dict[str, QListWidgetItem] = {}
        self.speakers = dict(SPEAKER)

    def reset(self) -> None:
        self.list.clear()
        self._times = []
        self._slides = {}
        self._finals = {}
        self.search.clear()
        self.latest_btn.hide()

    def _at_bottom(self) -> bool:
        sb = self.list.verticalScrollBar()
        return sb.value() >= sb.maximum() - 4

    def _on_scroll(self) -> None:
        if self._at_bottom():
            self.latest_btn.hide()

    def _to_bottom(self) -> None:
        self.list.scrollToBottom()
        self.latest_btn.hide()

    def _insert(self, t: float, item: QListWidgetItem) -> None:
        """依時間插入（兩聲道 final 完成順序不一定照時間）；使用者往上捲時不強制拉回。"""
        stick = self._at_bottom()
        i = bisect.bisect_right(self._times, t)
        self._times.insert(i, t)
        self.list.insertItem(i, item)
        q = self.search.text().strip().lower()
        item.setHidden(bool(q) and q not in item.text().lower())
        if stick:
            QTimer.singleShot(0, self.list.scrollToBottom)
        else:
            self.latest_btn.show()

    def add_final(self, ev: dict) -> None:
        ch = ev["channel"]
        item = QListWidgetItem(f"{fmt_ts(ev['t0'])}  {self.speakers[ch]}  {ev['text']}")
        item.setForeground(QColor(COLOR[ch]))
        item.setData(Qt.UserRole, ev)
        self._finals[ev["id"]] = item
        self._insert(ev["t0"], item)

    def remove_final(self, final_id: str) -> None:
        item = self._finals.pop(final_id, None)
        if item is None:
            return
        row = self.list.row(item)
        if row >= 0:
            self.list.takeItem(row)
            del self._times[row]

    def add_mark(self, t: float) -> None:
        item = QListWidgetItem(f"⭐ {fmt_ts(t)}  重點標記")
        item.setBackground(QColor(255, 214, 10, 60))
        self._insert(t, item)

    def add_slide(self, ev: dict) -> None:
        pix = QPixmap(ev["thumb"])
        icon = QIcon(pix.scaled(THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)) if not pix.isNull() else None
        if ev["index"] in self._slides:  # 同一張投影片的動畫更新：只換縮圖
            if icon:
                self._slides[ev["index"]].setIcon(icon)
            return
        item = QListWidgetItem(f"📊 投影片 {ev['index']}  {fmt_ts(ev['t'])}")
        if icon:
            item.setIcon(icon)
        item.setData(Qt.UserRole, {"slide": ev["index"], "path": ev["thumb"]})
        item.setToolTip("點兩下放大")
        self._slides[ev["index"]] = item
        self._insert(ev["t"], item)

    def set_slide_text(self, index: int, text: str) -> None:
        item = self._slides.get(index)
        if item is not None and text:
            item.setToolTip(f"OCR：\n{text}\n\n（點兩下放大）")

    def _open_item(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if isinstance(data, dict) and "slide" in data:
            SlideDialog(data["path"], f"投影片 {data['slide']}", self).exec()

    def _apply_filter(self, q: str) -> None:
        q = q.strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())


class SlideDialog(QDialog):
    def __init__(self, path: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        pix = QPixmap(path)
        screen = self.screen().availableGeometry() if self.screen() else None
        max_w, max_h = (int(screen.width() * 0.8), int(screen.height() * 0.8)) if screen else (1280, 720)
        label = QLabel()
        label.setPixmap(pix.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                        if pix.width() > max_w or pix.height() > max_h else pix)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(label)


def level_to_pct(rms: float) -> int:
    db = 20 * math.log10(max(rms, 1e-6))
    return int(max(0.0, min(1.0, (db + 60) / 60)) * 100)


class LivePage(QWidget):
    stop_requested = Signal()
    mark_requested = Signal()
    snapshot_requested = Signal()
    remote_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.title = QLabel("")
        self.title.setObjectName("header")
        self.rec_dot = QLabel("● REC")
        self.rec_dot.setObjectName("rec")
        self.mark_btn = QPushButton("⭐ 標記重點")
        self.mark_btn.clicked.connect(self.mark_requested)
        self.stop_btn = QPushButton("■ 停止")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.clicked.connect(self.stop_requested)
        self.snap_btn = QPushButton("📸 擷取畫面")
        self.snap_btn.setToolTip("擷取目前畫面（有開影像模組時擷取會議視窗，否則擷取主螢幕），插入逐字稿並 OCR")
        self.snap_btn.clicked.connect(self.snapshot_requested)
        self.remote_btn = QPushButton("📱")
        self.remote_btn.setToolTip("手機連線網址與 QR code")
        self.remote_btn.clicked.connect(self.remote_requested)
        self.remote_btn.setVisible(False)
        top = QHBoxLayout()
        top.addWidget(self.rec_dot)
        top.addWidget(self.title, 1)
        top.addWidget(self.remote_btn)
        top.addWidget(self.snap_btn)
        top.addWidget(self.mark_btn)
        top.addWidget(self.stop_btn)

        self.captions = {"system": CaptionBox("system"), "mic": CaptionBox("mic")}
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        cap_title = QLabel("目前字幕")
        cap_title.setObjectName("sectionTitle")
        ll.addWidget(cap_title)
        ll.addWidget(self.captions["system"], 1)
        ll.addWidget(self.captions["mic"], 1)
        self.history = HistoryPanel()
        split = QSplitter(Qt.Horizontal)
        split.addWidget(left)
        split.addWidget(self.history)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([700, 470])
        split.setChildrenCollapsible(False)

        # 狀態列
        self.elapsed = QLabel("00:00:00")
        self.meters = {ch: QProgressBar(maximum=100, textVisible=False, fixedWidth=90, fixedHeight=10)
                       for ch in ("system", "mic")}
        self.vram = QLabel("VRAM —")
        self.queue = QLabel("佇列 0")
        self.latency = QLabel("延遲 —")
        self.asr = QLabel("ASR 載入中…")
        self.ram = QLabel("")
        self.ram.setToolTip("錄音只暫存在記憶體，不寫入硬碟")
        status = QHBoxLayout()
        status.addWidget(self.elapsed)
        self.meter_labels = {}
        for ch, m in self.meters.items():
            status.addSpacing(12)
            self.meter_labels[ch] = QLabel(SPEAKER[ch])
            status.addWidget(self.meter_labels[ch])
            status.addWidget(m)
        status.addStretch(1)
        for w in (self.ram, self.asr, self.vram, self.queue, self.latency):
            status.addSpacing(16)
            status.addWidget(w)
        bar = QFrame()
        bar.setObjectName("statusbar")
        bar.setLayout(status)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 8)
        lay.addLayout(top)
        lay.addWidget(split, 1)
        lay.addWidget(bar)

    def begin(self, title: str, use_mic: bool, other_name: str = SPEAKER["system"]) -> None:
        """other_name：對方聲道的顯示名稱（單一講者模式為講者名稱）。"""
        self.title.setText(title)
        self.history.reset()
        self.history.speakers["system"] = other_name
        self.captions["system"].name.setText(other_name)
        self.meter_labels["system"].setText(other_name)
        for c in self.captions.values():
            c.seg = 0
            c.clear()
        self.captions["mic"].setVisible(use_mic)
        self.meters["mic"].setEnabled(use_mic)
        self.asr.setText("ASR 載入中…")
        self.ram.setText("")
        self.stop_btn.setEnabled(True)
        self.mark_btn.setEnabled(True)
        self.snap_btn.setEnabled(True)
        self.rec_dot.setText("● REC")

    def stopping(self) -> None:
        self.stop_btn.setEnabled(False)
        self.mark_btn.setEnabled(False)
        self.snap_btn.setEnabled(False)
        self.rec_dot.setText("⏳")

    def on_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "partial":
            self.captions[ev["channel"]].partial(ev["seg"], ev["text"])
        elif t == "final":
            self.captions[ev["channel"]].final(ev["seg"], ev["text"])
            self.history.add_final(ev)
        elif t == "final_drop":
            self.captions[ev["channel"]].drop(ev["seg"])
        elif t == "retract":  # 回音撤回
            self.history.remove_final(ev["id"])
            self.captions[ev["channel"]].clear()
        elif t == "mark":
            self.history.add_mark(ev["t"])
        elif t == "slide":
            self.history.add_slide(ev)
        elif t == "slide_ocr":
            self.history.set_slide_text(ev["index"], ev["text"])
        elif t == "asr_ready":
            self.asr.setText(f"ASR {ev['model']}")
        elif t == "status":
            self._status(ev)

    def _status(self, ev: dict) -> None:
        self.elapsed.setText(fmt_ts(ev.get("elapsed", 0)))
        for ch, lvl in (ev.get("levels") or {}).items():
            self.meters[ch].setValue(level_to_pct(lvl))
        if ev.get("vram_free_mb") is not None:
            self.vram.setText(f"VRAM 可用 {ev['vram_free_mb'] / 1024:.1f} GB")
        if ev.get("memory_audio_mb") is not None:
            self.ram.setText(f"🔒 記憶體錄音 {ev['memory_audio_mb']:.0f} MB")
        self.queue.setText(f"佇列 {ev.get('queue', 0)}")
        if ev.get("latency") is not None:
            self.latency.setText(f"延遲 {ev['latency']:.1f}s")
        if ev.get("message"):
            self.asr.setText(ev["message"])
