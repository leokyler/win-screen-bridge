"""Lightweight HTTP bridge server exposing a CaptureBackend over localhost/LAN."""

from __future__ import annotations

from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from io import BytesIO
import json
from queue import Empty, Queue
import socket
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

from .win32_capture import CaptureBackend, TargetUnavailable, list_visible_windows

__version__ = "0.2.0"


def check_access(host: str, token: str) -> None:
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        local = host.lower() == "localhost"
    if not local and not token:
        raise ValueError("非本机监听必须设置 --token 或 WIN_SCREEN_BRIDGE_TOKEN")
    if token and (not token.isascii() or not token.isprintable() or " " in token):
        raise ValueError("Token 必须为不含空格的可打印 ASCII 字符")


class _HTTPServer(ThreadingHTTPServer):
    def __init__(self, *args):
        self._slots = threading.BoundedSemaphore(24)
        super().__init__(*args)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(5)
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class BridgeServer:
    """Thread-safe HTTP server wrapping any CaptureBackend."""

    def __init__(
        self,
        backend: CaptureBackend,
        host: str = "127.0.0.1",
        port: int = 18765,
        token: str = "",
        quiet: bool = True,
    ) -> None:
        check_access(host, token)
        self.backend = backend
        self.host = host
        self.port = port
        self.token = token
        self.quiet = quiet
        self._click_lock = threading.Lock()
        self._frame_lock = threading.Lock()
        self._closing = threading.Event()
        self.frame_timeout = 3.0
        self._thread: threading.Thread | None = None

        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def end_headers(self) -> None:
                self.send_header("Cache-Control", "no-store")
                if self.close_connection:
                    self.send_header("Connection", "close")
                super().end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                if not parent.quiet:
                    super().log_message(format, *args)

            def _authorized(self) -> bool:
                if parent._closing.is_set():
                    self.close_connection = True
                    self._send_json(503, {"error": "service_stopping"})
                    return False
                if not parent.token:
                    return True
                if compare_digest(self.headers.get("Authorization", "").encode("latin1"),
                                  f"Bearer {parent.token}".encode("ascii")):
                    return True
                self.close_connection = True
                self._send_json(401, {"error": "unauthorized"})
                return False

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                if code >= 400:
                    payload.setdefault("ok", False)
                    if "error" in payload:
                        payload.setdefault("reason", payload["error"])
                    if code != 401:
                        payload.setdefault("emergency_stopped", parent.backend.is_emergency_stop_pressed())
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                if code >= 400 and self.command == "POST" and self.close_connection:
                    # Windows may reset a socket closed with unread request data.
                    # Finish the response first, then discard a bounded amount of
                    # in-flight data without parsing it as a second request.
                    try:
                        self.connection.shutdown(socket.SHUT_WR)
                        self.connection.settimeout(0.25)
                        self.connection.recv(65536)
                    except OSError:
                        pass

            def _send_empty(self, code: int, extra_headers: dict[str, str] | None = None) -> None:
                self.send_response(code)
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if not self._authorized():
                    return
                parsed = urlparse(self.path)
                if parsed.path in ("/health", "/status"):
                    details = {}
                    if parsed.path == "/status":
                        details = getattr(parent.backend, "status", lambda: {})()
                    stopped = bool(parent.backend.is_emergency_stop_pressed())
                    if stopped and details:
                        details.update(click_allowed=False, reason="emergency_stopped")
                    target = parent.backend.describe()
                    self._send_json(
                        200,
                        {
                            "ok": details.get("target_available", True),
                            "version": __version__,
                            "target": target,
                            "emergency_stopped": stopped,
                            **details,
                        },
                    )
                    return

                if parsed.path == "/windows":
                    wins = getattr(parent.backend, "windows", list_visible_windows)
                    self._send_json(200, {"windows": wins()})
                    return

                if parsed.path == "/frame":
                    qs = parse_qs(parsed.query)
                    fmt = (qs.get("format", ["png"])[0] or "png").strip().lower()
                    if fmt not in ("png", "jpeg", "jpg"):
                        self._send_json(400, {"error": "unsupported_format"})
                        return
                    try:
                        quality = max(10, min(95, int(qs.get("quality", ["85"])[0])))
                    except ValueError:
                        quality = 85

                    try:
                        img = parent._capture()
                    except TargetUnavailable as exc:
                        self._send_json(503, {"error": str(exc)})
                        return
                    except Empty:
                        self._send_json(504, {"error": "capture_timeout"})
                        return
                    except Exception:
                        self._send_json(500, {"error": "capture_failed"})
                        return
                    stopped = bool(parent.backend.is_emergency_stop_pressed())

                    stop_hdr = "1" if stopped else "0"
                    if img is None:
                        self._send_empty(204, {"X-Emergency-Stop": stop_hdr})
                        return

                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    buf = BytesIO()
                    if fmt in ("jpeg", "jpg"):
                        img.save(buf, format="JPEG", quality=quality)
                        ctype = "image/jpeg"
                    else:
                        img.save(buf, format="PNG")
                        ctype = "image/png"

                    data = buf.getvalue()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("X-Emergency-Stop", stop_hdr)
                    self.send_header("X-Frame-Width", str(img.width))
                    self.send_header("X-Frame-Height", str(img.height))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                # Do not reinterpret a rejected body as the next request.
                was_closing = self.close_connection
                self.close_connection = True
                if not self._authorized():
                    return
                parsed = urlparse(self.path)
                if parsed.path != "/click":
                    self._send_json(404, {"error": "not_found"})
                    return

                if self.headers.get_content_type() != "application/json":
                    self._send_json(415, {"error": "expected_json"})
                    return
                lengths = self.headers.get_all("Content-Length", [])
                if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                        or not lengths[0].isascii() or not lengths[0].isdecimal()):
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                if len(lengths[0]) > 5 or int(lengths[0]) > 4096:
                    self._send_json(413, {"error": "payload_too_large"})
                    return
                length = int(lengths[0])
                raw = self.rfile.read(length)
                self.close_connection = was_closing or len(raw) != length
                try:
                    if len(raw) != length:
                        raise ValueError
                    body = json.loads(raw.decode("utf-8"))
                    x, y = body["x"], body["y"]
                    label = body.get("label", "")
                    button = body.get("button", "left")
                    if (any(type(n) is not int or not 0 <= n <= 2147483647 for n in (x, y))
                            or not isinstance(label, str) or not isinstance(button, str)
                            or button.lower() not in ("left", "right")):
                        raise ValueError
                except (ValueError, KeyError, TypeError, RecursionError):
                    self._send_json(400, {"error": "invalid_click"})
                    return
                try:
                    reason = parent._click(x, y, label, button.lower())
                    stopped = bool(parent.backend.is_emergency_stop_pressed())
                except TargetUnavailable as exc:
                    self._send_json(503, {"ok": False, "reason": str(exc)})
                    return
                except Exception:
                    self._send_json(500, {"ok": False, "reason": "click_failed"})
                    return
                payload: dict[str, Any] = {"ok": reason is None, "emergency_stopped": stopped}
                if reason and reason != "emergency_stopped":
                    payload["reason"] = reason
                self._send_json(400 if reason == "invalid_click" else 200, payload)

        self._httpd = _HTTPServer((host, port), _Handler)
        if not token and not ip_address(self.server_address[0]).is_loopback:
            self._httpd.server_close()
            raise ValueError("非本机监听必须提供令牌")

    def _capture(self):
        # A hung PrintWindow must not stall status, clicks, or create a backlog.
        if not self._frame_lock.acquire(blocking=False):
            raise TargetUnavailable("capture_busy")
        result = Queue(maxsize=1)

        def run():
            try:
                image = self.backend.capture_image()
            except Exception as exc:
                image = exc
            finally:
                self._frame_lock.release()
            result.put(image)

        threading.Thread(target=run, daemon=True, name="bridge-frame").start()
        image = result.get(timeout=self.frame_timeout)
        if isinstance(image, Exception):
            raise image
        return image

    def _click(self, x: int, y: int, label: str, button: str) -> str | None:
        if not self._click_lock.acquire(blocking=False):
            return "busy"
        try:
            if self._closing.is_set() or self.backend.is_emergency_stop_pressed():
                return "emergency_stopped"
            if checked := getattr(self.backend, "click_checked", None):
                return checked(x, y, label, button)
            if not self.backend.click(x, y, label=label, button=button):
                return "click_failed"
            return None
        finally:
            self._click_lock.release()

    @property
    def server_address(self) -> tuple[str, int]:
        addr = self._httpd.server_address
        return str(addr[0]), int(addr[1])

    @property
    def url(self) -> str:
        host, port = self.server_address
        display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        return f"http://{display_host}:{port}"

    def serve_forever(self) -> None:
        self._httpd.timeout = 0.1
        while not self._closing.is_set():
            self._httpd.handle_request()

    def start_in_thread(self) -> threading.Thread:
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
        return self._thread

    def close(self) -> None:
        self._closing.set()
        if close := getattr(self.backend, "close", None):
            close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._httpd.server_close()

    def __enter__(self) -> BridgeServer:
        self.start_in_thread()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()
