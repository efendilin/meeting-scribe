from meeting_scribe.config import PROJECT_ROOT, Settings


def test_example_config_has_no_default_glossary(monkeypatch):
    monkeypatch.setenv("MEETING_SCRIBE_CONFIG", str(PROJECT_ROOT / "config.example.yaml"))
    s = Settings()
    assert s.asr.glossary == []
    assert "SUVmax" in s.asr.glossary_presets["醫學影像"]
