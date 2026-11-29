import json
import time
from datetime import datetime

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from meeting_scribe.events import EventBus  # noqa: E402
from meeting_scribe.server.app import create_app, ip_allowed  # noqa: E402
from meeting_scribe.session import Session  # noqa: E402

TOKEN = "tok-123"


class FakeClock:
    def now(self):
        return 42.0


class FakeRecorder:
    def __init__(self, folder):
        self.session = Session.create(folder, "週會", started=datetime(2026, 10, 28, 9, 0))
        self.session.update(speaker_mode="single", speaker_name="王老師")
        self.recording = True
        self.clock = FakeClock()
        self.finals = [{"id": "s-0001", "channel": "system", "t0": 1.0, "t1": 2.0, "text": "大家好"}]
        self.marks = [5.0]
        self.snaps = 0
        slides = self.session.folder / "slides"
        slides.mkdir()
        from PIL import Image

        Image.new("RGB", (3840, 2160), (240, 240, 240)).save(slides / "slide_001_00003.0.png")
        (slides / "slides.json").write_text(json.dumps(
            [{"index": 1, "t": 3.0, "path": "slides/slide_001_00003.0.png", "text": "", "manual": True}]),
            encoding="utf-8")

    def add_mark(self):
        self.marks.append(10.0)
        return 10.0

    def snapshot(self):
        self.snaps += 1
        return {"index": 2, "t": 11.0, "path": "x"}


@pytest.fixture
def env(tmp_path):
    bus = EventBus()
    rec = FakeRecorder(tmp_path)
    app = create_app(bus=bus, recorder=rec, token=TOKEN)
    return bus, rec, app


def client(app, ip="192.168.1.20"):
    return TestClient(app, client=(ip, 51000))


def test_ip_allowed():
    for ok in ("192.168.1.5", "10.8.0.2", "172.20.1.1", "127.0.0.1", "::1", "::ffff:192.168.1.5", "fd00::1"):
        assert ip_allowed(ok), ok
    for bad in ("8.8.8.8", "203.0.113.9", "172.32.0.1", "100.64.0.1", "testclient", None):
        assert not ip_allowed(bad), bad


def test_token_required_and_cookie_set(env):
    _, _, app = env
    with client(app) as c:
        assert c.get("/").status_code == 401
        assert c.get("/?t=wrong").status_code == 401
        r = c.get(f"/?t={TOKEN}")
        assert r.status_code == 200 and "Meeting Scribe" in r.text
        assert r.headers["cache-control"] == "no-store"
        assert c.get("/api/state").status_code == 200  # 之後靠 cookie


def test_public_ip_rejected_even_with_token(env):
    _, _, app = env
    with client(app, ip="203.0.113.9") as c:
        assert c.get(f"/?t={TOKEN}").status_code == 403


def test_state_mark_snapshot_and_slide_image(env):
    _, rec, app = env
    with client(app) as c:
        h = {"x-token": TOKEN}
        st = c.get("/api/state", headers=h).json()
        assert st["recording"] and st["speakers"] == {"system": "王老師", "mic": "我"}
        assert st["finals"][0]["text"] == "大家好" and st["slides"][0]["url"] == "/api/slides/1"
        assert c.post("/api/mark", headers=h).json() == {"t": 10.0}
        assert c.post("/api/snapshot", headers=h).json() == {"index": 2, "t": 11.0} and rec.snaps == 1
        img = c.get("/api/slides/1", headers=h)
        assert img.headers["content-type"] == "image/jpeg"  # 4K PNG 縮小轉 JPEG 給手機
        from io import BytesIO

        from PIL import Image

        assert max(Image.open(BytesIO(img.content)).size) == 1600
        assert st["has_mic"] is False
        assert c.get("/api/slides/9", headers=h).status_code == 404
        rec.recording = False
        assert c.post("/api/mark", headers=h).status_code == 409


def test_websocket_hello_and_events(env):
    bus, _, app = env
    with client(app) as c:
        with pytest.raises(Exception):
            with c.websocket_connect("/ws/live") as ws:  # 沒有 token
                ws.receive_text()
        with c.websocket_connect(f"/ws/live?t={TOKEN}") as ws:
            hello = json.loads(ws.receive_text())
            assert hello["type"] == "hello" and hello["title"] == "週會"
            time.sleep(0.05)
            bus.publish({"type": "final", "channel": "system", "id": "s-0002", "t0": 3, "t1": 4, "text": "第二句"})
            bus.publish({"type": "slide", "index": 3, "t": 5.0, "thumb": "C:/secret/path.png"})
            bus.publish({"type": "internal_only"})
            ev1 = json.loads(ws.receive_text())
            ev2 = json.loads(ws.receive_text())
            assert ev1["text"] == "第二句"
            assert ev2 == {"type": "slide", "index": 3, "t": 5.0, "url": "/api/slides/3"}  # 本機路徑不外流
