"""隱私：第三方套件的遙測必須關閉（規格 §1.4 任何資料不得離開本機）。"""
import os
import subprocess
import sys

import pytest


def test_telemetry_env_forced_off():
    import meeting_scribe  # noqa: F401

    assert os.environ["PYANNOTE_METRICS_ENABLED"] == "false"
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"


def test_pyannote_metrics_disabled_even_if_user_env_enables():
    pytest.importorskip("pyannote.audio")
    code = (
        "import os; os.environ['PYANNOTE_METRICS_ENABLED']='true'\n"
        "import meeting_scribe\n"
        "from pyannote.audio.telemetry.metrics import is_metrics_enabled\n"
        "print(is_metrics_enabled())"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip().splitlines()[-1] == "False"
