"""Session 工作資料夾與 meta.json 管理。"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_INVALID = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """Windows 不合法字元換成 _，並去掉結尾的點與空白。"""
    s = _INVALID.sub("_", name).strip().rstrip(". ")
    return (s[:max_len].rstrip(". ") or "untitled")


def unique_path(path: Path) -> Path:
    """同名已存在時加 _2、_3…，不覆蓋。"""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    i = 2
    while True:
        cand = path.with_name(f"{stem}_{i}{suffix}")
        if not cand.exists():
            return cand
        i += 1


class Session:
    def __init__(self, folder: Path, meta: dict[str, Any]) -> None:
        self.folder = folder
        self.meta = meta
        self._lock = threading.Lock()

    @property
    def id(self) -> str:
        return self.folder.name

    @property
    def audio_system(self) -> Path:
        return self.folder / "audio_system.wav"

    @property
    def audio_mic(self) -> Path:
        return self.folder / "audio_mic.wav"

    @property
    def live_transcript(self) -> Path:
        return self.folder / "live_transcript.jsonl"

    @classmethod
    def create(cls, sessions_dir: Path, title: str, started: datetime | None = None, **meta: Any) -> "Session":
        started = started or datetime.now()
        base = f"{started:%Y-%m-%d_%H%M}_{sanitize_filename(title or '會議')}"
        folder = unique_path(Path(sessions_dir) / base)
        folder.mkdir(parents=True)
        s = cls(folder, {"title": title, "started_at": started.isoformat(timespec="seconds"), "status": "recording",
                         "steps": {}, **meta})
        s.save()
        return s

    @classmethod
    def load(cls, folder: Path | str) -> "Session":
        folder = Path(folder)
        return cls(folder, json.loads((folder / "meta.json").read_text(encoding="utf-8")))

    def discard_audio(self) -> list[str]:
        """刪除錄音／影片檔（使用者選擇不留存時），保留逐字稿與 meta。回傳已刪除的檔名。"""
        removed = []
        for p in (self.audio_system, self.audio_mic, self.folder / "video.mp4"):
            if p.exists():
                p.unlink()
                removed.append(p.name)
        self.update(audio_discarded=True)
        return removed

    def update(self, **fields: Any) -> None:
        with self._lock:
            self.meta.update(fields)
        self.save()

    def save(self) -> None:
        with self._lock:
            tmp = self.folder / "meta.json.tmp"
            tmp.write_text(json.dumps(self.meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            tmp.replace(self.folder / "meta.json")
