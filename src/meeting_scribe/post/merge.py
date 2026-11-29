"""合併雙聲道：mic 一律「我」，system 依 diarization 切成講者A/B…；同講者間隔 < 1.5 秒合併。"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from ..asr.base import Segment
from ..asr.echo import is_echo
from .diarize import Turn, speaker_at, speaker_names

ME = "我"
OTHER = "對方"
SINGLE = "講者"  # 單一講者模式未填名稱時
_ASCII_END = re.compile(r"[A-Za-z0-9]$")
_ASCII_START = re.compile(r"^[A-Za-z0-9]")


@dataclass
class Utterance:
    speaker: str
    channel: str
    start: float
    end: float
    text: str

    def to_dict(self) -> dict:
        return asdict(self)


def join_text(a: str, b: str) -> str:
    a, b = a.rstrip(), b.lstrip()
    if a and b and _ASCII_END.search(a) and _ASCII_START.search(b):
        return f"{a} {b}"
    return a + b


def split_system(segments: list[Segment], turns: list[Turn] | None, other: str = OTHER) -> list[Utterance]:
    """system 聲道：有 diarization 時以 word 為單位指派講者，講者改變處切開；
    沒有時一律標為 other（「對方」，或單一講者模式的講者名稱）。"""
    if not turns:
        return [Utterance(other, "system", s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]
    turns = sorted(turns, key=lambda t: t.start)
    raw: list[list] = []  # [原始講者, start, end, text]；只在同一個 segment 內合併，跨句交給 merge()
    for s in segments:
        units = [(w.start, w.end, w.word) for w in s.words] or [(s.start, s.end, s.text)]
        fallback = speaker_at(turns, s.start, s.end, max_gap=5) or "?"
        group: list | None = None
        for start, end, text in units:
            spk = speaker_at(turns, start, end) or (group[0] if group else fallback)
            if group and group[0] == spk:
                group[2], group[3] = end, group[3] + text
            else:
                group = [spk, start, end, text]
                raw.append(group)
    names = speaker_names([r[0] for r in raw if r[0] != "?"])
    return [Utterance(names.get(spk, other), "system", st, en, tx.strip()) for spk, st, en, tx in raw if tx.strip()]


def system_label(meta: dict) -> str:
    """對方聲道沒有分離時使用的標籤：單一講者模式用講者名稱，否則「對方」。"""
    if meta.get("speaker_mode") == "single":
        return meta.get("speaker_name") or SINGLE
    return OTHER


def drop_echo(mic: list[Segment], system: list[Segment], *, window: float = 2.0,
              threshold: float = 0.7) -> tuple[list[Segment], int]:
    """會後精修的回音去重（規則見 asr.echo）：mic 片段與 ±window 秒內 system 文字相符就丟棄。"""
    sys_sorted = sorted(system, key=lambda s: s.start)
    kept, dropped = [], 0
    for m in mic:
        near = "".join(s.text for s in sys_sorted if s.end >= m.start - window and s.start <= m.end + window)
        if is_echo(m.text, near, threshold):
            dropped += 1
        else:
            kept.append(m)
    return kept, dropped


def mic_utterances(segments: list[Segment]) -> list[Utterance]:
    return [Utterance(ME, "mic", s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]


def merge(utts: list[Utterance], gap: float = 1.5, max_span: float = 60.0) -> list[Utterance]:
    """同講者、間隔 < gap 秒的相鄰片段合併；單段最長 max_span 秒，避免長獨白變成一整塊難讀。"""
    out: list[Utterance] = []
    for u in sorted(utts, key=lambda u: u.start):
        if (out and out[-1].speaker == u.speaker and u.start - out[-1].end < gap
                and u.end - out[-1].start <= max_span):
            p = out[-1]
            out[-1] = Utterance(p.speaker, p.channel, p.start, max(p.end, u.end), join_text(p.text, u.text))
        else:
            out.append(Utterance(u.speaker, u.channel, u.start, u.end, u.text))
    return out
