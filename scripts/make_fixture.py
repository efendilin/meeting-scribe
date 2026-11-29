"""用 Windows 內建 SAPI TTS（zh-TW Hanhan）產生中英夾雜測試音檔。

  uv run python scripts/make_fixture.py [輸出路徑]
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "tts_zh_mixed.wav"
TEXT = (
    "今天第一個 case 是六十五歲男性，FDG PET CT 顯示右上肺有一個病灶。"
    "這個 lesion 的 SUVmax 大約是八點五，建議安排 biopsy。"
    "另外 PSMA 的檢查下週會再追蹤，請大家記得更新報告。"
)


def make(out: Path = DEFAULT_OUT, text: str = TEXT) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    ps = f"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v = $s.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Culture.Name -eq 'zh-TW' }} | Select-Object -First 1
if ($v) {{ $s.SelectVoice($v.VoiceInfo.Name) }}
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile('{out}', $fmt)
$s.Speak([Console]::In.ReadToEnd())
$s.Dispose()
"""
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], input=text.encode("utf-8"), check=True)
    return out


if __name__ == "__main__":
    print(make(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT))
