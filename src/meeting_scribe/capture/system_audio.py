"""系統聲音擷取：PyAudioWPatch WASAPI loopback。

- 預設抓「目前預設輸出裝置」的 loopback，也可指定裝置 index
- loopback 在系統沒有播放聲音時不送資料 → 由 AudioCapture 依 SessionClock 補零
- 使用預設裝置時，每 2 秒檢查預設輸出裝置是否變更（例如藍牙耳機連線），變更即重開串流
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np

from ..clock import SessionClock
from .base import AudioCapture, AudioCaptureError

log = logging.getLogger(__name__)


def _pyaudio():
    try:
        import pyaudiowpatch as pyaudio
    except ImportError as e:  # pragma: no cover
        raise AudioCaptureError("未安裝 PyAudioWPatch，無法擷取系統聲音") from e
    return pyaudio


def _default_loopback(p, pyaudio) -> dict:
    try:
        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    except OSError as e:
        raise AudioCaptureError("系統沒有 WASAPI，無法擷取系統聲音") from e
    if wasapi["defaultOutputDevice"] < 0:
        raise AudioCaptureError("找不到預設輸出裝置，請確認 Windows 音效設定中有啟用的喇叭／耳機")
    speakers = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for lb in p.get_loopback_device_info_generator():
        if speakers["name"] in lb["name"]:
            return lb
    raise AudioCaptureError(f"找不到預設輸出裝置「{speakers['name']}」的 loopback 裝置，請確認預設輸出裝置")


def list_loopback_devices() -> list[dict]:
    pyaudio = _pyaudio()
    p = pyaudio.PyAudio()
    try:
        try:
            default_idx = _default_loopback(p, pyaudio)["index"]
        except AudioCaptureError:
            default_idx = None
        return [
            {
                "index": d["index"],
                "name": d["name"],
                "sample_rate": int(d["defaultSampleRate"]),
                "channels": d["maxInputChannels"],
                "is_default": d["index"] == default_idx,
            }
            for d in p.get_loopback_device_info_generator()
        ]
    finally:
        p.terminate()


def default_output_id() -> str | None:
    """透過 Core Audio 取得目前預設輸出裝置 ID（不受 PortAudio 裝置快取影響）。"""
    try:
        from pycaw.pycaw import AudioUtilities

        dev = AudioUtilities.GetSpeakers()
        if hasattr(dev, "GetId"):
            return dev.GetId()
        return getattr(dev, "id", None)
    except Exception as e:  # noqa: BLE001
        log.debug("無法取得預設輸出裝置 ID：%s", e)
        return None


class SystemAudioCapture(AudioCapture):
    channel_name = "system"

    def __init__(self, clock: SessionClock, wav_path: Path | None, device_index: int | None = None) -> None:
        super().__init__(clock, wav_path)
        self.device_index = device_index
        self.device_name = ""
        self._pa = None
        self._stream = None
        self._monitor: threading.Thread | None = None
        self._stop_monitor = threading.Event()
        self._stream_lock = threading.Lock()

    def _open_device(self) -> tuple[int, int]:
        pyaudio = _pyaudio()
        self._pa = pyaudio.PyAudio()
        if self.device_index is None:
            dev = _default_loopback(self._pa, pyaudio)
        else:
            dev = self._pa.get_device_info_by_index(self.device_index)
            if not dev.get("isLoopbackDevice"):
                raise AudioCaptureError(f"裝置 {self.device_index}「{dev['name']}」不是 loopback 裝置")
        rate, ch = int(dev["defaultSampleRate"]), int(dev["maxInputChannels"])
        self.device_name = dev["name"]

        def callback(in_data, frame_count, time_info, status):
            self._ingest(np.frombuffer(in_data, dtype=np.float32).reshape(-1, ch))
            return (None, pyaudio.paContinue)

        try:
            self._stream = self._pa.open(
                format=pyaudio.paFloat32, channels=ch, rate=rate, input=True,
                input_device_index=dev["index"], frames_per_buffer=int(rate * 0.02), stream_callback=callback,
            )
        except OSError as e:
            self._pa.terminate()
            self._pa = None
            raise AudioCaptureError(f"無法開啟 loopback 裝置「{dev['name']}」：{e}") from e
        log.info("system loopback 裝置：%s（%d Hz, %d ch）", dev["name"], rate, ch)
        return rate, ch

    def _close_device(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except OSError:
                pass
            self._stream = None
        if self._pa is not None:
            self._pa.terminate()
            self._pa = None

    def _open_stream(self) -> tuple[int, int]:
        fmt = self._open_device()
        if self.device_index is None:
            self._stop_monitor.clear()
            self._monitor = threading.Thread(target=self._monitor_loop, name="system-devmon", daemon=True)
            self._monitor.start()
        return fmt

    def _close_stream(self) -> None:
        self._stop_monitor.set()
        if self._monitor is not None:
            self._monitor.join(timeout=5)
        with self._stream_lock:
            self._close_device()

    def _monitor_loop(self) -> None:
        try:
            import comtypes

            comtypes.CoInitialize()
        except Exception:  # noqa: BLE001
            pass
        current = default_output_id()
        if current is None:
            log.warning("無法監控預設輸出裝置變更（pycaw 不可用），換裝置後請重新開始錄製")
            return
        while not self._stop_monitor.wait(2.0):
            new = default_output_id()
            if new is None or new == current:
                continue
            current = new
            log.warning("偵測到預設輸出裝置變更，重新開啟 loopback 串流")
            with self._stream_lock:
                if self._stop_monitor.is_set():
                    return
                self._close_device()
                try:
                    rate, ch = self._open_device()
                    self.set_device_format(rate, ch)
                except AudioCaptureError:
                    log.exception("重新開啟 loopback 失敗，將持續補靜音直到下次裝置變更")
