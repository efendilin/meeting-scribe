"""開始錄製前的設定頁。"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from ..config import Settings
from ..recorder import RecordOptions

log = logging.getLogger(__name__)

NO_MIC = "__none__"


class SetupPage(QWidget):
    start_requested = Signal(object)  # RecordOptions
    history_requested = Signal()
    remote_toggled = Signal(bool)
    remote_dialog_requested = Signal()

    def __init__(self, settings: Settings, qsettings: QSettings) -> None:
        super().__init__()
        self.settings = settings
        self.qs = qsettings

        self.title = QLineEdit(placeholderText="例如：週會")
        self.system_dev = QComboBox()
        self.mic_dev = QComboBox()
        refresh = QPushButton("重新整理裝置")
        refresh.clicked.connect(self.load_devices)
        self.preset = QComboBox()
        self.preset.addItem("（不使用）", None)
        for name, terms in settings.asr.glossary_presets.items():
            self.preset.addItem(name, name)
            self.preset.setItemData(self.preset.count() - 1, "、".join(terms), Qt.ToolTipRole)
        self.preset.setToolTip("可選術語集，於 config.yaml 的 asr.glossary_presets 編輯")
        self._restore_combo(self.preset, "glossary_preset")
        self.glossary = QLineEdit(placeholderText="以逗號分隔，例如：產品名稱、人名、專有縮寫")
        self.output_dir = QLineEdit(str(self.qs.value("output_dir", str(settings.output.dir))))
        browse = QPushButton("瀏覽…")
        browse.clicked.connect(self._browse)
        out_row = QHBoxLayout()
        out_row.addWidget(self.output_dir, 1)
        out_row.addWidget(browse)

        self.keep_audio = QCheckBox("保留錄音檔")
        self.keep_audio.setChecked(self.qs.value("keep_audio", True, type=bool))
        self.keep_audio_hint = QLabel(
            f"不保留：錄音只暫存在記憶體（16 kHz 單聲道，上限 {settings.storage.ram_audio_limit_mb / 1024:g} GB），"
            "不寫入硬碟，會後處理完即清除。程式當機時只剩即時逐字稿。")
        self.keep_audio_hint.setObjectName("muted")
        self.keep_audio_hint.setWordWrap(True)
        self.keep_audio.toggled.connect(lambda on: self.keep_audio_hint.setVisible(not on))
        self.keep_audio_hint.setVisible(not self.keep_audio.isChecked())
        self.vision = QCheckBox("處理影像（投影片偵測 + OCR）")
        self.vision.setChecked(self.qs.value("vision", settings.vision.enabled, type=bool))
        self.vision.setToolTip("偵測投影片切換並 OCR，結果插入逐字稿；關閉時完全不擷取畫面")
        self.summarize = QCheckBox(f"會後產生摘要（本機 Ollama：{settings.summarize.model}）")
        self.summarize.setChecked(self.qs.value("summarize", settings.summarize.enabled, type=bool))
        self.summarize.setToolTip("用本機 LLM 產生摘要，資料不離開電腦；Ollama 未啟動或模型未下載時自動略過")
        self.window_combo = QComboBox()
        self.window_combo.setToolTip("只擷取這個視窗（建議選會議或簡報視窗）")
        self.vision.toggled.connect(self._update_vision_row)

        dev_row = QHBoxLayout()
        dev_row.addWidget(self.system_dev, 1)
        dev_row.addWidget(refresh)

        self.speaker_mode = QComboBox()
        self.speaker_mode.addItem("多人（會後自動分辨講者A、B…）", False)
        self.speaker_mode.addItem("只有一位講者（演講、上課）", True)
        self.speaker_mode.setToolTip("只有一位時略過說話者分離：不會誤拆成多位講者，精修也較快")
        self.speaker_name = QLineEdit(placeholderText="講者名稱（選填，例如：王老師）")
        self.speaker_name.setText(str(self.qs.value("speaker_name", "")))
        self.speaker_mode.setCurrentIndex(1 if self.qs.value("single_speaker", False, type=bool) else 0)
        self.speaker_mode.currentIndexChanged.connect(lambda _: self._update_speaker_row())
        speaker_row = QHBoxLayout()
        speaker_row.addWidget(self.speaker_mode, 1)
        speaker_row.addWidget(self.speaker_name, 1)

        form = QFormLayout()
        form.addRow("會議標題", self.title)
        form.addRow("系統聲音（對方）", dev_row)
        form.addRow("對方講者", speaker_row)
        form.addRow("麥克風（我）", self.mic_dev)
        form.addRow("術語集", self.preset)
        form.addRow("本次術語", self.glossary)
        form.addRow("輸出目錄", out_row)
        form.addRow("", self.keep_audio)
        form.addRow("", self.keep_audio_hint)
        form.addRow("", self.summarize)
        form.addRow("", self.vision)
        self._window_label = QLabel("會議視窗")
        form.addRow(self._window_label, self.window_combo)

        tip = QLabel("🎧 建議使用耳機：用喇叭時麥克風會收到對方聲音，造成重複逐字稿。\n"
                     "看 YouTube 等不需要錄自己時，麥克風選「不錄麥克風」。")
        tip.setWordWrap(True)
        tip.setObjectName("tip")
        self.consent = QCheckBox("我已確認取得所有與會者同意錄音")
        self.start_btn = QPushButton("● 開始錄製")
        self.start_btn.setObjectName("primary")
        self.start_btn.setEnabled(False)
        self.start_btn.setMinimumHeight(44)
        self.consent.toggled.connect(self.start_btn.setEnabled)
        self.start_btn.clicked.connect(self._start)

        header = QLabel("Meeting Scribe")
        header.setObjectName("header")
        sub = QLabel("所有處理都在本機進行，資料不會離開這台電腦。")
        sub.setObjectName("muted")
        history_btn = QPushButton("歷史紀錄")
        history_btn.clicked.connect(self.history_requested)
        self.remote = QCheckBox("允許手機連線")
        self.remote.setToolTip("手機在家中 Wi-Fi 或經路由器 VPN 連回時，可用瀏覽器看即時字幕、標記重點、擷取畫面")
        self.remote.setChecked(self.qs.value("remote_enabled", False, type=bool))
        self.remote.toggled.connect(self._on_remote)
        self.remote_btn = QPushButton("📱 手機連線…")
        self.remote_btn.clicked.connect(self.remote_dialog_requested)
        self.remote_btn.setEnabled(False)
        head_row = QHBoxLayout()
        head_row.addWidget(header)
        head_row.addStretch(1)
        head_row.addWidget(self.remote)
        head_row.addWidget(self.remote_btn)
        head_row.addSpacing(12)
        head_row.addWidget(history_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(32, 24, 32, 24)
        lay.addLayout(head_row)
        lay.addWidget(sub)
        lay.addSpacing(12)
        lay.addLayout(form)
        lay.addSpacing(8)
        lay.addWidget(tip)
        lay.addStretch(1)
        lay.addWidget(self.consent)
        lay.addWidget(self.start_btn)

        self.load_devices()
        self._update_vision_row(self.vision.isChecked())
        self._update_speaker_row()

    def _on_remote(self, on: bool) -> None:
        self.qs.setValue("remote_enabled", on)
        self.remote_toggled.emit(on)

    def set_remote_running(self, running: bool) -> None:
        self.remote_btn.setEnabled(running)
        if not running and self.remote.isChecked():
            self.remote.blockSignals(True)
            self.remote.setChecked(False)
            self.remote.blockSignals(False)
            self.qs.setValue("remote_enabled", False)

    @property
    def single_speaker(self) -> bool:
        return bool(self.speaker_mode.currentData())

    def _update_speaker_row(self) -> None:
        self.speaker_name.setVisible(self.single_speaker)

    def _update_vision_row(self, on: bool) -> None:
        self.window_combo.setVisible(on)
        self._window_label.setVisible(on)

    def load_windows(self) -> None:
        from ..capture.window import list_windows

        self.window_combo.clear()
        self.window_combo.addItem("整個螢幕（主螢幕）", None)
        for w in list_windows():
            if w["title"] == "Meeting Scribe":  # 不列出自己
                continue
            title = w["title"] if len(w["title"]) <= 70 else w["title"][:67] + "…"
            self.window_combo.addItem(title, w["hwnd"])
            self.window_combo.setItemData(self.window_combo.count() - 1, w["title"], Qt.ToolTipRole)
        last = self.qs.value("window_title")
        if last:
            i = self.window_combo.findData(last, Qt.ToolTipRole)
            if i >= 0:
                self.window_combo.setCurrentIndex(i)

    def load_devices(self) -> None:
        self.load_windows()
        from ..capture.mic import list_mic_devices
        from ..capture.system_audio import list_loopback_devices

        self.system_dev.clear()
        self.mic_dev.clear()
        try:
            loopbacks = list_loopback_devices()
        except Exception as e:  # noqa: BLE001
            loopbacks = []
            QMessageBox.warning(self, "找不到系統聲音裝置", str(e))
        default_lb = next((d for d in loopbacks if d["is_default"]), None)
        self.system_dev.addItem(f"預設輸出裝置（{default_lb['name'] if default_lb else '未知'}）", None)
        for d in loopbacks:
            self.system_dev.addItem(d["name"], d["index"])

        try:
            mics = list_mic_devices()
        except Exception as e:  # noqa: BLE001
            mics = []
            log.warning("列出麥克風失敗：%s", e)
        default_mic = next((d for d in mics if d["is_default"]), None)
        self.mic_dev.addItem(f"預設麥克風（{default_mic['name'] if default_mic else '未知'}）", None)
        for d in mics:
            if d["hostapi"] == "Windows WASAPI":
                self.mic_dev.addItem(d["name"], d["index"])
        self.mic_dev.addItem("不錄麥克風", NO_MIC)

        self._restore_combo(self.system_dev, "system_device")
        self._restore_combo(self.mic_dev, "mic_device")

    def _restore_combo(self, combo: QComboBox, key: str) -> None:
        name = self.qs.value(key)
        if name:
            i = combo.findText(name)
            if i >= 0:
                combo.setCurrentIndex(i)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "選擇輸出目錄", self.output_dir.text())
        if d:
            self.output_dir.setText(d)

    def _start(self) -> None:
        out = Path(self.output_dir.text().strip() or str(self.settings.output.dir))
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "輸出目錄無法使用", f"{out}\n{e}")
            return
        self.qs.setValue("output_dir", str(out))
        self.qs.setValue("keep_audio", self.keep_audio.isChecked())
        self.qs.setValue("glossary_preset", self.preset.currentText() if self.preset.currentData() else "")
        self.qs.setValue("vision", self.vision.isChecked())
        self.qs.setValue("summarize", self.summarize.isChecked())
        self.qs.setValue("single_speaker", self.single_speaker)
        self.qs.setValue("speaker_name", self.speaker_name.text().strip())
        hwnd = self.window_combo.currentData() if self.vision.isChecked() else None
        window_title = self.window_combo.itemData(self.window_combo.currentIndex(), Qt.ToolTipRole) or ""
        if self.vision.isChecked():
            self.qs.setValue("window_title", window_title)
        # 「預設…」項目不記，讓下次仍跟隨系統預設
        self.qs.setValue("system_device", self.system_dev.currentText() if self.system_dev.currentData() is not None else "")
        self.qs.setValue("mic_device", self.mic_dev.currentText() if self.mic_dev.currentData() is not None else "")
        mic = self.mic_dev.currentData()
        opts = RecordOptions(
            title=self.title.text().strip() or "會議",
            output_dir=out,
            system_device=self.system_dev.currentData(),
            mic_device=None if mic == NO_MIC else mic,
            use_mic=mic != NO_MIC,
            glossary=[g.strip() for g in self.glossary.text().replace("，", ",").split(",") if g.strip()],
            glossary_preset=self.preset.currentData(),
            vision=self.vision.isChecked(),
            window_hwnd=hwnd,
            window_title=window_title,
            keep_audio=self.keep_audio.isChecked(),
            single_speaker=self.single_speaker,
            summarize=self.summarize.isChecked(),
            speaker_name=self.speaker_name.text().strip() if self.single_speaker else "",
        )
        self.consent.setChecked(False)
        self.start_requested.emit(opts)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.start_btn.isEnabled():
            self._start()
        else:
            super().keyPressEvent(e)
