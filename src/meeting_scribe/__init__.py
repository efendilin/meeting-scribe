import os

__version__ = "0.1.0"

# Windows 一般帳號無法建立 symlink，HF cache 改用複製即可，不需要每次警告
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# 隱私：任何資料不得離開本機（規格 §1.4）。必須在 import 這些套件之前設定，且強制覆寫。
# pyannote.audio 4.x 預設把每次執行的音長、講者數等傳到 otel.pyannote.ai
os.environ["PYANNOTE_METRICS_ENABLED"] = "false"
# huggingface_hub 下載模型時附帶的使用統計
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["DO_NOT_TRACK"] = "1"
