"""GUI 進入點：python -m meeting_scribe.main（或 meeting-scribe）。"""
from __future__ import annotations

import logging
import os
import sys

from .config import get_settings
from .logging_setup import setup_logging

log = logging.getLogger("meeting_scribe")


def main() -> int:
    _ensure_std_streams()
    setup_logging()
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .ui import style
    from .ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("Meeting Scribe")
    style.apply(app)
    try:
        settings = get_settings()
    except Exception as e:  # noqa: BLE001
        log.exception("設定檔讀取失敗")
        QMessageBox.critical(None, "設定檔錯誤", f"config.yaml 讀取失敗：\n{e}")
        return 1
    win = MainWindow(settings)
    win.show()
    code = app.exec()
    log.info("程式結束")
    hard_exit(code)
    return code


def _ensure_std_streams() -> None:
    """pythonw（捷徑啟動）沒有主控台，sys.stdout/stderr 是 None。

    第三方套件（uvicorn 的 log formatter 會呼叫 sys.stdout.isatty()、tqdm 進度條等）不檢查就使用，
    會直接崩潰；接到 devnull 讓它們照常運作。log 另外寫入檔案。
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def hard_exit(code: int) -> None:
    """略過原生程式庫的卸載直接結束行程。

    同一行程先後用過 CTranslate2（即時 / 精修模型）與 PyTorch（pyannote）的 CUDA 後，Windows 上
    Python 結束時 DLL 卸載會觸發 0xC0000409 崩潰（os._exit 的 ExitProcess 也會）。此時錄音已停止、
    檔案都已關閉，先把 log 寫完再用 TerminateProcess 結束。
    """
    import logging as _logging

    for stream in (sys.stdout, sys.stderr):  # pythonw（捷徑啟動）沒有主控台，兩者都是 None
        if stream is not None:
            stream.flush()
    _logging.shutdown()
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess(k32.GetCurrentProcess(), code & 0xFFFFFFFF)
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
