"""把 Hugging Face Whisper 模型轉為 CTranslate2 格式（給 faster-whisper 用）。

  uv run python scripts/convert_model.py breeze-asr-25 [--quantization float16]
  uv run python scripts/convert_model.py <hf_repo_id> --name my-model

輸出到 {asr.model_dir}/{名稱}-ct2（breeze-asr-25 → breeze-asr-25-ct2）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from meeting_scribe.asr.base import MODELS  # noqa: E402
from meeting_scribe.config import get_settings  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("model", help="模型名稱（breeze-asr-25）或 HF repo id")
    p.add_argument("--name", help="輸出目錄名稱（預設依模型表）")
    p.add_argument("--quantization", default="float16", help="儲存的權重型別；執行時仍可用 int8_float16")
    p.add_argument("--force", action="store_true")
    args = p.parse_args()

    if args.model in MODELS:
        out_name, repo = MODELS[args.model]
    else:
        repo = args.model
        out_name = f"{args.name or repo.split('/')[-1].lower()}-ct2"
    if args.name:
        out_name = args.name
    out = Path(get_settings().asr.model_dir) / out_name

    from huggingface_hub import snapshot_download
    from ctranslate2.converters import TransformersConverter

    print(f"下載 {repo} …")
    # Breeze-ASR-25 repo 內含 optimizer.bin、random_states 等訓練殘留，只抓推論需要的檔案
    src = snapshot_download(repo, cache_dir=str(Path(get_settings().asr.model_dir) / "hf"),
                            allow_patterns=["*.json", "*.txt", "*.safetensors"])
    copy = [f for f in ("tokenizer.json", "preprocessor_config.json", "tokenizer_config.json",
                        "vocab.json", "merges.txt", "special_tokens_map.json", "added_tokens.json",
                        "normalizer.json", "generation_config.json") if (Path(src) / f).exists()]
    print(f"轉換 → {out}（{args.quantization}），附帶 {copy}")
    TransformersConverter(src, copy_files=copy).convert(str(out), quantization=args.quantization, force=args.force)
    print("完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
