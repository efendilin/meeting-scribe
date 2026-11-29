"""Log 同時寫入 logs/meeting_scribe.log（rotating）與 console。"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from .config import PROJECT_ROOT

_FMT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"
_configured = False


def setup_logging(level: int = logging.INFO) -> None:
    global _configured
    if _configured:
        return
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    fh = RotatingFileHandler(log_dir / "meeting_scribe.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(logging.Formatter(_FMT))
    root.addHandler(fh)
    if sys.stderr is not None:  # pythonw 沒有主控台時只寫檔案
        ch = logging.StreamHandler(sys.stderr)
        ch.setFormatter(logging.Formatter(_FMT))
        root.addHandler(ch)
    for noisy in ("httpx", "httpx2", "huggingface_hub", "urllib3", "numba", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _install_excepthooks()
    _configured = True


def _install_excepthooks() -> None:
    """未處理的例外寫進 log。GUI 以 pythonw / 隱藏視窗啟動時 stderr 看不到，否則會無聲失敗。"""
    import threading

    crash = logging.getLogger("meeting_scribe.crash")

    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        crash.critical("未處理的例外", exc_info=(exc_type, exc, tb))

    def thread_hook(args):
        crash.critical("執行緒 %s 未處理的例外", args.thread.name if args.thread else "?",
                       exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = hook
    threading.excepthook = thread_hook
