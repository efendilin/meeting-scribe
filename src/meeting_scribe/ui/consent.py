"""AI 助理存取授權的確認對話框（會後處理頁與歷史紀錄頁共用）。"""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget

from ..archive import set_agent_access
from ..session import Session

WARNING = (
    "允許後，透過 MCP 連接的 AI 助理（例如 Claude Code）可以讀取這場會議的逐字稿、投影片文字，"
    "並寫入摘要、設定標籤、歸檔。\n\n"
    "若 AI 助理使用雲端模型，逐字稿內容會傳送到該模型的服務商，不再只留在本機。\n"
    "請確認與會者同意後再開啟。隨時可以在這裡或歷史紀錄頁關閉。"
)


def confirm_and_set(parent: QWidget, session: Session, allowed: bool) -> bool:
    """開啟時先確認；回傳最後的授權狀態。"""
    if allowed:
        r = QMessageBox.question(parent, "允許 AI 助理存取這場會議？", WARNING)
        if r != QMessageBox.Yes:
            return False
    set_agent_access(session, allowed)
    return allowed
