"""手機即時字幕伺服器（Phase 6）：手機經 VPN 連回家，用瀏覽器看字幕、標記重點、擷取畫面。

安全（每個請求都檢查）：
- token：每次啟動 App 隨機產生；手機第一次用 ?t= 開啟後改存 cookie
- 來源 IP 只接受私有網段與本機（10/8、172.16/12、192.168/16、127/8 等），涵蓋區網與路由器 VPN
- 回應一律 no-store，不讓瀏覽器快取逐字稿
API：GET / 手機頁、GET /api/state、WS /ws/live、POST /api/mark、POST /api/snapshot、GET /api/slides/{index}
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from ..events import EventBus
from ..post.merge import ME, system_label

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
COOKIE = "ms_token"
FORWARD = {"partial", "final", "final_drop", "retract", "mark", "slide", "slide_ocr", "status", "stopped",
           "asr_ready", "error"}


# 明確列出：家中區網與路由器 VPN 常用的 RFC 1918 網段、本機、IPv6 ULA。
# 不用 ip.is_private：它還包含文件用、測試用等特殊網段，範圍比需要的大。
ALLOWED_NETS = [ipaddress.ip_network(n) for n in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fc00::/7")]


def ip_allowed(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in ALLOWED_NETS)


class LiveHub:
    """EventBus（任意 thread）→ 每個 WebSocket 連線一個 asyncio.Queue。"""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queues: set[asyncio.Queue] = set()
        self._unsub = None

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self._unsub = self.bus.subscribe(self._on_event)

    def stop(self) -> None:
        if self._unsub:
            self._unsub()

    def _on_event(self, ev: dict) -> None:
        if ev.get("type") not in FORWARD or self.loop is None:
            return
        for q in list(self.queues):
            self.loop.call_soon_threadsafe(self._put, q, ev)

    @staticmethod
    def _put(q: asyncio.Queue, ev: dict) -> None:
        if q.full():  # 手機太慢跟不上：丟最舊的（重連時會從 /api/state 補回）
            q.get_nowait()
        q.put_nowait(ev)


def create_app(*, bus: EventBus, recorder, token: str) -> FastAPI:
    hub = LiveHub(bus)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        hub.start(asyncio.get_running_loop())
        yield
        hub.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def authorized(token_value: str | None, host: str | None) -> bool:
        return ip_allowed(host) and bool(token_value) and secrets.compare_digest(token_value, token)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.client.host if request.client else None
        if not ip_allowed(host):
            log.warning("拒絕非私有網段的連線：%s", host)
            return JSONResponse({"error": "forbidden"}, status_code=403)
        given = request.query_params.get("t") or request.headers.get("x-token") or request.cookies.get(COOKIE)
        if not authorized(given, host):
            return JSONResponse({"error": "需要有效的連線網址（請在 App 重新掃描 QR code）"}, status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.query_params.get("t"):
            response.set_cookie(COOKIE, token, httponly=True, samesite="strict")
        return response

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (STATIC / "index.html").read_text(encoding="utf-8")

    @app.get("/api/state")
    def state():
        return state_of(recorder)

    @app.post("/api/mark")
    def mark():
        if not recorder.recording:
            raise HTTPException(409, "目前沒有在錄製")
        return {"t": recorder.add_mark()}

    @app.post("/api/snapshot")
    def snapshot():
        if not recorder.recording:
            raise HTTPException(409, "目前沒有在錄製")
        try:
            info = recorder.snapshot()
        except Exception as e:  # noqa: BLE001
            log.exception("手機擷取畫面失敗")
            raise HTTPException(500, f"擷取失敗：{e}") from e
        return {"index": info["index"], "t": info["t"]}

    @app.get("/api/slides/{index}")
    def slide_image(index: int):
        s = recorder.session
        if s is None:
            raise HTTPException(404)
        for d in _slides(s.folder):
            if d["index"] == index:
                path = (s.folder / d["path"]).resolve()
                if s.folder.resolve() in path.parents and path.exists():
                    jpg = _phone_jpeg(path)
                    if jpg is not None:
                        return Response(jpg, media_type="image/jpeg")
                    return FileResponse(path, media_type="image/png")
        raise HTTPException(404)

    @app.websocket("/ws/live")
    async def ws_live(ws: WebSocket):
        host = ws.client.host if ws.client else None
        given = ws.query_params.get("t") or ws.cookies.get(COOKIE)
        if not authorized(given, host):
            await ws.close(code=4401)
            return
        await ws.accept()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        hub.queues.add(q)
        try:
            await ws.send_text(json.dumps({"type": "hello", **state_of(recorder)}, ensure_ascii=False))
            while True:
                ev = await q.get()
                await ws.send_text(json.dumps(_public(ev), ensure_ascii=False))
        except WebSocketDisconnect:
            pass
        finally:
            hub.queues.discard(q)

    return app


def _slides(folder: Path) -> list[dict]:
    p = folder / "slides" / "slides.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except (OSError, json.JSONDecodeError):
        return []


_JPEG_CACHE: dict[tuple[str, float], bytes] = {}
PHONE_MAX = 1600


def _phone_jpeg(path: Path) -> bytes | None:
    """投影片原圖可能是 4K PNG（數 MB），經 VPN 給手機太慢：縮到最長邊 1600、轉 JPEG。失敗回傳 None 改送原圖。"""
    key = (str(path), path.stat().st_mtime)  # 動畫更新會覆蓋同一檔案，mtime 變了就重新轉
    if key in _JPEG_CACHE:
        return _JPEG_CACHE[key]
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(path) as img:
            img = img.convert("RGB")
            img.thumbnail((PHONE_MAX, PHONE_MAX))
            buf = BytesIO()
            img.save(buf, "JPEG", quality=82)
    except Exception:  # noqa: BLE001
        return None
    if len(_JPEG_CACHE) > 200:
        _JPEG_CACHE.clear()
    _JPEG_CACHE[key] = buf.getvalue()
    return _JPEG_CACHE[key]


def _public(ev: dict) -> dict:
    """送到手機前移除本機路徑；投影片改用 /api/slides/{index}。"""
    ev = dict(ev)
    if ev.get("type") == "slide":
        ev.pop("thumb", None)
        ev["url"] = f"/api/slides/{ev['index']}"
    return ev


def state_of(recorder) -> dict:
    s = recorder.session
    if s is None or not recorder.recording:
        return {"recording": False}
    other = system_label(s.meta)
    return {
        "recording": True,
        "title": s.meta.get("title"),
        "speakers": {"system": other, "mic": ME},
        "has_mic": any(getattr(c, "channel_name", "") == "mic" for c in getattr(recorder, "captures", [])),
        "elapsed": round(recorder.clock.now(), 1),
        "finals": list(recorder.finals),
        "marks": list(recorder.marks),
        "slides": [{"index": d["index"], "t": d["t"], "manual": d.get("manual", False),
                    "url": f"/api/slides/{d['index']}"} for d in _slides(s.folder)],
    }
