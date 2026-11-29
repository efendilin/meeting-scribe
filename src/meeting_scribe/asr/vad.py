"""Silero VAD（onnx，CPU）串流包裝。

使用 faster-whisper 內附的 silero_vad_v6.onnx：每次輸入 64 樣本 context + 512 樣本（16k 下 32ms），
保留 LSTM 狀態 h/c，逐 frame 回傳語音機率。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

FRAME = 512
CONTEXT = 64


def _model_path() -> Path:
    import faster_whisper

    path = Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"
    if not path.exists():
        raise FileNotFoundError(f"找不到 Silero VAD 模型：{path}（請確認 faster-whisper 安裝完整）")
    return path


class SileroVAD:
    frame_size = FRAME

    def __init__(self) -> None:
        import onnxruntime

        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self._sess = onnxruntime.InferenceSession(str(_model_path()), providers=["CPUExecutionProvider"],
                                                  sess_options=opts)
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), np.float32)
        self._c = np.zeros((1, 1, 128), np.float32)
        self._ctx = np.zeros(CONTEXT, np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        """frame：512 個 16k float32 樣本，回傳語音機率 0–1。"""
        x = np.concatenate([self._ctx, frame.astype(np.float32, copy=False)])[None, :]
        prob, self._h, self._c = self._sess.run(None, {"input": x, "h": self._h, "c": self._c})
        self._ctx = frame[-CONTEXT:].astype(np.float32, copy=True)
        return float(np.asarray(prob).reshape(-1)[0])
