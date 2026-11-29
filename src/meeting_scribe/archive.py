"""場次的 AI 存取授權、標籤與歸檔。GUI 與 MCP server 共用。

- AI 存取授權：每場會議 meta.agent_access，預設 False（未授權）
- 歸檔：把該場輸出檔（逐字稿、摘要、srt、投影片資料夾）移到 {archive_dir}/{年}/{月}/，
  並重建 {archive_dir}/會議索引.md。只移動 meta.outputs 中、位於輸出目錄內的檔案；不刪除、不覆蓋。
"""
from __future__ import annotations

import logging
import shutil
from datetime import datetime
from pathlib import Path

from .session import Session, sanitize_filename, unique_path

log = logging.getLogger(__name__)

INDEX_NAME = "會議索引.md"


def list_sessions(sessions_dir: Path) -> list[Session]:
    out = []
    for meta in sorted(Path(sessions_dir).glob("*/meta.json"), reverse=True):
        try:
            out.append(Session.load(meta.parent))
        except Exception:  # noqa: BLE001
            log.warning("無法讀取 %s", meta)
    return out


def find_session(sessions_dir: Path, session_id: str) -> Session:
    folder = Path(sessions_dir) / session_id
    if session_id in ("", ".", "..") or Path(session_id).name != session_id or not (folder / "meta.json").exists():
        raise KeyError(f"找不到場次 {session_id}")
    return Session.load(folder)


def agent_allowed(session: Session) -> bool:
    return bool(session.meta.get("agent_access"))


def set_agent_access(session: Session, allowed: bool) -> None:
    session.update(agent_access=bool(allowed),
                   agent_access_changed_at=datetime.now().isoformat(timespec="seconds"))
    log.info("場次 %s AI 存取授權：%s", session.id, "允許" if allowed else "不允許")


def set_tags(session: Session, tags: list[str]) -> list[str]:
    clean = list(dict.fromkeys(t.strip() for t in tags if t and t.strip()))[:20]
    session.update(tags=clean)
    return clean


def _outputs(session: Session) -> list[Path]:
    return [Path(p) for p in session.meta.get("outputs") or [] if Path(p).exists()]


# ---- 隱藏與刪除 ----
BUSY = {"recording", "postprocessing"}


def set_hidden(session: Session, hidden: bool) -> None:
    """從歷史紀錄清單隱藏（不動任何檔案）。"""
    session.update(hidden=bool(hidden))


def deletable_outputs(session: Session, archive_dir: Path | None = None) -> list[Path]:
    """可隨場次一起刪除的輸出檔：meta.outputs / live_outputs 中位於輸出目錄或歸檔目錄內的檔案。"""
    roots = [Path(r).resolve() for r in (session.meta.get("output_dir"), archive_dir) if r]
    out = []
    for p in [Path(x) for x in (session.meta.get("outputs") or []) + (session.meta.get("live_outputs") or [])]:
        if p.exists() and any(root in p.resolve().parents for root in roots) and p not in out:
            out.append(p)
    return out


def delete_session(session: Session, *, include_outputs: bool, archive_dir: Path | None = None,
                   sessions_dir: Path | None = None, trash=None) -> list[Path]:
    """把工作資料夾（與可選的輸出檔）移到資源回收筒。回傳已移除的路徑。

    錄音中或會後處理中的場次拒絕刪除。永遠不做永久刪除。
    """
    if session.meta.get("status") in BUSY:
        raise RuntimeError("這場會議正在錄音或會後處理中，不能刪除")
    if trash is None:
        from send2trash import send2trash as trash
    targets = deletable_outputs(session, archive_dir) if include_outputs else []
    removed = []
    for p in targets:
        trash(str(p))
        removed.append(p)
    trash(str(session.folder))
    removed.append(session.folder)
    log.info("場次 %s 已移到資源回收筒（含輸出：%s）", session.id, include_outputs)
    if archive_dir and sessions_dir and (Path(archive_dir) / INDEX_NAME).exists():
        rebuild_index(Path(archive_dir), Path(sessions_dir))  # 從會議索引移除
    return removed


def archive_meeting(session: Session, archive_dir: Path, sessions_dir: Path) -> list[Path]:
    """移動該場輸出到歸檔目錄，回傳新路徑。已歸檔的再呼叫不會重複移動。"""
    archive_dir = Path(archive_dir)
    started = datetime.fromisoformat(session.meta["started_at"])
    dest_dir = archive_dir / f"{started:%Y}" / f"{started:%m}"
    # 只動輸出目錄或歸檔目錄內的檔案（meta 被竄改時也不會搬走其他地方的檔案）
    roots = [Path(r).resolve() for r in (session.meta.get("output_dir"), archive_dir) if r]
    files = []
    for p in _outputs(session):
        if any(root == p.resolve().parent or root in p.resolve().parents for root in roots):
            files.append(p)
        else:
            log.warning("略過不在輸出目錄內的檔案：%s", p)
    if not files:
        raise FileNotFoundError("這場會議沒有可歸檔的輸出檔（請先完成會後處理）")
    dest_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    # 投影片資料夾與 md 一起搬，維持 md 內的相對路徑
    slides_dirs = {p for p in files if p.is_dir()}
    renames: dict[str, str] = {}
    for d in slides_dirs:
        target = dest_dir / d.name
        if d.resolve().parent == dest_dir.resolve():
            moved.append(d)
            continue
        target = unique_path(target)
        shutil.move(str(d), str(target))
        renames[d.name] = target.name
        moved.append(target)
    for f in files:
        if f in slides_dirs:
            continue
        if f.resolve().parent == dest_dir.resolve():
            moved.append(f)
            continue
        target = unique_path(dest_dir / f.name)
        shutil.move(str(f), str(target))
        if renames and target.suffix == ".md":  # 投影片資料夾改名時修正連結
            text = target.read_text(encoding="utf-8")
            for old, new in renames.items():
                text = text.replace(f"]({old}/", f"]({new}/")
            target.write_text(text, encoding="utf-8")
        moved.append(target)
    session.update(outputs=[str(p) for p in moved], archived_at=datetime.now().isoformat(timespec="seconds"),
                   archive_dir=str(dest_dir))
    rebuild_index(archive_dir, sessions_dir)
    log.info("場次 %s 已歸檔到 %s", session.id, dest_dir)
    return moved


def _link(path: Path, base: Path) -> str:
    rel = path.relative_to(base).as_posix()
    return rel.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def rebuild_index(archive_dir: Path, sessions_dir: Path) -> Path:
    archive_dir = Path(archive_dir)
    rows = []
    for s in list_sessions(sessions_dir):
        outs = [p for p in _outputs(s) if archive_dir.resolve() in p.resolve().parents]
        if not outs:
            continue
        m = s.meta
        d = int(m.get("duration") or 0)
        transcript = next((p for p in outs if p.suffix == ".md" and "_摘要" not in p.name), None)
        summary = next((p for p in outs if p.suffix == ".md" and "_摘要" in p.name), None)
        title = sanitize_filename(m.get("title") or "會議").replace("|", "／")
        rows.append((m.get("started_at", ""), "| {} | {} | {:02d}:{:02d}:{:02d} | {} | {} | {} |".format(
            m.get("started_at", "")[:16].replace("T", " "), title, d // 3600, d % 3600 // 60, d % 60,
            "、".join(m.get("tags") or []),
            f"[逐字稿]({_link(transcript, archive_dir)})" if transcript else "",
            f"[摘要]({_link(summary, archive_dir)})" if summary else "")))
    lines = ["# 會議索引", "", f"> 由 Meeting Scribe 自動產生（{datetime.now():%Y-%m-%d %H:%M}），請勿手動編輯。", "",
             "| 日期 | 標題 | 長度 | 標籤 | 逐字稿 | 摘要 |", "|---|---|---|---|---|---|"]
    lines += [r for _, r in sorted(rows, reverse=True)]
    path = archive_dir / INDEX_NAME
    archive_dir.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
