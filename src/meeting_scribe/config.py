"""設定讀取：config.yaml（專案根目錄或 MEETING_SCRIBE_CONFIG 指定）＋環境變數覆寫。

環境變數格式：MEETING_SCRIBE_ASR__BACKEND=hf_whisper
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict, YamlConfigSettingsSource

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_BLACKLIST = [
    "字幕由Amara.org社群提供",
    "請不吝點贊 訂閱 轉發 打賞支持明鏡與點點欄目",
    "謝謝觀看",
    "感謝觀看",
    "請訂閱我的頻道",
    "字幕志願者",
    "優優獨播劇場",
    "由 Amara.org 社群提供的字幕",
]


class StorageCfg(BaseModel):
    sessions_dir: Path = Path("D:/MeetingScribe/sessions")
    ram_audio_limit_mb: int = 4096  # 不保留錄音檔時，記憶體錄音（所有聲道合計）上限


class ASRCfg(BaseModel):
    backend: Literal["faster_whisper", "hf_whisper"] = "faster_whisper"
    realtime_model: str = "large-v3-turbo"
    final_model: str = "breeze-asr-25"
    model_dir: Path = Path("D:/MeetingScribe/models")
    language: str = "zh"
    compute_type: str = "int8_float16"
    device: Literal["cuda", "cpu"] = "cuda"
    glossary: list[str] = Field(default_factory=list)
    glossary_presets: dict[str, list[str]] = Field(default_factory=dict)
    hallucination_blacklist: list[str] = Field(default_factory=list)


class VADCfg(BaseModel):
    min_silence_ms: int = 600
    max_segment_s: float = 15
    partial_interval_s: float = 1.5


class OutputCfg(BaseModel):
    dir: Path = Path("D:/MeetingNotes")
    export_srt: bool = False
    archive_dir: Path = Path("D:/MeetingNotes/歸檔")  # 歸檔：{archive_dir}/{年}/{月}/ ＋ 會議索引.md


class VisionCfg(BaseModel):
    enabled: bool = False
    frame_fps: float = 1
    ocr: bool = True
    record_video: bool = False


class DiarizationCfg(BaseModel):
    enabled: bool = True
    hf_token: str = ""
    hf_token_file: str = "hftoken.txt"  # 相對於專案根目錄；hf_token 空白時從這裡讀
    model: str = "pyannote/speaker-diarization-community-1"

    def token(self) -> str:
        if self.hf_token.strip():
            return self.hf_token.strip()
        path = Path(self.hf_token_file)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""


class SummarizeCfg(BaseModel):
    enabled: bool = False  # 預設不產生；設定頁可逐場勾選
    ollama_url: str = "http://localhost:11434"  # 只允許 localhost
    model: str = "qwen3.5:latest"
    chunk_chars: int = 6000
    num_ctx: int = 16384


class ServerCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765  # 手機連線（Phase 6）使用的連接埠；開關在設定頁「允許手機連線」，預設關閉


def _config_path() -> Path:
    return Path(os.environ.get("MEETING_SCRIBE_CONFIG", PROJECT_ROOT / "config.yaml"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MEETING_SCRIBE_", env_nested_delimiter="__", extra="ignore")

    storage: StorageCfg = StorageCfg()
    asr: ASRCfg = ASRCfg()
    vad: VADCfg = VADCfg()
    output: OutputCfg = OutputCfg()
    vision: VisionCfg = VisionCfg()
    diarization: DiarizationCfg = DiarizationCfg()
    summarize: SummarizeCfg = SummarizeCfg()
    server: ServerCfg = ServerCfg()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        path = _config_path()
        if not path.exists():
            path = PROJECT_ROOT / "config.example.yaml"
        return (
            init_settings,
            env_settings,
            YamlConfigSettingsSource(settings_cls, yaml_file=path, yaml_file_encoding="utf-8"),
        )

    @property
    def blacklist(self) -> list[str]:
        return list(dict.fromkeys(DEFAULT_BLACKLIST + self.asr.hallucination_blacklist))


@lru_cache
def get_settings() -> Settings:
    return Settings()
