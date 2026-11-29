"""Meeting Scribe MCP server（stdio）：讓使用者同意的場次可由外部 AI 助理摘要、整理、歸檔。

註冊（Claude Code）：
  claude mcp add meeting-scribe -- "<專案>/.venv/Scripts/python.exe" -m meeting_scribe.mcp_server

同意機制：
- 每場會議 meta.agent_access（在 Meeting Scribe 的會後處理頁或歷史紀錄頁切換），預設不允許
- 未授權的場次只回傳基本資訊（標題、時間、狀態），任何內容與寫入都拒絕
- 只開放已結束的場次；錄音中的會議不開放
- 寫入只限輸出目錄與歸檔目錄；不刪除、不覆蓋；錄音與工作資料夾唯讀

stdout 是 MCP 通道：log 只寫檔案與 stderr。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from .archive import agent_allowed, archive_meeting, find_session, list_sessions, set_tags
from .config import Settings, get_settings
from .session import Session, unique_path

log = logging.getLogger("meeting_scribe.mcp")

FINISHED = {"done", "done_live", "post_failed", "recorded", "interrupted"}


class AccessDenied(Exception):
    pass


class MeetingService:
    """MCP 工具背後的邏輯（不依賴 MCP，方便測試）。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.sessions_dir = Path(settings.storage.sessions_dir)

    # ---- 共用 ----
    def _session(self, meeting_id: str, *, need_access: bool = True) -> Session:
        try:
            s = find_session(self.sessions_dir, meeting_id)
        except KeyError as e:
            raise AccessDenied(str(e)) from e
        if s.meta.get("status") not in FINISHED:
            raise AccessDenied(f"場次 {meeting_id} 尚未結束（{s.meta.get('status')}），錄音中的會議不開放存取")
        if need_access and not agent_allowed(s):
            raise AccessDenied(f"場次 {meeting_id} 未授權 AI 存取。請使用者在 Meeting Scribe 的會後處理頁或歷史紀錄頁"
                               "開啟「允許 AI 助理存取」後再試。")
        return s

    @staticmethod
    def _outputs(s: Session) -> list[Path]:
        return [Path(p) for p in s.meta.get("outputs") or [] if Path(p).exists()]

    def _transcript_md(self, s: Session) -> Path | None:
        return next((p for p in self._outputs(s) if p.suffix == ".md" and "_摘要" not in p.name), None)

    # ---- 讀 ----
    def list_meetings(self, limit: int = 20, query: str = "") -> list[dict]:
        out = []
        q = query.strip().lower()
        for s in list_sessions(self.sessions_dir):
            m = s.meta
            if m.get("source") == "cli" or m.get("hidden"):  # 使用者從清單隱藏的場次也不列出
                continue
            if q and q not in (m.get("title") or "").lower() and not any(q in t.lower() for t in m.get("tags") or []):
                continue
            allowed = agent_allowed(s)
            outs = self._outputs(s)
            item = {
                "meeting_id": s.id, "title": m.get("title"), "started_at": m.get("started_at"),
                "duration_s": round(float(m.get("duration") or 0)), "status": m.get("status"),
                "agent_access": allowed,
            }
            if allowed:
                item.update(
                    tags=m.get("tags") or [],
                    has_transcript=self._transcript_md(s) is not None,
                    has_summary=any("_摘要" in p.name for p in outs),
                    archived=bool(m.get("archived_at")),
                    speakers=m.get("speaker_mode", "auto"),
                    slides=m.get("slides", 0),
                )
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def get_transcript(self, meeting_id: str, fmt: str = "markdown", start_s: float | None = None,
                       end_s: float | None = None) -> str:
        s = self._session(meeting_id)
        tjson = s.folder / "transcript.json"
        if fmt == "json" or start_s is not None or end_s is not None:
            if tjson.exists():
                utts = json.loads(tjson.read_text(encoding="utf-8"))["utterances"]
            else:  # 只有即時版：從 live_transcript.jsonl
                from .post.merge import ME, system_label
                from .post.recovery import read_live

                finals, _ = read_live(s)
                other = system_label(s.meta)
                utts = [{"speaker": ME if f["channel"] == "mic" else other, "channel": f["channel"],
                         "start": f["t0"], "end": f["t1"], "text": f["text"]} for f in finals]
            lo = start_s if start_s is not None else float("-inf")
            hi = end_s if end_s is not None else float("inf")
            utts = [u for u in utts if u["end"] >= lo and u["start"] <= hi]
            return json.dumps({"meeting_id": s.id, "title": s.meta.get("title"), "utterances": utts},
                              ensure_ascii=False)
        md = self._transcript_md(s) or next(iter(Path(p) for p in s.meta.get("live_outputs") or []
                                                  if Path(p).exists()), None)
        if md is None:
            raise AccessDenied(f"場次 {meeting_id} 還沒有逐字稿（會後處理未完成）")
        return md.read_text(encoding="utf-8")

    def get_slides(self, meeting_id: str) -> list[dict]:
        s = self._session(meeting_id)
        path = s.folder / "slides" / "slides.json"
        if not path.exists():
            return []
        return [{"index": d["index"], "t": d["t"], "ocr_text": d.get("text", "")}
                for d in json.loads(path.read_text(encoding="utf-8"))]

    # ---- 寫 ----
    def save_summary(self, meeting_id: str, markdown: str, author: str = "AI 助理") -> str:
        s = self._session(meeting_id)
        if not markdown.strip():
            raise ValueError("摘要內容是空的")
        transcript = self._transcript_md(s)
        base_dir = transcript.parent if transcript else Path(s.meta.get("output_dir") or self.settings.output.dir)
        started = datetime.fromisoformat(s.meta["started_at"])
        from .post.export import base_name

        path = unique_path(base_dir / f"{base_name(s.meta.get('title') or '會議', started)}_摘要.md")
        link = f"> 由 {author} 透過 Meeting Scribe MCP 產生" + (f"，請以 [逐字稿]({transcript.name}) 為準。"
                                                              if transcript else "。")
        body = "\n".join(["---", f"title: {s.meta.get('title')}（摘要）", f"date: {started:%Y-%m-%d %H:%M}",
                          f"summary_by: {author}", "tags: [meeting, summary]", "---", "", link, "",
                          markdown.strip(), ""])
        path.write_text(body, encoding="utf-8")
        s.update(outputs=[str(p) for p in self._outputs(s)] + [str(path)])
        log.info("MCP 寫入摘要：%s", path)
        return str(path)

    def set_tags(self, meeting_id: str, tags: list[str]) -> list[str]:
        return set_tags(self._session(meeting_id), tags)

    def archive(self, meeting_id: str) -> list[str]:
        s = self._session(meeting_id)
        return [str(p) for p in archive_meeting(s, Path(self.settings.output.archive_dir), self.sessions_dir)]


def build_server(service: MeetingService):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    server = MCPServer(
        name="meeting-scribe",
        instructions=(
            "Meeting Scribe 的會議逐字稿。只有使用者在 App 內授權「允許 AI 助理存取」的場次能讀取內容或寫入；"
            "未授權時請告知使用者到 App 開啟，不要嘗試繞過。先用 list_meetings 找 meeting_id。"
            "逐字稿為台灣繁體中文；摘要請用繁體中文並保留時間戳。"
        ),
    )
    read = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
    write = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                            open_world_hint=False)

    def guard(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (AccessDenied, ValueError, FileNotFoundError) as e:
            raise ToolError(str(e)) from e

    @server.tool(annotations=read)
    def list_meetings(limit: int = 20, query: str = "") -> list[dict]:
        """列出最近的會議（最新在前）。未授權 AI 存取的場次只有標題、時間、狀態。query 可依標題或標籤篩選。"""
        return guard(service.list_meetings, limit, query)

    @server.tool(annotations=read)
    def get_transcript(meeting_id: str, format: str = "markdown", start_s: float | None = None,
                       end_s: float | None = None) -> str:
        """取得逐字稿。format="markdown"（含投影片與重點標記）或 "json"（逐段：講者、起訖秒數、文字）。
        可用 start_s / end_s（秒）只取一段時間（會回傳 json）。"""
        return guard(service.get_transcript, meeting_id, format, start_s, end_s)

    @server.tool(annotations=read)
    def get_slides(meeting_id: str) -> list[dict]:
        """取得投影片的出現時間與 OCR 文字（影像模組有開啟的場次才有）。"""
        return guard(service.get_slides, meeting_id)

    @server.tool(annotations=write)
    def save_summary(meeting_id: str, markdown: str, author: str = "AI 助理") -> str:
        """把摘要（Markdown）存成該場的「_摘要.md」，放在逐字稿旁；同名時加 _2，不覆蓋。回傳檔案路徑。"""
        return guard(service.save_summary, meeting_id, markdown, author)

    @server.tool(annotations=write)
    def set_tags(meeting_id: str, tags: list[str]) -> list[str]:
        """設定該場的標籤（取代原有標籤，最多 20 個）。"""
        return guard(service.set_tags, meeting_id, tags)

    @server.tool(annotations=write)
    def archive_meeting(meeting_id: str) -> list[str]:
        """把該場的逐字稿、摘要、投影片移到歸檔目錄 {年}/{月}/，並更新「會議索引.md」。不刪除、不覆蓋。"""
        return guard(service.archive, meeting_id)

    return server


def main() -> None:
    from .logging_setup import setup_logging

    setup_logging()
    log.info("MCP server 啟動（sessions_dir=%s）", get_settings().storage.sessions_dir)
    build_server(MeetingService(get_settings())).run("stdio")


if __name__ == "__main__":
    main()
