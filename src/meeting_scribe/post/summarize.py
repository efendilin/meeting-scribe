"""會後摘要（可選，預設關閉）：本機 Ollama，長逐字稿分段摘要再彙整。

- 只連 localhost（規格 §1.4）；設定成其他主機一律拒絕
- 提示詞在 prompts/summary_map.md（分段）與 prompts/summary.md（彙整），可自行修改
- 輸入附投影片標題與 ⭐ 標記；輸出經 OpenCC 轉台灣繁體
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import urlparse

from ..asr.textnorm import to_traditional
from ..config import PROJECT_ROOT
from .export import fmt_ts
from .merge import Utterance

log = logging.getLogger(__name__)

PROMPTS_DIR = PROJECT_ROOT / "prompts"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


class SummaryUnavailable(RuntimeError):
    """Ollama 沒啟動、模型未下載等「可略過」的狀況。"""


class ChatClient(Protocol):
    def chat(self, prompt: str, *, keep_alive: str | int = "5m") -> str: ...


class OllamaClient:
    def __init__(self, url: str, model: str, *, num_ctx: int = 16384, timeout: float = 600) -> None:
        host = urlparse(url).hostname or ""
        if host not in _LOCAL_HOSTS:
            raise ValueError(f"摘要只允許連本機 Ollama（localhost），拒絕連線到 {host}")
        self.url = url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.timeout = timeout
        self._think_supported = True

    def check(self) -> None:
        import httpx

        try:
            tags = httpx.get(f"{self.url}/api/tags", timeout=5).json()
        except Exception as e:  # noqa: BLE001
            raise SummaryUnavailable(f"連不到 Ollama（{self.url}），請確認 Ollama 已啟動") from e
        names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
        if self.model not in names and f"{self.model}:latest" not in names:
            raise SummaryUnavailable(f"Ollama 沒有模型 {self.model}，請先執行：ollama pull {self.model}")

    def chat(self, prompt: str, *, keep_alive: str | int = "5m") -> str:
        import httpx

        body = {
            "model": self.model, "stream": False, "keep_alive": keep_alive,
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": 0.3, "num_ctx": self.num_ctx},
        }
        if self._think_supported:
            body["think"] = False  # qwen3 系列預設會先輸出思考過程，關掉加快速度
        r = httpx.post(f"{self.url}/api/chat", json=body, timeout=self.timeout)
        if r.status_code == 400 and "think" in r.text and self._think_supported:
            self._think_supported = False  # 模型不支援 think 參數 → 不帶參數重試
            return self.chat(prompt, keep_alive=keep_alive)
        r.raise_for_status()
        return _THINK.sub("", r.json()["message"]["content"]).strip()


@dataclass
class SummaryInput:
    title: str
    utterances: list[Utterance]
    slides: list[tuple[float, int, str]]  # (t, index, 標題)
    marks: list[float]


def build_lines(inp: SummaryInput) -> list[str]:
    items: list[tuple[float, int, str]] = [(t, 0, f"[{fmt_ts(t)}] 〔投影片 {i}：{title}〕") for t, i, title in inp.slides]
    items += [(u.start, 1, f"[{fmt_ts(u.start)}] {u.speaker}：{u.text}") for u in inp.utterances]
    items += [(t, 2, f"[{fmt_ts(t)}] ⭐ 使用者在此標記重點") for t in inp.marks]
    return [line for _, _, line in sorted(items, key=lambda x: (x[0], x[1]))]


def chunk_lines(lines: list[str], max_chars: int) -> list[str]:
    """依行（發言邊界）切塊，每塊不超過 max_chars（單行過長時自成一塊）。"""
    chunks, cur, size = [], [], 0
    for line in lines:
        if cur and size + len(line) + 1 > max_chars:
            chunks.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def summarize(inp: SummaryInput, client: ChatClient, *, max_chars: int = 6000,
              progress: Callable[[float], None] | None = None) -> str:
    lines = build_lines(inp)
    if not lines:
        raise SummaryUnavailable("逐字稿是空的，沒有可摘要的內容")
    chunks = chunk_lines(lines, max_chars)
    total = len(chunks) + (1 if len(chunks) > 1 else 0)
    final_tpl = load_prompt("summary.md")
    if len(chunks) == 1:
        out = client.chat(final_tpl.format(title=inp.title, content=chunks[0]), keep_alive=0)
    else:
        map_tpl = load_prompt("summary_map.md")
        notes = []
        for i, c in enumerate(chunks, 1):
            notes.append(f"### 第 {i} 段\n" + client.chat(map_tpl.format(title=inp.title, part=i, parts=len(chunks),
                                                                           content=c)))
            if progress:
                progress(i / total)
        # 最後一次呼叫完立即卸載模型，讓下一場錄音的即時辨識有 VRAM
        out = client.chat(final_tpl.format(title=inp.title, content="\n\n".join(notes)), keep_alive=0)
    if progress:
        progress(1.0)
    return to_traditional(out)


def render_summary_md(title: str, date: str, model: str, transcript_name: str, body: str) -> str:
    return "\n".join([
        "---", f"title: {title}（摘要）", f"date: {date}", f"summary_model: {model}", "tags: [meeting, summary]", "---",
        "", f"# {title}：摘要", "", f"> 由本機 LLM（{model}）根據逐字稿自動產生，請以 [逐字稿]({_md_link(transcript_name)}) 為準。",
        "", body.strip(), "",
    ])


def _md_link(name: str) -> str:
    return name.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def transcript_slides(slides: list, max_title: int = 40) -> list[tuple[float, int, str]]:
    """投影片只取 OCR 第一個有意義的行當標題（整段 OCR 錯字較多，容易被寫進摘要）。"""
    out = []
    for s in slides:
        lines = [ln.strip() for ln in (s.text or "").splitlines() if len(ln.strip()) >= 2]
        out.append((s.t, s.index, (lines[0] if lines else "（無文字）")[:max_title]))
    return out


def summary_path(transcript_md: Path) -> Path:
    from ..session import unique_path

    name = transcript_md.name.replace("_逐字稿", "_摘要", 1)
    if name == transcript_md.name:
        name = transcript_md.stem + "_摘要.md"
    return unique_path(transcript_md.with_name(name))
