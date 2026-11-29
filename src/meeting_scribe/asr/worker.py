"""即時 ASR worker：兩聲道共用一個模型、單一 thread 排隊。

- final 優先於 partial
- 同一聲道同一句只保留最新的 partial；整體 partial 積壓 > 3 時丟棄最舊的
- 該句 final 已送出後，殘留的 partial 直接丟棄
- 辨識結果經 OpenCC 正規化與幻覺過濾後，以 partial / final 事件發布
- 回音去重：mic final 與對方相符則不顯示；對方的 final 較晚到時，以 retract 事件撤回已顯示的 mic 句子
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from ..events import EventBus
from .base import ASREngine
from .echo import EchoTracker
from .filters import HallucinationFilter
from .segmenter import Job
from .textnorm import normalize

log = logging.getLogger(__name__)

MAX_PARTIALS = 3
CHANNEL_PREFIX = {"system": "s", "mic": "m"}


class JobQueue:
    """final 優先、partial 可被取代的佇列（單獨抽出以便測試）。"""

    def __init__(self, max_partials: int = MAX_PARTIALS) -> None:
        self.max_partials = max_partials
        self._finals: list[Job] = []
        self._partials: list[Job] = []
        self._finalized: dict[str, int] = {}  # channel → 已送出 final 的最大 seg
        self._cv = threading.Condition()
        self._closed = False
        self._inflight = 0  # 已取出、尚未 task_done 的 job 數

    def put(self, job: Job) -> None:
        with self._cv:
            if job.kind == "final":
                self._finals.append(job)
                self._finalized[job.channel] = max(self._finalized.get(job.channel, 0), job.seg)
                self._partials = [p for p in self._partials if not (p.channel == job.channel and p.seg <= job.seg)]
            else:
                if job.seg <= self._finalized.get(job.channel, 0):
                    return
                self._partials = [p for p in self._partials if not (p.channel == job.channel and p.seg == job.seg)]
                self._partials.append(job)
                while len(self._partials) > self.max_partials:
                    self._partials.pop(0)
            self._cv.notify()

    def get(self, timeout: float | None = None) -> Job | None:
        with self._cv:
            if not self._cv.wait_for(lambda: self._finals or self._partials or self._closed, timeout):
                return None
            src = self._finals or self._partials
            if not src:
                return None
            self._inflight += 1
            return src.pop(0)

    def task_done(self) -> None:
        with self._cv:
            self._inflight -= 1

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    def __len__(self) -> int:
        """待處理 + 處理中的 job 數。"""
        with self._cv:
            return len(self._finals) + len(self._partials) + self._inflight

    @property
    def drained(self) -> bool:
        with self._cv:
            return not self._finals and self._inflight == 0


class ASRWorker:
    def __init__(self, engine: ASREngine, bus: EventBus, *, blacklist: list[str], prompt_fn: Callable[[], str | None],
                 now: Callable[[], float], on_final: Callable[[dict], None] | None = None,
                 on_retract: Callable[[str], None] | None = None) -> None:
        self.engine = engine
        self.bus = bus
        self.prompt_fn = prompt_fn
        self.now = now
        self.on_final = on_final
        self.on_retract = on_retract
        self.echo = EchoTracker()
        self.queue = JobQueue()
        self.filters = {ch: HallucinationFilter(blacklist) for ch in CHANNEL_PREFIX}
        self._partial_filter = HallucinationFilter(blacklist)
        self._counters = {ch: 0 for ch in CHANNEL_PREFIX}
        self.ready = threading.Event()
        self.load_error: str | None = None
        self.last_latency: float | None = None
        self._thread = threading.Thread(target=self._run, name="asr-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, job: Job) -> None:
        if self.load_error is None:
            self.queue.put(job)

    def stop(self, drain_timeout: float = 60) -> None:
        """等候尚未處理的 final 完成後結束（partial 直接放棄）。"""
        deadline = time.monotonic() + drain_timeout
        while not self.queue.drained and time.monotonic() < deadline and self._thread.is_alive():
            time.sleep(0.1)
        self.queue.close()
        self._thread.join(timeout=10)

    @property
    def backlog(self) -> int:
        return len(self.queue)

    def _run(self) -> None:
        try:
            self.engine.load()
        except Exception as e:  # noqa: BLE001
            self.load_error = str(e)
            log.exception("即時 ASR 模型載入失敗（錄音不受影響）")
            self.bus.publish({"type": "error", "message": f"ASR 模型載入失敗，錄音仍繼續：{e}"})
            return
        self.ready.set()
        self.bus.publish({"type": "asr_ready", "model": self.engine.name})
        while True:
            job = self.queue.get()
            if job is None:
                break
            try:
                self._process(job)
            except Exception as e:  # noqa: BLE001
                log.exception("%s %s 辨識失敗", job.channel, job.kind)
                if job.kind == "final":
                    self.bus.publish({"type": "error", "message": f"辨識失敗：{e}"})
            finally:
                self.queue.task_done()
        self.engine.unload()

    def _process(self, job: Job) -> None:
        beam = 5 if job.kind == "final" else 1
        segs = self.engine.transcribe(job.audio, prompt=self.prompt_fn(), beam_size=beam)
        for s in segs:
            s.text = normalize(s.text)
        if job.kind == "partial":
            text = "".join(s.text for s in segs if self._partial_filter.reason(s) is None)
            if text:
                self.bus.publish({"type": "partial", "channel": job.channel, "seg": job.seg,
                                  "t0": round(job.t0, 2), "t1": round(job.t1, 2), "text": text})
            return
        flt = self.filters[job.channel]
        kept = [s for s in segs if flt.accept(s)]
        text = "".join(s.text for s in kept).strip()
        self.last_latency = self.now() - job.t1
        if not text:
            # 讓 UI 清掉這句的 partial
            self.bus.publish({"type": "final_drop", "channel": job.channel, "seg": job.seg})
            return
        if job.channel == "mic" and self.echo.mic_is_echo(job.t0, job.t1, text):
            log.debug("mic 回音，不顯示：%s", text)
            self.bus.publish({"type": "final_drop", "channel": job.channel, "seg": job.seg, "echo": True})
            return
        self._counters[job.channel] += 1
        ev = {"type": "final", "channel": job.channel, "seg": job.seg, "t0": round(job.t0, 2),
              "t1": round(job.t1, 2), "text": text,
              "id": f"{CHANNEL_PREFIX[job.channel]}-{self._counters[job.channel]:04d}",
              "latency": round(self.last_latency, 2)}
        if self.on_final:
            self.on_final(ev)
        self.bus.publish(ev)
        if job.channel == "mic":
            self.echo.add_mic(ev["id"], job.t0, job.t1, text)
            return
        # 對方的 final 晚於回音的 mic final 到達：撤回已顯示的 mic 句子
        for rid in self.echo.add_system(job.t0, job.t1, text):
            log.debug("撤回 mic 回音 %s", rid)
            if self.on_retract:
                self.on_retract(rid)
            self.bus.publish({"type": "retract", "id": rid, "channel": "mic"})
