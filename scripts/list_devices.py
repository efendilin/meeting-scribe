"""列出 WASAPI loopback 裝置、麥克風、可擷取視窗。

  uv run python scripts/list_devices.py
"""
from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from meeting_scribe.capture.mic import list_mic_devices  # noqa: E402
from meeting_scribe.capture.system_audio import default_output_id, list_loopback_devices  # noqa: E402
from meeting_scribe.capture.window import list_windows  # noqa: E402


def main() -> int:
    ok = True
    print("=== WASAPI loopback（系統聲音）===")
    try:
        devs = list_loopback_devices()
        if not devs:
            print("  ❌ 找不到任何 loopback 裝置，請確認預設輸出裝置")
            ok = False
        for d in devs:
            star = "★" if d["is_default"] else " "
            print(f" {star} [{d['index']:>3}] {d['name']}  ({d['sample_rate']} Hz, {d['channels']} ch)")
    except Exception as e:  # noqa: BLE001
        print(f"  ❌ {e}")
        ok = False
    print(f"  預設輸出裝置 ID（裝置變更偵測用）：{default_output_id() or '❌ 無法取得'}")

    print("\n=== 麥克風（sounddevice）===")
    try:
        for d in list_mic_devices():
            star = "★" if d["is_default"] else " "
            print(f" {star} [{d['index']:>3}] {d['name']}  [{d['hostapi']}] ({d['sample_rate']} Hz, {d['channels']} ch)")
    except Exception as e:  # noqa: BLE001
        print(f"  ❌ {e}")
        ok = False

    print("\n=== 可擷取視窗 ===")
    for w in list_windows():
        print(f"   hwnd={w['hwnd']:<10} {w['title']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
