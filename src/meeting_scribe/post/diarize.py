"""pyannote 說話者分離（只跑 system 聲道），以及把講者對應到 word。"""
from __future__ import annotations

import bisect
import logging
from dataclasses import dataclass

import numpy as np

from .. import gpu
from ..asr.base import SAMPLE_RATE

log = logging.getLogger(__name__)


@dataclass
class Turn:
    start: float
    end: float
    speaker: str


class DiarizationUnavailable(RuntimeError):
    """沒有 token、模型未授權等「可略過」的狀況。"""


def diarize(audio: np.ndarray, *, model: str, token: str, device: str = "cuda") -> list[Turn]:
    if not token:
        raise DiarizationUnavailable("找不到 HF token（hftoken.txt 或 diarization.hf_token），略過說話者分離")
    import torch
    from pyannote.audio import Pipeline

    gpu.check_vram(2500, "pyannote")
    try:
        pipe = Pipeline.from_pretrained(model, token=token)
    except Exception as e:  # noqa: BLE001
        raise DiarizationUnavailable(
            f"無法載入 {model}：{e}。請確認 HF token 正確，且已在 huggingface.co 接受該模型的使用條款") from e
    if pipe is None:
        raise DiarizationUnavailable(f"無法載入 {model}（可能尚未在 huggingface.co 接受使用條款）")
    if device == "cuda" and torch.cuda.is_available():
        pipe.to(torch.device("cuda"))
    try:
        out = pipe({"waveform": torch.from_numpy(np.ascontiguousarray(audio, np.float32))[None],
                    "sample_rate": SAMPLE_RATE})
    finally:
        del pipe
        gpu.release()
    # pyannote 4.x 回傳 DiarizeOutput；exclusive 版本保證同時間只有一位講者，較好對應 word
    # 不能用 or 串接：沒有語音時 Annotation 是空的（len 0 → falsy），會誤落到 DiarizeOutput 本身
    ann = out
    for attr in ("exclusive_speaker_diarization", "speaker_diarization"):
        if getattr(out, attr, None) is not None:
            ann = getattr(out, attr)
            break
    return [Turn(float(seg.start), float(seg.end), str(spk)) for seg, _, spk in ann.itertracks(yield_label=True)]


def speaker_at(turns: list[Turn], start: float, end: float, max_gap: float = 1.0) -> str | None:
    """與 [start, end] 重疊最多的講者；沒有重疊時取 max_gap 內最近的。turns 需依 start 排序。"""
    best, best_ov = None, 0.0
    # 只看起點在 end 之前的最後 50 段（turn 不會長到跨越 50 段以上）
    i = bisect.bisect_right(turns, end, key=lambda t: t.start)
    for t in turns[max(0, i - 50):i]:
        ov = min(end, t.end) - max(start, t.start)
        if ov > best_ov:
            best, best_ov = t.speaker, ov
    if best is not None:
        return best
    mid = (start + end) / 2
    near = min(turns, key=lambda t: min(abs(mid - t.start), abs(mid - t.end)), default=None)
    if near and min(abs(mid - near.start), abs(mid - near.end)) <= max_gap:
        return near.speaker
    return None


def speaker_names(order: list[str]) -> dict[str, str]:
    """依首次出現順序命名為 講者A、講者B…（超過 26 位改用數字）。"""
    names = {}
    for i, spk in enumerate(dict.fromkeys(order)):
        names[spk] = f"講者{chr(ord('A') + i)}" if i < 26 else f"講者{i + 1}"
    return names
