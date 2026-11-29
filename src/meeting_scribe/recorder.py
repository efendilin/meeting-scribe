"""即時錄製流程：Capture → Segmenter → ASRWorker → EventBus，並寫 live_transcript.jsonl。

與 UI 無關；GUI 只呼叫 start / add_mark / stop 並訂閱 EventBus。
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import gpu
from .asr.base import ASREngine, engine_from_settings
from .asr.segmenter import Segmenter
from .asr.vad import SileroVAD
from .asr.worker import ASRWorker
from .capture.base import AudioCapture, AudioCaptureError
from .capture.memory_audio import MemoryAudioBuffer, MemoryBudget
from .capture.mic import MicCapture
from .capture.system_audio import SystemAudioCapture
from .clock import SessionClock
from .config import Settings
from .events import EventBus
from .post.merge import SINGLE
from .session import Session

log = logging.getLogger(__name__)

PROMPT_MAX = 200


@dataclass
class RecordOptions:
    title: str
    output_dir: Path
    system_device: int | None = None  # None = 預設輸出裝置
    mic_device: int | None = None  # None = 預設麥克風
    use_mic: bool = True
    glossary: list[str] = field(default_factory=list)
    glossary_preset: str | None = None  # config 中 asr.glossary_presets 的名稱
    vision: bool = False
    window_hwnd: int | None = None  # 影像模組：要擷取的視窗；None = 整個螢幕
    window_title: str = ""
    keep_audio: bool = True  # False：處理完即刪除錄音檔，只留逐字稿
    single_speaker: bool = False  # 對方只有一位講者：略過說話者分離
    summarize: bool = False  # 會後用本機 Ollama 產生摘要
    speaker_name: str = ""  # 單一講者模式的名稱（空白 =「講者」）


class Recorder:
    def __init__(self, settings: Settings, bus: EventBus, engine: ASREngine | None = None) -> None:
        self.settings = settings
        self.bus = bus
        self._engine = engine
        self.session: Session | None = None
        self.clock = SessionClock()
        self.captures: list[AudioCapture] = []
        self.segmenters: dict[str, Segmenter] = {}
        self.worker: ASRWorker | None = None
        self.finals: list[dict] = []
        self.marks: list[float] = []
        self.dynamic_terms: list[str] = []  # OCR 從投影片抽出的詞彙，最新的在前
        self.vision = None  # LiveVision（勾選處理影像，或第一次手動擷取時建立）
        self._snapshot_lock = threading.Lock()
        self._jsonl = None
        self._jsonl_lock = threading.Lock()
        self._status_stop = threading.Event()
        self._status_thread: threading.Thread | None = None
        self._glossary: list[str] = []
        # 不保留錄音檔時的記憶體錄音（channel → buffer）；停止後保留給會後精修，下次開始或 release 時清除
        self.memory_audio: dict[str, MemoryAudioBuffer] = {}

    @property
    def recording(self) -> bool:
        return self.session is not None and self._jsonl is not None

    # ---- prompt ----
    def prompt(self) -> str | None:
        terms = list(dict.fromkeys(self._glossary))
        text = "、".join(terms)
        if self.dynamic_terms:
            text = (text + "、" if text else "") + "、".join(self.dynamic_terms)[:PROMPT_MAX]
        return text or None

    # ---- 生命週期 ----
    def start(self, opts: RecordOptions) -> Session:
        s = self.settings
        preset = s.asr.glossary_presets.get(opts.glossary_preset, []) if opts.glossary_preset else []
        self._glossary = list(s.asr.glossary) + list(preset) + [g for g in opts.glossary if g]
        self.session = Session.create(
            s.storage.sessions_dir, opts.title,
            output_dir=str(opts.output_dir), vision=opts.vision, glossary=self._glossary,
            glossary_preset=opts.glossary_preset, keep_audio=opts.keep_audio,
            summarize=opts.summarize,
            speaker_mode="single" if opts.single_speaker else "auto",
            speaker_name=(opts.speaker_name.strip() or SINGLE) if opts.single_speaker else "",
            asr={"backend": s.asr.backend, "realtime_model": s.asr.realtime_model, "final_model": s.asr.final_model},
        )
        self._jsonl = open(self.session.live_transcript, "a", encoding="utf-8")
        self.finals, self.marks = [], []

        engine = self._engine or engine_from_settings(s, s.asr.realtime_model)
        self.worker = ASRWorker(engine, self.bus, blacklist=s.blacklist, prompt_fn=self.prompt,
                                now=self.clock.now, on_final=self._on_final, on_retract=self._on_retract)

        # keep_audio=False：不寫 WAV，錄音只以 16k 單聲道存在記憶體
        to_disk = opts.keep_audio
        self.release_memory_audio()
        self.captures = [SystemAudioCapture(self.clock, self.session.audio_system if to_disk else None,
                                            opts.system_device)]
        if opts.use_mic:
            self.captures.append(MicCapture(self.clock, self.session.audio_mic if to_disk else None, opts.mic_device))
        if not to_disk:
            budget = MemoryBudget(s.storage.ram_audio_limit_mb * 2**20, on_full=self._on_memory_full)
            for cap in self.captures:
                buf = MemoryAudioBuffer(budget)
                self.memory_audio[cap.channel_name] = buf
                cap.add_consumer(buf)
        for cap in self.captures:
            seg = Segmenter(cap.channel_name, SileroVAD(), self.worker.submit, now=self.clock.now,
                            min_silence_ms=s.vad.min_silence_ms, max_segment_s=s.vad.max_segment_s,
                            partial_interval_s=s.vad.partial_interval_s)
            self.segmenters[cap.channel_name] = seg
            cap.add_consumer(seg.feed)

        self.clock.start()
        started: list[AudioCapture] = []
        for cap in self.captures:
            try:
                cap.start()
                started.append(cap)
            except AudioCaptureError as e:
                if cap.channel_name == "system":
                    for c in started:
                        c.stop()
                    self._close_jsonl()
                    self.session.update(status="failed", error=str(e))
                    self.session = None
                    raise
                log.error("%s", e)
                self.bus.publish({"type": "error", "message": f"{e}（本次只錄系統聲音）"})
        self.captures = started
        for name in list(self.memory_audio):
            if name not in {c.channel_name for c in started}:
                del self.memory_audio[name]
        self.worker.start()
        self.session.update(devices={c.channel_name: getattr(c, "device_name", "") for c in started})
        self.dynamic_terms = []
        if opts.vision:
            self._start_vision(opts)

        self._status_stop.clear()
        self._status_thread = threading.Thread(target=self._status_loop, name="status", daemon=True)
        self._status_thread.start()
        log.info("開始錄製：%s", self.session.folder)
        return self.session

    def snapshot(self) -> dict:
        """手動擷取畫面（📸，桌面按鈕或手機）。影像模組沒開時只建立 OCR，單次抓主螢幕，不持續擷取。"""
        if not self.recording:
            raise RuntimeError("沒有在錄製，無法擷取畫面")
        with self._snapshot_lock:
            if self.vision is None:
                from .vision.live import LiveVision  # lazy：使用者主動擷取時才載入影像套件

                v = self.settings.vision
                self.vision = LiveVision(self.clock, self.session.folder, self.bus, hwnd=None, fps=v.frame_fps,
                                         ocr=v.ocr, on_terms=self._on_terms)
                self.vision.start(continuous=False)
            info = self.vision.snapshot()
        return {"index": info.index, "t": info.t, "path": str(info.path)}

    def add_mark(self) -> float:
        t = round(self.clock.now(), 2)
        self.marks.append(t)
        self._write_jsonl({"type": "mark", "t": t})
        self.bus.publish({"type": "mark", "t": t})
        return t

    def stop(self) -> Session | None:
        if self.session is None:
            return None
        session = self.session
        end_t = self.clock.now()
        self._status_stop.set()
        for cap in self.captures:
            cap.stop(end_t)
        for seg in self.segmenters.values():
            seg.flush()
        self.bus.publish({"type": "status", "recording": False, "elapsed": round(end_t, 1),
                          "message": "等待剩餘字幕辨識完成…", "queue": self.worker.backlog if self.worker else 0})
        if self.vision is not None:
            try:
                self.vision.stop()  # 等候剩餘 OCR
                session.update(slides=self.vision.detector.count)
            except Exception:  # noqa: BLE001
                log.exception("停止影像模組失敗")
            self.vision = None
        if self.worker:
            self.worker.stop()
        self._close_jsonl()
        in_memory = bool(self.memory_audio)
        session.update(status="recorded", duration=round(end_t, 2), finals=len(self.finals), marks=self.marks,
                       audio_in_memory=in_memory,
                       memory_audio_s={k: round(b.seconds, 2) for k, b in self.memory_audio.items()})
        self.bus.publish({"type": "stopped", "session": session.id, "folder": str(session.folder),
                          "duration": end_t, "audio_in_memory": in_memory,
                          "memory_mb": round(sum(b.nbytes for b in self.memory_audio.values()) / 2**20, 1)})
        log.info("錄製結束：%.1f 秒，%d 句", end_t, len(self.finals))
        self.session = None
        self.segmenters = {}
        self.captures = []
        self.worker = None
        return session

    def release_memory_audio(self) -> None:
        """釋放記憶體錄音（會後精修完成後、或開始下一場時）。"""
        for buf in self.memory_audio.values():
            buf.clear()
        self.memory_audio = {}

    # ---- 內部 ----
    def _start_vision(self, opts: RecordOptions) -> None:
        """影像模組失敗不得影響錄音：只發 error 事件。"""
        v = self.settings.vision
        try:
            from .vision.live import LiveVision  # lazy import：關閉時不載入影像相關套件

            self.vision = LiveVision(self.clock, self.session.folder, self.bus, hwnd=opts.window_hwnd,
                                     fps=v.frame_fps, ocr=v.ocr, on_terms=self._on_terms)
            self.vision.start()
            self.session.update(window={"hwnd": opts.window_hwnd, "title": opts.window_title,
                                        "mode": self.vision.mode})
            if opts.window_hwnd is not None and self.vision.mode != "window":
                self.bus.publish({"type": "error", "message": "無法擷取指定視窗，改為擷取整個螢幕"})
        except Exception as e:  # noqa: BLE001
            log.exception("影像模組啟動失敗（錄音不受影響）")
            self.vision = None
            self.bus.publish({"type": "error", "message": f"影像模組啟動失敗，本次只處理聲音：{e}"})

    def _on_terms(self, terms: list[str]) -> None:
        # 最新投影片的詞彙放前面；prompt() 會截到 PROMPT_MAX 字
        self.dynamic_terms = list(dict.fromkeys(terms + self.dynamic_terms))[:60]

    def _on_memory_full(self) -> None:
        mb = self.settings.storage.ram_audio_limit_mb
        log.warning("記憶體錄音已達上限 %d MB，之後的音訊不再保存（即時字幕不受影響）", mb)
        self.bus.publish({"type": "error", "message": f"記憶體錄音已達上限 {mb} MB，之後的部分只有即時字幕、無法會後精修"})

    def _on_final(self, ev: dict) -> None:
        rec = {k: ev[k] for k in ("id", "channel", "t0", "t1", "text")}
        self.finals.append(rec)
        self._write_jsonl({"type": "final", **rec})

    def _on_retract(self, final_id: str) -> None:
        """回音撤回：從即時字幕移除；jsonl 只能 append，記一筆 retract。"""
        self.finals = [f for f in self.finals if f["id"] != final_id]
        self._write_jsonl({"type": "retract", "id": final_id})

    def _write_jsonl(self, obj: dict) -> None:
        with self._jsonl_lock:
            if self._jsonl is not None:
                self._jsonl.write(json.dumps(obj, ensure_ascii=False) + "\n")
                self._jsonl.flush()

    def _close_jsonl(self) -> None:
        with self._jsonl_lock:
            if self._jsonl is not None:
                self._jsonl.close()
                self._jsonl = None

    def _status_loop(self) -> None:
        vram = None
        tick = 0
        while not self._status_stop.wait(1.0):
            if tick % 5 == 0:
                info = gpu.vram_info()
                vram = info["free_mb"] if info else None
            tick += 1
            w = self.worker
            self.bus.publish({
                "type": "status", "recording": True, "elapsed": round(self.clock.now(), 1),
                "levels": {c.channel_name: round(c.level, 4) for c in self.captures},
                "vram_free_mb": vram, "queue": w.backlog if w else 0,
                "latency": round(w.last_latency, 1) if w and w.last_latency is not None else None,
                "asr_ready": bool(w and w.ready.is_set()),
                "memory_audio_mb": round(sum(b.nbytes for b in self.memory_audio.values()) / 2**20, 1)
                if self.memory_audio else None,
            })
