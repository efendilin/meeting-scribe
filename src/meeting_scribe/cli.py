"""命令列工具。

  python -m meeting_scribe.cli record --seconds 60 [--no-mic] [--system-device N] [--mic-device N]
  python -m meeting_scribe.cli transcribe <wav> [--model large-v3-turbo] [--backend faster_whisper]
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from .config import get_settings
from .logging_setup import setup_logging

log = logging.getLogger("meeting_scribe.cli")


def fmt_ts(t: float) -> str:
    t = int(t)
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def cmd_record(args: argparse.Namespace) -> int:
    from .capture.base import AudioCaptureError
    from .capture.mic import MicCapture
    from .capture.system_audio import SystemAudioCapture
    from .clock import SessionClock
    from .session import Session

    settings = get_settings()
    session = Session.create(Path(args.out) if args.out else settings.storage.sessions_dir, args.title, source="cli")
    clock = SessionClock()
    captures = [SystemAudioCapture(clock, session.audio_system, args.system_device)]
    if not args.no_mic:
        captures.append(MicCapture(clock, session.audio_mic, args.mic_device))

    clock.start()
    started = []
    try:
        for c in captures:
            c.start()
            started.append(c)
    except AudioCaptureError as e:
        log.error("%s", e)
        for c in started:
            c.stop()
        return 2

    print(f"錄製中 {args.seconds} 秒 → {session.folder}（Ctrl+C 提前結束）")
    try:
        while clock.now() < args.seconds:
            levels = "  ".join(f"{c.channel_name}:{c.level:.3f}" for c in captures)
            print(f"\r  {clock.now():6.1f}s  {levels}   ", end="", flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    print()
    end_t = clock.now()
    for c in captures:
        c.stop(end_t)

    import soundfile as sf

    durations = {}
    for c in captures:
        info = sf.info(str(c.wav_path))
        durations[c.channel_name] = info.duration
        print(f"  {c.channel_name}: {info.duration:.3f}s  {info.samplerate}Hz {info.channels}ch"
              f"  補零 {c.timeline.padded / c.file_rate:.2f}s  裝置：{c.device_name}")
    if len(durations) == 2:
        diff = abs(durations["system"] - durations["mic"]) * 1000
        print(f"  兩聲道長度差：{diff:.1f} ms {'✅' if diff < 100 else '❌'}")
    session.update(status="recorded", duration=end_t,
                   devices={c.channel_name: c.device_name for c in captures})
    return 0


def cmd_transcribe(args: argparse.Namespace) -> int:
    import soundfile as sf

    from .asr.base import create_engine
    from .asr.filters import HallucinationFilter
    from .asr.textnorm import normalize
    from .capture.resample import resample_file_audio

    settings = get_settings()
    audio, sr = sf.read(args.wav, dtype="float32", always_2d=True)
    audio16 = resample_file_audio(audio, sr)
    engine = create_engine(args.backend or settings.asr.backend, args.model or settings.asr.realtime_model,
                           model_dir=settings.asr.model_dir, language=settings.asr.language,
                           compute_type=settings.asr.compute_type, device=args.device or settings.asr.device)
    t = time.perf_counter()
    engine.load()
    log.info("模型載入 %.1fs", time.perf_counter() - t)
    terms = list(settings.asr.glossary)
    if args.preset:
        if args.preset not in settings.asr.glossary_presets:
            log.error("找不到術語集「%s」，可用：%s", args.preset, list(settings.asr.glossary_presets))
            return 2
        terms += settings.asr.glossary_presets[args.preset]
    prompt = "、".join(terms) or None
    t = time.perf_counter()
    segments = engine.transcribe(audio16, prompt=prompt, beam_size=5, vad_filter=True)
    elapsed = time.perf_counter() - t
    filt = HallucinationFilter(settings.blacklist)
    for s in segments:
        s.text = normalize(s.text)
        mark = "" if filt.accept(s) else "  [filtered]"
        print(f"[{fmt_ts(s.start)} → {fmt_ts(s.end)}] {s.text}{mark}")
    dur = len(audio16) / 16000
    print(f"\n音檔 {dur:.1f}s，辨識 {elapsed:.1f}s（RTF {elapsed / max(dur, 1e-6):.3f}），模型 {engine.name}", file=sys.stderr)
    engine.unload()
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    setup_logging()
    p = argparse.ArgumentParser(prog="meeting_scribe.cli")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", help="錄製系統聲音與麥克風")
    r.add_argument("--seconds", type=float, default=60)
    r.add_argument("--title", default="cli-record")
    r.add_argument("--out", help="session 上層目錄（預設 storage.sessions_dir）")
    r.add_argument("--no-mic", action="store_true")
    r.add_argument("--system-device", type=int)
    r.add_argument("--mic-device", type=int)
    r.set_defaults(func=cmd_record)

    t = sub.add_parser("transcribe", help="離線辨識 WAV")
    t.add_argument("wav")
    t.add_argument("--model")
    t.add_argument("--backend", choices=["faster_whisper", "hf_whisper"])
    t.add_argument("--device", choices=["cuda", "cpu"])
    t.add_argument("--preset", help="套用 config 中的術語集（asr.glossary_presets）")
    t.set_defaults(func=cmd_transcribe)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
