"""faster-whisper（CTranslate2）後端。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

import numpy as np

from .. import gpu
from .base import Segment, Word, ct2_model_ref

log = logging.getLogger(__name__)

# 粗估 int8_float16 VRAM 需求（MB）
_VRAM_MB = {"large-v3-turbo": 2500, "large-v3": 3500, "breeze-asr-25": 3500, "tiny": 300}


class FasterWhisperEngine:
    def __init__(self, model: str, *, model_dir: Path, language: str = "zh", compute_type: str = "int8_float16",
                 device: str = "cuda") -> None:
        self.name = model
        self.model_dir = Path(model_dir)
        self.language = language
        self.compute_type = compute_type if device == "cuda" else "int8"
        self.device = device
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        gpu.setup_cuda_dlls()
        from faster_whisper import WhisperModel

        ref = ct2_model_ref(self.name, self.model_dir)
        if self.device == "cuda":
            gpu.check_vram(_VRAM_MB.get(self.name, 3000), self.name)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        log.info("載入 faster-whisper 模型 %s（%s, %s）", ref, self.device, self.compute_type)
        try:
            self._model = WhisperModel(ref, device=self.device, compute_type=self.compute_type,
                                       download_root=str(self.model_dir))
        except Exception as e:
            raise RuntimeError(
                f"faster-whisper 無法以 {self.device} 載入 {self.name}：{e}。"
                "若是 CUDA/cuDNN 問題，可改設 asr.backend: hf_whisper"
            ) from e

    def unload(self) -> None:
        self._model = None
        gpu.release()

    def transcribe(self, audio: np.ndarray, *, prompt: str | None, word_timestamps: bool = False,
                   beam_size: int = 5, vad_filter: bool = False,
                   progress: Callable[[float], None] | None = None) -> list[Segment]:
        if self._model is None:
            self.load()
        segments, _info = self._model.transcribe(
            audio.astype(np.float32, copy=False),
            language=self.language,
            task="transcribe",
            beam_size=beam_size,
            initial_prompt=prompt or None,
            word_timestamps=word_timestamps,
            vad_filter=vad_filter,
            condition_on_previous_text=False,
        )
        out = []
        for s in segments:
            words = [Word(w.start, w.end, w.word, w.probability) for w in (s.words or [])]
            out.append(Segment(s.start, s.end, s.text, s.avg_logprob, s.no_speech_prob, s.compression_ratio, words))
            if progress:
                progress(s.end)
        return out
