import asyncio
import json
from datetime import datetime

import pytest

from meeting_scribe.archive import set_agent_access
from meeting_scribe.config import Settings
from meeting_scribe.mcp_server import AccessDenied, MeetingService, build_server
from meeting_scribe.session import Session


@pytest.fixture
def env(tmp_path):
    st = Settings()
    st.storage.sessions_dir = tmp_path / "sessions"
    st.output.dir = tmp_path / "out"
    st.output.archive_dir = tmp_path / "歸檔"
    out = tmp_path / "out"
    out.mkdir()

    def make(title, allowed, status="done"):
        s = Session.create(st.storage.sessions_dir, title, started=datetime(2026, 10, 24, 14, 0), output_dir=str(out))
        md = out / f"2026-10-24_1400_{title}_逐字稿.md"
        md.write_text(f"# {title}\n\n**講者A** `00:00:01`  \n機密內容\n", encoding="utf-8")
        (s.folder / "transcript.json").write_text(json.dumps({"utterances": [
            {"speaker": "講者A", "channel": "system", "start": 1.0, "end": 3.0, "text": "機密內容"},
            {"speaker": "我", "channel": "mic", "start": 70.0, "end": 72.0, "text": "後面的話"},
        ]}, ensure_ascii=False), encoding="utf-8")
        s.update(status=status, duration=80, outputs=[str(md)])
        if allowed:
            set_agent_access(s, True)
        return s

    return st, make


def test_list_hides_details_of_unauthorized(env):
    st, make = env
    a = make("可讀", True)
    b = make("不可讀", False)
    items = {i["meeting_id"]: i for i in MeetingService(st).list_meetings()}
    assert items[a.id]["agent_access"] and items[a.id]["has_transcript"]
    assert items[b.id] == {"meeting_id": b.id, "title": "不可讀", "started_at": b.meta["started_at"],
                           "duration_s": 80, "status": "done", "agent_access": False}


def test_hidden_meetings_not_listed(env):
    from meeting_scribe.archive import set_hidden

    st, make = env
    a = make("看得到", True)
    b = make("隱藏的", True)
    set_hidden(b, True)
    assert [i["meeting_id"] for i in MeetingService(st).list_meetings()] == [a.id]


def test_no_delete_tool_exposed(env):
    st, _ = env
    names = {t.name for t in asyncio.run(build_server(MeetingService(st)).list_tools())}
    assert not any("delete" in n or "remove" in n or "hide" in n for n in names)


def test_unauthorized_content_and_writes_denied(env):
    st, make = env
    s = make("不可讀", False)
    svc = MeetingService(st)
    for call in (lambda: svc.get_transcript(s.id), lambda: svc.get_slides(s.id),
                 lambda: svc.save_summary(s.id, "x"), lambda: svc.set_tags(s.id, ["a"]), lambda: svc.archive(s.id)):
        with pytest.raises(AccessDenied, match="未授權"):
            call()


def test_recording_session_not_exposed(env):
    st, make = env
    s = make("錄音中", True, status="recording")
    with pytest.raises(AccessDenied, match="尚未結束"):
        MeetingService(st).get_transcript(s.id)


def test_transcript_formats_and_range(env):
    st, make = env
    s = make("可讀", True)
    svc = MeetingService(st)
    assert "機密內容" in svc.get_transcript(s.id)
    part = json.loads(svc.get_transcript(s.id, start_s=60))
    assert [u["text"] for u in part["utterances"]] == ["後面的話"]


def test_save_summary_tags_archive(env):
    st, make = env
    s = make("可讀", True)
    svc = MeetingService(st)
    path = svc.save_summary(s.id, "## 會議主旨\n測試", author="Claude")
    assert path.endswith("2026-10-24_1400_可讀_摘要.md")
    text = open(path, encoding="utf-8").read()
    assert "summary_by: Claude" in text and "[逐字稿](2026-10-24_1400_可讀_逐字稿.md)" in text
    assert svc.save_summary(s.id, "第二版").endswith("_摘要_2.md")  # 不覆蓋
    assert svc.set_tags(s.id, ["專案A"]) == ["專案A"]
    moved = svc.archive(s.id)
    assert all("歸檔" in p for p in moved) and len(moved) == 3


def test_path_traversal_rejected(env):
    st, _ = env
    with pytest.raises(AccessDenied):
        MeetingService(st).get_transcript("../../Windows")


def test_mcp_tools_registered_and_denial_is_tool_error(env):
    st, make = env
    s = make("不可讀", False)
    server = build_server(MeetingService(st))

    from mcp.server.mcpserver.exceptions import ToolError

    async def go():
        tools = {t.name for t in await server.list_tools()}
        listed = await server.call_tool("list_meetings", {})
        # in-process 呼叫時 ToolError 直接拋出；經 MCP 協定時會轉成 isError 結果給客戶端
        with pytest.raises(ToolError, match="未授權"):
            await server.call_tool("get_transcript", {"meeting_id": s.id})
        return tools, listed

    tools, listed = asyncio.run(go())
    assert tools == {"list_meetings", "get_transcript", "get_slides", "save_summary", "set_tags", "archive_meeting"}
    assert not listed.is_error
