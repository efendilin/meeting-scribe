"""會後重新辨識：整段音訊、word timestamps、beam 5、vad_filter。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

from ..asr.base import ASREngine, Segment, Word
from ..asr.filters import HallucinationFilter
from ..asr.textnorm import normalize, to_traditional
from ..capture.resample import resample_file_audio


def load_audio_16k(path: Path) -> np.ndarray:
    audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return resample_file_audio(audio, sr)


def retranscribe(engine: ASREngine, audio: np.ndarray, *, prompt: str | None, blacklist: list[str],
                 progress: Callable[[float], None] | None = None) -> list[Segment]:
    segs = engine.transcribe(audio, prompt=prompt, word_timestamps=True, beam_size=5, vad_filter=True,
                             progress=progress)
    for s in segs:
        s.text = normalize(s.text)
        for w in s.words:
            w.word = to_traditional(w.word)
    return HallucinationFilter(blacklist).filter(segs)


def save_segments(path: Path, segs: list[Segment]) -> None:
    path.write_text(json.dumps([s.to_dict() for s in segs], ensure_ascii=False), encoding="utf-8")


def load_segments(path: Path) -> list[Segment]:
    out = []
    for d in json.loads(path.read_text(encoding="utf-8")):
        words = [Word(**w) for w in d.pop("words", [])]
        out.append(Segment(**d, words=words))
    return out
