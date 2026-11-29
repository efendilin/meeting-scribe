"""Phase 0 環境驗證。

  uv run python scripts/check_env.py

檢查：Python 版本、CUDA/GPU、PyTorch GPU 運算、CTranslate2 以 CUDA 載入 tiny 模型並辨識測試音檔；
CTranslate2 失敗時改測 transformers 備援。
"""
from __future__ import annotations

import platform
import sys
import time
import traceback
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

results: list[tuple[str, bool, str]] = []


def check(name: str):
    def deco(fn):
        print(f"\n▶ {name}")
        try:
            msg = fn() or ""
            results.append((name, True, msg))
            print(f"  ✅ {msg}")
        except Exception as e:  # noqa: BLE001
            results.append((name, False, f"{type(e).__name__}: {e}"))
            print(f"  ❌ {type(e).__name__}: {e}")
            traceback.print_exc(limit=3)
        return fn
    return deco


@check("Python 版本")
def _py():
    v = sys.version_info
    if (v.major, v.minor) != (3, 11):
        raise RuntimeError(f"需要 3.11，目前 {platform.python_version()}")
    return platform.python_version()


@check("GPU / VRAM（pynvml）")
def _nvml():
    from meeting_scribe.gpu import vram_info

    info = vram_info()
    if info is None:
        raise RuntimeError("pynvml 無法讀取 GPU")
    return f"{info['name']}  total {info['total_mb']} MB / free {info['free_mb']} MB"


@check("PyTorch CUDA 矩陣運算")
def _torch():
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError(f"torch {torch.__version__} 偵測不到 CUDA（需 cu128 版本）")
    cap = torch.cuda.get_device_capability(0)
    a = torch.randn(2048, 2048, device="cuda", dtype=torch.float16)
    torch.cuda.synchronize()
    t = time.perf_counter()
    for _ in range(20):
        b = a @ a
    torch.cuda.synchronize()
    dt = time.perf_counter() - t
    assert torch.isfinite(b).all()
    return (f"torch {torch.__version__}, CUDA {torch.version.cuda}, {torch.cuda.get_device_name(0)}, "
            f"sm_{cap[0]}{cap[1]}, arch_list={torch.cuda.get_arch_list()[-3:]}, 20× matmul {dt * 1000:.0f} ms")


def _fixture() -> Path:
    from make_fixture import DEFAULT_OUT, make

    return DEFAULT_OUT if DEFAULT_OUT.exists() else make()


def _load_audio(path: Path):
    import soundfile as sf

    from meeting_scribe.capture.resample import resample_file_audio

    audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return resample_file_audio(audio, sr)


ct2_ok = False


@check("CTranslate2 CUDA + faster-whisper tiny 辨識")
def _ct2():
    global ct2_ok
    from meeting_scribe.gpu import setup_cuda_dlls

    dirs = setup_cuda_dlls()
    import ctranslate2

    n = ctranslate2.get_cuda_device_count()
    if n == 0:
        raise RuntimeError(f"CTranslate2 {ctranslate2.__version__} 看不到 CUDA 裝置")
    types = ctranslate2.get_supported_compute_types("cuda")
    from meeting_scribe.asr.faster_whisper_engine import FasterWhisperEngine
    from meeting_scribe.asr.textnorm import normalize
    from meeting_scribe.config import get_settings

    eng = FasterWhisperEngine("tiny", model_dir=get_settings().asr.model_dir, compute_type="int8_float16")
    eng.load()
    audio = _load_audio(_fixture())
    t = time.perf_counter()
    segs = eng.transcribe(audio, prompt=None, beam_size=1)
    dt = time.perf_counter() - t
    text = normalize("".join(s.text for s in segs))
    eng.unload()
    if not text:
        raise RuntimeError("辨識結果為空")
    ct2_ok = True
    return (f"ctranslate2 {ctranslate2.__version__}, compute types {sorted(types)}, DLL 目錄 {len(dirs)} 個\n"
            f"     tiny 辨識 {len(audio) / 16000:.1f}s 音檔耗時 {dt:.2f}s：{text[:80]}")


if not ct2_ok:
    @check("transformers Whisper（備援）tiny 辨識")
    def _hf():
        from meeting_scribe.asr.hf_whisper_engine import HFWhisperEngine
        from meeting_scribe.asr.textnorm import normalize
        from meeting_scribe.config import get_settings

        eng = HFWhisperEngine("tiny", model_dir=get_settings().asr.model_dir)
        eng.load()
        segs = eng.transcribe(_load_audio(_fixture()), prompt=None, beam_size=1)
        eng.unload()
        return normalize("".join(s.text for s in segs))[:80]


print("\n=== 結果 ===")
for name, ok, msg in results:
    print(f"{'✅' if ok else '❌'} {name}")
sys.exit(0 if all(ok for _, ok, _ in results) else 1)
