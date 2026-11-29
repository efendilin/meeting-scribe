"""CUDA DLL 搜尋路徑、VRAM 監控與釋放。

CTranslate2 在 Windows 需要 cuBLAS / cuDNN 9 的 DLL；這裡把 pip 安裝的
nvidia-cublas-cu12 / nvidia-cudnn-cu12 的 bin 目錄加入 DLL 搜尋路徑。
必須在 import ctranslate2 / faster_whisper 之前呼叫 setup_cuda_dlls()。
"""
from __future__ import annotations

import gc
import importlib.util
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)
_dll_dirs_added: list[str] = []


def nvidia_bin_dirs() -> list[Path]:
    dirs: list[Path] = []
    spec = importlib.util.find_spec("nvidia")
    if spec is None or not spec.submodule_search_locations:
        return dirs
    for base in spec.submodule_search_locations:
        for sub in Path(base).iterdir():
            bin_dir = sub / "bin"
            if bin_dir.is_dir() and any(bin_dir.glob("*.dll")):
                dirs.append(bin_dir)
    return dirs


def setup_cuda_dlls() -> list[str]:
    if sys.platform != "win32" or _dll_dirs_added:
        return _dll_dirs_added
    for d in nvidia_bin_dirs():
        os.add_dll_directory(str(d))
        # 部分 DLL 由其他 DLL 以 LoadLibrary 間接載入，PATH 也要加
        os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
        _dll_dirs_added.append(str(d))
    if not _dll_dirs_added:
        log.warning("找不到 nvidia-cublas-cu12 / nvidia-cudnn-cu12 的 DLL，CTranslate2 可能無法使用 CUDA")
    else:
        log.debug("已加入 CUDA DLL 路徑：%s", _dll_dirs_added)
    return _dll_dirs_added


def vram_info() -> dict | None:
    """回傳 {name, total_mb, free_mb, used_mb}；沒有 NVIDIA GPU 時回傳 None。"""
    try:
        import pynvml

        pynvml.nvmlInit()
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            name = pynvml.nvmlDeviceGetName(h)
            if isinstance(name, bytes):
                name = name.decode()
            return {
                "name": name,
                "total_mb": mem.total // 2**20,
                "free_mb": mem.free // 2**20,
                "used_mb": mem.used // 2**20,
            }
        finally:
            pynvml.nvmlShutdown()
    except Exception as e:  # noqa: BLE001
        log.debug("pynvml 無法取得 VRAM：%s", e)
        return None


def check_vram(required_mb: int, what: str) -> bool:
    info = vram_info()
    if info is None:
        return True
    log.info("載入 %s 前可用 VRAM：%d MB（需求約 %d MB）", what, info["free_mb"], required_mb)
    if info["free_mb"] < required_mb:
        log.warning("VRAM 可能不足：載入 %s 需要約 %d MB，目前只剩 %d MB", what, required_mb, info["free_mb"])
        return False
    return True


def release() -> None:
    gc.collect()
    if "torch" in sys.modules:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
