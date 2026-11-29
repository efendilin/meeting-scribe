"""麥克風擷取：sounddevice。"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from ..clock import SessionClock
from .base import AudioCapture, AudioCaptureError

log = logging.getLogger(__name__)


def list_mic_devices() -> list[dict]:
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    default_in = sd.default.device[0]
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] <= 0:
            continue
        out.append({
            "index": i,
            "name": d["name"],
            "hostapi": hostapis[d["hostapi"]]["name"],
            "sample_rate": int(d["default_samplerate"]),
            "channels": d["max_input_channels"],
            "is_default": i == default_in,
        })
    return out


class MicCapture(AudioCapture):
    channel_name = "mic"

    def __init__(self, clock: SessionClock, wav_path: Path | None, device_index: int | None = None) -> None:
        super().__init__(clock, wav_path)
        self.device_index = device_index
        self.device_name = ""
        self._stream = None

    def _open_stream(self) -> tuple[int, int]:
        import sounddevice as sd

        try:
            info = sd.query_devices(self.device_index, "input")
        except (ValueError, sd.PortAudioError) as e:
            raise AudioCaptureError(f"找不到麥克風裝置（{self.device_index}），請確認麥克風已連接並啟用：{e}") from e
        rate = int(info["default_samplerate"])
        ch = 1  # 麥克風只取單聲道
        self.device_name = info["name"]

        def callback(indata: np.ndarray, frames, time_info, status):
            if status:
                log.debug("mic status: %s", status)
            self._ingest(indata)

        try:
            self._stream = sd.InputStream(device=self.device_index, channels=ch, samplerate=rate,
                                          dtype="float32", blocksize=int(rate * 0.02), callback=callback)
            self._stream.start()
        except sd.PortAudioError as e:
            raise AudioCaptureError(f"無法開啟麥克風「{info['name']}」：{e}") from e
        log.info("mic 裝置：%s（%d Hz）", info["name"], rate)
        return rate, ch

    def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
