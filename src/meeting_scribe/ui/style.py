"""全域樣式（Fusion + 少量 QSS），跟隨系統淺色／深色。"""
from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

QSS = """
QLabel#header { font-size: 22px; font-weight: 600; }
QLabel#sectionTitle { font-size: 13px; font-weight: 600; color: palette(placeholder-text); padding: 4px 0; }
QLabel#muted { color: palette(placeholder-text); }
QLabel#tip { background: rgba(255, 196, 0, 0.14); border-radius: 6px; padding: 10px; }
QLabel#rec { color: #d93025; font-weight: 700; padding-right: 8px; }
QLabel#captionText { font-size: 24px; line-height: 140%; }
QFrame#caption { border: 1px solid palette(mid); border-radius: 8px; background: palette(base); }
QFrame#statusbar { border-top: 1px solid palette(mid); }
QListWidget#history { font-size: 14px; }
QListWidget#history::item { padding: 6px 4px; border-bottom: 1px solid rgba(127,127,127,0.18); }
QPushButton { padding: 6px 14px; }
QPushButton#primary { background: #2f6fdb; color: white; border-radius: 6px; font-weight: 600; }
QPushButton#primary:disabled { background: rgba(127,127,127,0.35); }
QPushButton#danger { background: #d93025; color: white; border-radius: 6px; font-weight: 600; }
QPushButton#danger:disabled { background: rgba(127,127,127,0.35); }
QPushButton#latest { background: #2f6fdb; color: white; border-radius: 12px; }
"""


def apply(app: QApplication) -> None:
    # Qt 6.5+ 的 Fusion 會依 Windows 淺色／深色設定自動切換 palette
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft JhengHei UI", 10))
    app.setStyleSheet(QSS)
