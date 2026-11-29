"""異常中斷的復原：找出未完成的 session、修復 WAV 標頭、從 live_transcript.jsonl 產出即時版 md。"""
from __future__ import annotations

import json
import logging
import struct
from datetime import datetime
from pathlib import Path

from ..session import Session
from .export import TranscriptDoc, export
from .merge import ME, Utterance, merge, system_label

log = logging.getLogger(__name__)

# 錄製中當機 → recording；停止後、精修開始前關閉 → recorded；精修中當機 → postprocessing；精修失敗 → post_failed
INCOMPLETE = {"recording", "recorded", "postprocessing", "post_failed"}


def find_incomplete(sessions_dir: Path) -> list[Session]:
    out = []
    if not Path(sessions_dir).is_dir():
        return out
    for meta in sorted(Path(sessions_dir).glob("*/meta.json")):
        try:
            s = Session.load(meta.parent)
        except (OSError, json.JSONDecodeError):
            log.warning("無法讀取 %s", meta)
            continue
        if s.meta.get("status") in INCOMPLETE and not s.meta.get("recovery_dismissed"):
            out.append(s)
    return out


def repair_wav(path: Path) -> bool:
    """當機時 WAV 標頭的 RIFF / data 長度沒寫回；依實際檔案大小修正。回傳是否有修改。"""
    if not path.exists():
        return False
    size = path.stat().st_size
    with open(path, "r+b") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError(f"{path.name} 不是 WAV 檔")
        changed = False
        pos = 12
        while pos + 8 <= size:
            f.seek(pos)
            cid, clen = struct.unpack("<4sI", f.read(8))
            if cid == b"data":
                real = size - pos - 8
                real -= real % 2  # 對齊 16-bit 樣本
                if clen != real:
                    f.seek(pos + 4)
                    f.write(struct.pack("<I", real))
                    changed = True
                break
            pos += 8 + clen + (clen & 1)
        else:
            raise ValueError(f"{path.name} 找不到 data chunk")
        if struct.unpack("<I", head[4:8])[0] != size - 8:
            f.seek(4)
            f.write(struct.pack("<I", size - 8))
            changed = True
    if changed:
        log.info("已修復 WAV 標頭：%s", path)
    return changed


def has_audio(session: Session) -> bool:
    return session.audio_system.exists()


def prepare_recovery(session: Session) -> None:
    """錄製中當機的 session：修 WAV、補上 duration。"""
    if session.meta.get("status") != "recording":
        return
    for p in (session.audio_system, session.audio_mic):
        try:
            repair_wav(p)
        except (OSError, ValueError) as e:
            log.warning("WAV 修復失敗 %s：%s", p, e)
    duration = session.meta.get("duration")
    if not duration and session.audio_system.exists():
        import soundfile as sf

        duration = sf.info(str(session.audio_system)).duration
    if not duration:
        finals, _ = read_live(session)
        duration = max((f["t1"] for f in finals), default=0)
    session.update(status="interrupted" if not has_audio(session) else "recorded", duration=duration,
                   interrupted=True)


def read_live(session: Session) -> tuple[list[dict], list[float]]:
    finals, marks = [], []
    path = session.live_transcript
    if not path.exists():
        return finals, marks
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue  # 當機時最後一行可能寫一半
        if obj.get("type") == "final":
            finals.append(obj)
        elif obj.get("type") == "retract":  # 即時回音去重撤回的句子
            finals = [f for f in finals if f.get("id") != obj.get("id")]
        elif obj.get("type") == "mark":
            marks.append(obj["t"])
    return finals, marks


def export_live(session: Session, out_dir: Path | None = None) -> list[Path]:
    """從即時字幕產出「即時版」逐字稿 md。"""
    finals, marks = read_live(session)
    meta = session.meta
    other = system_label(meta)
    utts = merge([Utterance(ME if f["channel"] == "mic" else other, f["channel"], f["t0"], f["t1"], f["text"])
                  for f in finals])
    doc = TranscriptDoc(
        title=meta.get("title") or "會議",
        started=datetime.fromisoformat(meta["started_at"]),
        duration=float(meta.get("duration") or max((f["t1"] for f in finals), default=0)),
        utterances=utts, marks=marks or list(meta.get("marks") or []),
        asr_model=(meta.get("asr") or {}).get("realtime_model", ""), live=True,
    )
    outputs = export(doc, Path(out_dir or meta.get("output_dir") or "."))
    session.update(live_outputs=[str(p) for p in outputs])
    return outputs
