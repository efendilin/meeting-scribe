"""在 GUI 行程內以背景 thread 執行手機伺服器（uvicorn），並提供連線網址。"""
from __future__ import annotations

import logging
import secrets
import socket
import threading
import time

from .app import create_app, ip_allowed

log = logging.getLogger(__name__)


def lan_ips() -> list[str]:
    """本機的私有 IPv4（家中區網）。對外連線用的那張網卡排第一。"""
    found: list[str] = []
    try:  # UDP connect 不會真的送封包，只用來問系統「預設走哪張網卡」
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.0.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out = []
    for ip in found:
        if ip_allowed(ip) and not ip.startswith("127.") and ip not in out:
            out.append(ip)
    return out


class RemoteServer:
    def __init__(self, bus, recorder, port: int = 8765) -> None:
        self.port = port
        self.token = secrets.token_urlsafe(18)  # 每次啟動 App 都換新的
        self.app = create_app(bus=bus, recorder=recorder, token=self.token)
        self._server = None
        self._thread: threading.Thread | None = None
        self.error: str | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._server is not None \
            and getattr(self._server, "started", False)

    def start(self) -> bool:
        import uvicorn

        config = uvicorn.Config(self.app, host="0.0.0.0", port=self.port, log_level="warning",
                                access_log=False, ws_ping_interval=20, lifespan="on")
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None  # 非主執行緒不能裝 signal handler
        self._thread = threading.Thread(target=self._run, name="remote-server", daemon=True)
        self._thread.start()
        for _ in range(50):
            if self.running or self.error or not self._thread.is_alive():
                break
            time.sleep(0.1)
        if not self.running and not self.error:
            self.error = f"伺服器沒有啟動（連接埠 {self.port} 可能被占用）"
        if self.error:
            log.error("手機連線伺服器啟動失敗：%s", self.error)
            return False
        log.info("手機連線伺服器已啟動：port %d，可用 IP %s", self.port, lan_ips())
        return True

    def _run(self) -> None:
        try:
            self._server.run()
        except SystemExit:
            self.error = f"連接埠 {self.port} 無法使用（可能已被其他程式占用）"
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            log.exception("手機連線伺服器錯誤")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)
        log.info("手機連線伺服器已停止")

    def urls(self) -> list[str]:
        return [f"http://{ip}:{self.port}/?t={self.token}" for ip in lan_ips()]
