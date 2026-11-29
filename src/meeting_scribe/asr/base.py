"""ASR 引擎介面與共用資料結構。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

SAMPLE_RATE = 16000


@dataclass
class Word:
    start: float
    end: float
    word: str
    probability: float = 1.0


@dataclass
class Segment:
    start: float
    end: float
    text: str
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    compression_ratio: float | None = None
    words: list[Word] = field(default_factory=list)

    def shifted(self, offset: float) -> "Segment":
        return Segment(
            self.start + offset, self.end + offset, self.text, self.avg_logprob, self.no_speech_prob,
            self.compression_ratio, [Word(w.start + offset, w.end + offset, w.word, w.probability) for w in self.words],
        )

    def to_dict(self) -> dict:
        return asdict(self)


class ASREngine(Protocol):
    name: str

    def load(self) -> None: ...

    def unload(self) -> None: ...

    def transcribe(self, audio: np.ndarray, *, prompt: str | None, word_timestamps: bool = False,
                   beam_size: int = 5, vad_filter: bool = False,
                   progress: Callable[[float], None] | None = None) -> list[Segment]:
        """progress(已處理到的秒數)：長音檔會後精修時回報進度，可不支援。"""
        ...


# 模型名稱 → (faster-whisper 名稱或本機 CT2 目錄名, HF repo id)
MODELS: dict[str, tuple[str, str]] = {
    "large-v3-turbo": ("large-v3-turbo", "openai/whisper-large-v3-turbo"),
    "large-v3": ("large-v3", "openai/whisper-large-v3"),
    "breeze-asr-25": ("breeze-asr-25-ct2", "MediaTek-Research/Breeze-ASR-25"),
    "tiny": ("tiny", "openai/whisper-tiny"),
}


def ct2_model_ref(name: str, model_dir: Path) -> str:
    """回傳 faster-whisper 可接受的模型參照：本機轉換好的目錄或官方名稱。"""
    ct2_name, _ = MODELS.get(name, (name, name))
    local = model_dir / ct2_name
    if local.is_dir() and (local / "model.bin").exists():
        return str(local)
    if name == "breeze-asr-25":
        raise FileNotFoundError(
            f"找不到 {local}；breeze-asr-25 需先執行 `uv run python scripts/convert_model.py breeze-asr-25` 轉為 CTranslate2"
        )
    return ct2_name


def hf_model_id(name: str) -> str:
    return MODELS.get(name, (name, name))[1]


def create_engine(backend: str, model: str, *, model_dir: Path, language: str = "zh",
                  compute_type: str = "int8_float16", device: str = "cuda") -> ASREngine:
    if backend == "faster_whisper":
        from .faster_whisper_engine import FasterWhisperEngine

        return FasterWhisperEngine(model, model_dir=model_dir, language=language, compute_type=compute_type, device=device)
    if backend == "hf_whisper":
        from .hf_whisper_engine import HFWhisperEngine

        return HFWhisperEngine(model, model_dir=model_dir, language=language, device=device)
    raise ValueError(f"未知的 ASR backend：{backend}")


def engine_from_settings(settings, model: str | None = None) -> ASREngine:
    a = settings.asr
    return create_engine(a.backend, model or a.realtime_model, model_dir=a.model_dir, language=a.language,
                         compute_type=a.compute_type, device=a.device)
