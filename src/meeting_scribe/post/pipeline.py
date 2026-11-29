"""會後精修流程。按「停止」後自動執行；任一步失敗不影響已產出的檔案，可從失敗的步驟重試。

每步的中間結果存在工作資料夾（文字資料，不含音訊），所以 from_step 重跑時不必重做前面的步驟：
  refine_system.json / refine_mic.json → diarization.json → transcript.json → 輸出目錄的 md
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import numpy as np

from .. import gpu
from ..asr.base import ASREngine, engine_from_settings
from ..config import Settings
from ..events import EventBus
from ..session import Session
from .diarize import DiarizationUnavailable, Turn, diarize
from .export import Slide, TranscriptDoc, export
from .merge import Utterance, drop_echo, merge, mic_utterances, split_system, system_label
from .retranscribe import load_audio_16k, load_segments, retranscribe, save_segments
from .summarize import (
    ChatClient, OllamaClient, SummaryInput, SummaryUnavailable, render_summary_md, summarize, summary_path,
    transcript_slides,
)

log = logging.getLogger(__name__)

STEPS: list[tuple[str, str]] = [
    ("release", "釋放即時辨識模型"),
    ("asr_system", "重新辨識：對方聲道"),
    ("asr_mic", "重新辨識：我的聲道"),
    ("diarize", "說話者分離"),
    ("merge", "合併兩聲道"),
    ("export", "輸出逐字稿 Markdown"),
    ("summarize", "產生摘要（本機 Ollama）"),
]
_EXPORT_STEP = [n for n, _ in STEPS].index("export") + 1


class StepSkipped(Exception):
    """該步驟不適用（例如沒錄麥克風），不算失敗。"""


class PostProcessor:
    def __init__(self, settings: Settings, bus: EventBus, session: Session, *,
                 memory_audio: dict | None = None,
                 engine_factory: Callable[[str], ASREngine] | None = None,
                 diarize_fn: Callable[..., list[Turn]] = diarize,
                 chat_factory: Callable[[], "ChatClient"] | None = None) -> None:
        self.settings = settings
        self.bus = bus
        self.session = session
        self.memory_audio = memory_audio or {}
        self.engine_factory = engine_factory or (lambda model: engine_from_settings(settings, model))
        self.diarize_fn = diarize_fn
        self.chat_factory = chat_factory or self._ollama
        self._engine: ASREngine | None = None
        self._step = 0
        self.outputs: list[Path] = []

    # ---- 公用 ----
    @property
    def total(self) -> int:
        return len(STEPS)

    def run(self, from_step: int = 1) -> bool:
        s = self.session
        s.update(status="postprocessing")
        steps = dict(s.meta.get("steps") or {})
        if from_step > _EXPORT_STEP:  # 不重新輸出逐字稿時，沿用先前的輸出清單
            self.outputs = [Path(p) for p in s.meta.get("outputs") or [] if Path(p).exists()]
        try:
            for i, (name, label) in enumerate(STEPS, 1):
                if i < from_step:
                    continue
                self._step = i
                self._emit(label)
                t = time.perf_counter()
                try:
                    msg = getattr(self, f"_step_{name}")()
                    steps[name] = {"status": "done", "seconds": round(time.perf_counter() - t, 1)}
                    if msg:
                        steps[name]["message"] = msg
                except StepSkipped as e:
                    steps[name] = {"status": "skipped", "message": str(e)}
                    self._emit(f"{label}：略過（{e}）")
                except Exception as e:  # noqa: BLE001
                    log.exception("會後處理第 %d 步（%s）失敗", i, label)
                    steps[name] = {"status": "failed", "error": f"{type(e).__name__}: {e}",
                                   "seconds": round(time.perf_counter() - t, 1)}
                    s.update(steps=steps, status="post_failed", failed_step=i)
                    self.bus.publish({"type": "post_failed", "step": i, "total": self.total, "label": label,
                                      "message": f"{label}失敗：{e}", "session": s.id})
                    return False
                s.update(steps=steps)
        finally:
            self._unload()
        s.update(status="done", failed_step=None, outputs=[str(p) for p in self.outputs])
        self.bus.publish({"type": "post_done", "session": s.id, "outputs": [str(p) for p in self.outputs],
                          "folder": str(s.folder)})
        return True

    # ---- 步驟 ----
    def _step_release(self) -> str:
        gpu.release()
        info = gpu.vram_info()
        return f"可用 VRAM {info['free_mb']} MB" if info else ""

    def _step_asr_system(self) -> str:
        return self._asr("system", required=True)

    def _step_asr_mic(self) -> str:
        msg = self._asr("mic", required=False)
        self._unload()  # pyannote 前先釋放 ASR 模型
        return msg

    def _step_diarize(self) -> str:
        if self.session.meta.get("speaker_mode") == "single":
            self._path("diarization.json").unlink(missing_ok=True)
            raise StepSkipped(f"單一講者模式（{system_label(self.session.meta)}）")
        if not self.settings.diarization.enabled:
            raise StepSkipped("設定中已停用")
        audio = self._audio("system")
        if audio is None:
            raise FileNotFoundError("找不到對方聲道錄音")
        try:
            turns = self.diarize_fn(audio, model=self.settings.diarization.model,
                                    token=self.settings.diarization.token(), device=self.settings.asr.device)
        except DiarizationUnavailable as e:
            self._path("diarization.json").unlink(missing_ok=True)
            raise StepSkipped(str(e)) from e
        self._path("diarization.json").write_text(
            json.dumps([t.__dict__ for t in turns], ensure_ascii=False), encoding="utf-8")
        return f"{len({t.speaker for t in turns})} 位講者"

    def _step_merge(self) -> str:
        sys_segs = load_segments(self._path("refine_system.json"))
        dpath = self._path("diarization.json")
        turns = [Turn(**d) for d in json.loads(dpath.read_text(encoding="utf-8"))] if dpath.exists() else None
        utts = split_system(sys_segs, turns, other=system_label(self.session.meta))
        mic_path = self._path("refine_mic.json")
        echo = 0
        if mic_path.exists():
            mic_segs, echo = drop_echo(load_segments(mic_path), sys_segs)
            utts += mic_utterances(mic_segs)
        merged = merge(utts)
        data = {"utterances": [u.to_dict() for u in merged],
                "speakers": list(dict.fromkeys(u.speaker for u in merged)),
                "asr_model": self.session.meta.get("final_model_used", ""),
                "diarized": turns is not None, "echo_dropped": echo}
        self._path("transcript.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return f"{len(merged)} 段" + (f"，移除 {echo} 句麥克風回音" if echo else "")

    def _step_export(self) -> str:
        data = json.loads(self._path("transcript.json").read_text(encoding="utf-8"))
        meta = self.session.meta
        doc = TranscriptDoc(
            title=meta.get("title") or "會議",
            started=datetime.fromisoformat(meta["started_at"]),
            duration=float(meta.get("duration") or 0),
            utterances=[Utterance(**u) for u in data["utterances"]],
            marks=list(meta.get("marks") or []),
            slides=self._slides(),
            asr_model=data.get("asr_model", ""),
        )
        out_dir = Path(meta.get("output_dir") or self.settings.output.dir)
        self.outputs = export(doc, out_dir, export_srt=self.settings.output.export_srt)
        # 立即記錄：後面的摘要失敗時，重試仍找得到逐字稿
        self.session.update(outputs=[str(p) for p in self.outputs])
        return str(self.outputs[0])

    def _step_summarize(self) -> str:
        meta = self.session.meta
        if not meta.get("summarize"):
            raise StepSkipped("未啟用")
        transcript_md = next((p for p in self.outputs if p.suffix == ".md"), None)
        if transcript_md is None:
            raise FileNotFoundError("找不到逐字稿 md，請從第 6 步重試")
        data = json.loads(self._path("transcript.json").read_text(encoding="utf-8"))
        inp = SummaryInput(
            title=meta.get("title") or "會議",
            utterances=[Utterance(**u) for u in data["utterances"]],
            slides=transcript_slides(self._slides()),
            marks=list(meta.get("marks") or []),
        )
        try:
            client = self.chat_factory()
            body = summarize(inp, client, max_chars=self.settings.summarize.chunk_chars,
                             progress=lambda f: self._emit(dict(STEPS)["summarize"], fraction=f))
        except SummaryUnavailable as e:
            raise StepSkipped(str(e)) from e
        model = getattr(client, "model", "")
        started = datetime.fromisoformat(meta["started_at"])
        path = summary_path(transcript_md)
        path.write_text(render_summary_md(inp.title, f"{started:%Y-%m-%d %H:%M}", model, transcript_md.name, body),
                        encoding="utf-8")
        self.outputs.append(path)
        self.session.update(outputs=[str(p) for p in self.outputs], summary_model=model)
        return str(path)

    def _ollama(self) -> "ChatClient":
        c = self.settings.summarize
        client = OllamaClient(c.ollama_url, c.model, num_ctx=c.num_ctx)
        client.check()
        return client

    # ---- 內部 ----
    def _asr(self, channel: str, required: bool) -> str:
        audio = self._audio(channel)
        if audio is None:
            if required:
                raise FileNotFoundError(f"找不到{'對方' if channel == 'system' else '我的'}聲道錄音"
                                        "（記憶體錄音在程式關閉後即消失）")
            self._path(f"refine_{channel}.json").unlink(missing_ok=True)
            raise StepSkipped("本次沒有錄麥克風")
        dur = len(audio) / 16000
        engine = self._get_engine()
        label = dict(STEPS)[f"asr_{channel}"]
        segs = retranscribe(engine, audio, prompt=self._prompt(), blacklist=self.settings.blacklist,
                            progress=lambda t: self._emit(label, fraction=min(t / max(dur, 1e-6), 1.0)))
        save_segments(self._path(f"refine_{channel}.json"), segs)
        return f"{len(segs)} 句，音長 {dur / 60:.1f} 分鐘"

    def _get_engine(self) -> ASREngine:
        if self._engine is None:
            model = self.settings.asr.final_model
            try:
                engine = self.engine_factory(model)
                engine.load()
            except FileNotFoundError as e:
                fallback = self.settings.asr.realtime_model
                log.warning("%s；改用 %s 精修", e, fallback)
                self.bus.publish({"type": "error", "message": f"找不到精修模型 {model}，改用 {fallback}"})
                model = fallback
                engine = self.engine_factory(model)
                engine.load()
            self._engine = engine
            self.session.update(final_model_used=model)
        return self._engine

    def _unload(self) -> None:
        if self._engine is not None:
            self._engine.unload()
            self._engine = None

    def _audio(self, channel: str) -> np.ndarray | None:
        buf = self.memory_audio.get(channel)
        if buf is not None:
            return buf.to_float32()
        path = self.session.audio_system if channel == "system" else self.session.audio_mic
        return load_audio_16k(path) if path.exists() else None

    def _prompt(self) -> str | None:
        terms = list(dict.fromkeys(self.session.meta.get("glossary") or []))
        return "、".join(terms) or None

    def _slides(self) -> list[Slide]:
        path = self._path("slides") / "slides.json"
        if not path.exists():
            return []
        return [Slide(d["index"], d["t"], self.session.folder / d["path"], d.get("text", ""), d.get("manual", False))
                for d in json.loads(path.read_text(encoding="utf-8"))]

    def _path(self, name: str) -> Path:
        return self.session.folder / name

    def _emit(self, message: str, fraction: float | None = None) -> None:
        ev = {"type": "post", "step": self._step, "total": self.total, "message": message}
        if fraction is not None:
            ev["fraction"] = round(fraction, 3)
        self.bus.publish(ev)
