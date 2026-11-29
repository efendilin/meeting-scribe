"""手機連線：顯示網址與 QR code。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

HELP = (
    "用手機相機掃描 QR code，或在手機瀏覽器輸入上方網址。\n"
    "• 手機在家中 Wi-Fi，或用路由器 VPN 連回家時都用同一個網址（電腦的區網 IP）。\n"
    "• 網址含本次啟動專用的金鑰，關閉 App 後失效；請勿分享。\n"
    "• 第一次開啟時若 Windows 防火牆詢問，請允許「私人網路」。若 VPN 連回後打不開，"
    "請把防火牆規則的「遠端位址」改為「任何」或加入 VPN 網段（預設只允許本機子網路）。"
)


def qr_pixmap(text: str, size: int = 280) -> QPixmap:
    import qrcode

    img = qrcode.make(text, border=2).get_image().convert("RGB")
    data = img.tobytes("raw", "RGB")
    qimg = QImage(data, img.width, img.height, img.width * 3, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(qimg).scaled(size, size, Qt.KeepAspectRatio, Qt.FastTransformation)


class RemoteDialog(QDialog):
    def __init__(self, urls: list[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("手機連線")
        self.urls = urls
        self.combo = QComboBox()
        for u in urls:
            self.combo.addItem(u.split("/?")[0], u)  # 選單只顯示主機與連接埠，不顯示金鑰
        self.combo.currentIndexChanged.connect(self._update)
        self.qr = QLabel(alignment=Qt.AlignCenter)
        self.url = QLabel(textInteractionFlags=Qt.TextSelectableByMouse, wordWrap=True)
        self.url.setObjectName("muted")
        copy = QPushButton("複製網址")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.combo.currentData() or ""))
        close = QPushButton("關閉")
        close.clicked.connect(self.accept)
        help_ = QLabel(HELP, wordWrap=True)
        help_.setObjectName("muted")

        row = QHBoxLayout()
        row.addWidget(QLabel("電腦 IP"))
        row.addWidget(self.combo, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(copy)
        btns.addWidget(close)
        lay = QVBoxLayout(self)
        lay.addLayout(row)
        lay.addWidget(self.qr)
        lay.addWidget(self.url)
        lay.addWidget(help_)
        lay.addLayout(btns)
        self.setMinimumWidth(460)
        if not urls:
            self.qr.setText("找不到電腦的區網 IP，請確認已連上網路。")
        self._update()

    def _update(self) -> None:
        u = self.combo.currentData()
        if u:
            self.qr.setPixmap(qr_pixmap(u))
            self.url.setText(u)
