"""Hugging Face transformers Whisper 後端（PyTorch cu128），CTranslate2 無法用 CUDA 時的備援。

注意：transformers pipeline 不提供 avg_logprob / no_speech_prob，幻覺過濾只能靠黑名單與重複偵測。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

import numpy as np

from .. import gpu
from .base import SAMPLE_RATE, Segment, Word, hf_model_id

log = logging.getLogger(__name__)


class HFWhisperEngine:
    def __init__(self, model: str, *, model_dir: Path, language: str = "zh", device: str = "cuda") -> None:
        self.name = model
        self.model_dir = Path(model_dir)
        self.language = language
        self.device = device
        self._pipe = None

    def load(self) -> None:
        if self._pipe is not None:
            return
        import torch
        from transformers import pipeline

        if self.device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("PyTorch 偵測不到 CUDA，請確認安裝的是 cu128 版本 torch")
        gpu.check_vram(4000, self.name)
        repo = hf_model_id(self.name)
        log.info("載入 transformers Whisper 模型 %s（%s）", repo, self.device)
        self._pipe = pipeline(
            "automatic-speech-recognition",
            model=repo,
            torch_dtype=torch.float16 if self.device == "cuda" else torch.float32,
            device=self.device,
            model_kwargs={"cache_dir": str(self.model_dir / "hf")},
        )

    def unload(self) -> None:
        self._pipe = None
        gpu.release()

    def transcribe(self, audio: np.ndarray, *, prompt: str | None, word_timestamps: bool = False,
                   beam_size: int = 5, vad_filter: bool = False,
                   progress: Callable[[float], None] | None = None) -> list[Segment]:
        if self._pipe is None:
            self.load()
        generate_kwargs: dict = {"language": self.language, "task": "transcribe", "num_beams": beam_size}
        if prompt:
            ids = self._pipe.tokenizer.get_prompt_ids(prompt, return_tensors="pt").to(self._pipe.device)
            generate_kwargs["prompt_ids"] = ids
        result = self._pipe(
            {"raw": audio.astype(np.float32, copy=False), "sampling_rate": SAMPLE_RATE},
            return_timestamps="word" if word_timestamps else True,
            chunk_length_s=30,
            generate_kwargs=generate_kwargs,
        )
        duration = len(audio) / SAMPLE_RATE
        chunks = result.get("chunks") or [{"timestamp": (0.0, duration), "text": result.get("text", "")}]
        if word_timestamps:
            # word 級輸出：整段合成一個 Segment，words 保留細節
            words = [Word(c["timestamp"][0] or 0.0, c["timestamp"][1] or duration, c["text"]) for c in chunks]
            if not words:
                return []
            return [Segment(words[0].start, words[-1].end, "".join(w.word for w in words), words=words)]
        out = []
        for c in chunks:
            t0, t1 = c["timestamp"]
            out.append(Segment(t0 or 0.0, t1 if t1 is not None else duration, c["text"]))
        return out
