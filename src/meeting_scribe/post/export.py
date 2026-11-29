"""輸出逐字稿 md（與可選 srt）到使用者指定目錄。格式見規格 §5.2。"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..session import sanitize_filename, unique_path
from .merge import Utterance


@dataclass
class Slide:
    index: int
    t: float
    path: Path
    text: str = ""
    manual: bool = False  # 使用者手動擷取（📸）


@dataclass
class TranscriptDoc:
    title: str
    started: datetime
    duration: float
    utterances: list[Utterance]
    marks: list[float] = field(default_factory=list)
    slides: list[Slide] = field(default_factory=list)
    asr_model: str = ""
    live: bool = False  # True：由即時字幕產生的「即時版」


def fmt_ts(t: float) -> str:
    t = int(t)
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def fmt_srt_ts(t: float) -> str:
    ms = int(round(max(t, 0) * 1000))
    return f"{ms // 3_600_000:02d}:{ms % 3_600_000 // 60_000:02d}:{ms % 60_000 // 1000:02d},{ms % 1000:03d}"


def base_name(title: str, started: datetime) -> str:
    return f"{started:%Y-%m-%d_%H%M}_{sanitize_filename(title or '會議')}"


def render_md(doc: TranscriptDoc, slides_dir_name: str | None = None) -> str:
    speakers = list(dict.fromkeys(u.speaker for u in doc.utterances))
    lines = [
        "---",
        f"title: {doc.title}",
        f"date: {doc.started:%Y-%m-%d %H:%M}",
        f"duration: {fmt_ts(doc.duration)}",
        f"speakers: [{', '.join(speakers)}]",
        f"asr_model: {doc.asr_model}",
        f"tags: [meeting{', live-transcript' if doc.live else ''}]",
        "---",
        "",
        f"# {doc.title}",
        "",
    ]
    if doc.live:
        lines += ["> 即時版逐字稿：由會議中的即時字幕產生，未經會後精修與說話者分離。", ""]

    # 依時間排序：投影片（排在同時間的發言之前）、發言、重點標記
    items: list[tuple[float, int, object]] = [(s.t, 0, s) for s in doc.slides]
    items += [(u.start, 1, u) for u in doc.utterances]
    items += [(t, 2, t) for t in doc.marks]
    for _, kind, obj in sorted(items, key=lambda x: (x[0], x[1])):
        if kind == 0:
            s: Slide = obj
            label = f"📸 手動擷取 {s.index}" if s.manual else f"📊 投影片 {s.index}"
            lines.append(f"## [{fmt_ts(s.t)}] {label}")
            if slides_dir_name:
                lines.append(f"![{label[2:]}]({slides_dir_name}/slide_{s.index:03d}.png)")
            if s.text.strip():
                lines.append("")
                lines += [f"> {ln}" for ln in ("OCR：" + s.text.strip()).splitlines()]
            lines.append("")
        elif kind == 1:
            u: Utterance = obj
            # 行尾兩個空白 = Markdown 硬換行，讓講者與內容在任何檢視器都分兩行
            lines += [f"**{u.speaker}** `{fmt_ts(u.start)}`  ", u.text, ""]
        else:
            lines += [f"⭐ `{fmt_ts(obj)}` 重點標記", ""]
    return "\n".join(lines).rstrip() + "\n"


def render_srt(utts: list[Utterance]) -> str:
    blocks = []
    for i, u in enumerate(sorted(utts, key=lambda u: u.start), 1):
        blocks.append(f"{i}\n{fmt_srt_ts(u.start)} --> {fmt_srt_ts(max(u.end, u.start + 0.5))}\n{u.speaker}：{u.text}\n")
    return "\n".join(blocks)


def export(doc: TranscriptDoc, out_dir: Path, *, export_srt: bool = False) -> list[Path]:
    """寫入輸出目錄，同名不覆蓋（加 _2、_3）。回傳寫出的檔案。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    base = base_name(doc.title, doc.started)
    suffix = "_逐字稿(即時版)" if doc.live else "_逐字稿"
    md_path = unique_path(out_dir / f"{base}{suffix}.md")
    written: list[Path] = []

    slides_dir_name = None
    if doc.slides:
        slides_dir = unique_path(out_dir / f"{base}_slides")
        slides_dir.mkdir(parents=True)
        for s in doc.slides:
            shutil.copy2(s.path, slides_dir / f"slide_{s.index:03d}.png")
        slides_dir_name = slides_dir.name
        written.append(slides_dir)

    md_path.write_text(render_md(doc, slides_dir_name), encoding="utf-8")
    written.insert(0, md_path)
    if export_srt:
        srt_path = unique_path(md_path.with_suffix(".srt"))
        srt_path.write_text(render_srt(doc.utterances), encoding="utf-8")
        written.append(srt_path)
    return written
