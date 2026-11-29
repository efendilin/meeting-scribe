import pytest

from meeting_scribe.post.merge import Utterance
from meeting_scribe.post.summarize import (
    OllamaClient, SummaryInput, build_lines, chunk_lines, summarize, transcript_slides,
)


class FakeChat:
    model = "fake-llm"

    def __init__(self):
        self.calls = []

    def chat(self, prompt, *, keep_alive="5m"):
        self.calls.append((prompt, keep_alive))
        return "## 會議主旨\n讨论第三季营收"  # 故意簡體，應被轉繁體


def inp(n=3, text="我們來看第三季的 KPI"):
    return SummaryInput("週會", [Utterance("講者A", "system", i * 10.0, i * 10 + 5, f"{text}{i}") for i in range(n)],
                        slides=[(0.0, 1, "第三季營運報告")], marks=[12.0])


def test_build_lines_order_and_markers():
    lines = build_lines(inp())
    assert lines[0] == "[00:00:00] 〔投影片 1：第三季營運報告〕"
    assert lines[1].startswith("[00:00:00] 講者A：")
    assert "[00:00:12] ⭐ 使用者在此標記重點" in lines


def test_chunk_lines_respects_limit():
    lines = [f"[00:00:{i:02d}] 講者A：" + "字" * 90 for i in range(20)]
    chunks = chunk_lines(lines, 1000)
    assert len(chunks) > 1 and all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks).splitlines() == lines


def test_single_pass_and_map_reduce():
    c = FakeChat()
    out = summarize(inp(), c, max_chars=6000)
    assert len(c.calls) == 1 and c.calls[0][1] == 0  # 一次完成並卸載模型
    assert out == "## 會議主旨\n討論第三季營收"
    c2 = FakeChat()
    summarize(inp(n=40, text="很長的討論內容" * 10), c2, max_chars=1500)
    assert len(c2.calls) > 2
    assert all(k != 0 for _, k in c2.calls[:-1]) and c2.calls[-1][1] == 0
    assert "### 第 1 段" in c2.calls[-1][0]


def test_ollama_client_is_localhost_only():
    OllamaClient("http://localhost:11434", "m")
    OllamaClient("http://127.0.0.1:11434", "m")
    with pytest.raises(ValueError):
        OllamaClient("http://192.168.1.10:11434", "m")
    with pytest.raises(ValueError):
        OllamaClient("https://api.example.com", "m")


def test_transcript_slides_uses_first_meaningful_line():
    from meeting_scribe.post.export import Slide

    s = transcript_slides([Slide(2, 7.3, None, "SlideShowTest\n產品路線圖\n·iPhone15"), Slide(3, 9.0, None, "")])
    assert s == [(7.3, 2, "SlideShowTest"), (9.0, 3, "（無文字）")]
