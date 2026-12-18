"""Standalone tests for win-screen-bridge (runs with Pillow + pytest only, no numpy)."""

from __future__ import annotations

from io import BytesIO
import json
import urllib.error
import urllib.request

from PIL import Image
import pytest

from win_screen_bridge.server import BridgeServer


class _FakeBackend:
    def __init__(self, images: list[Image.Image]) -> None:
        self._images = list(images)
        self._idx = 0
        self.clicks: list[tuple[int, int, str, str]] = []
        self.emergency_stopped = False

    def capture_image(self) -> Image.Image | None:
        if self._idx >= len(self._images):
            return None
        img = self._images[self._idx]
        self._idx += 1
        return img

    def click(self, x: int, y: int, label: str = "", button: str = "left") -> bool:
        if self.emergency_stopped:
            return False
        self.clicks.append((x, y, label, button))
        return True

    def is_emergency_stop_pressed(self) -> bool:
        return self.emergency_stopped

    def describe(self) -> str:
        return "fake:test"


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def test_health_status_and_windows():
    backend = _FakeBackend([])
    with BridgeServer(backend, host="127.0.0.1", port=0) as server:
        opener = _opener()
        with opener.open(f"{server.url}/health") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["target"] == "fake:test"
        assert data["emergency_stopped"] is False

        with opener.open(f"{server.url}/windows") as resp:
            wins = json.loads(resp.read().decode("utf-8"))
        assert "windows" in wins
        assert isinstance(wins["windows"], list)


def test_frame_png_jpeg_exhausted_and_clicks():
    img1 = Image.new("RGB", (120, 80), (12, 34, 56))
    img2 = Image.new("RGB", (120, 80), (200, 100, 50))
    backend = _FakeBackend([img1, img2])

    with BridgeServer(backend, host="127.0.0.1", port=0) as server:
        opener = _opener()

        with opener.open(f"{server.url}/frame?format=png") as resp:
            assert resp.status == 200
            assert resp.headers["X-Frame-Width"] == "120"
            assert resp.headers["X-Frame-Height"] == "80"
            got1 = Image.open(BytesIO(resp.read()))
            assert got1.getpixel((10, 10)) == (12, 34, 56)

        with opener.open(f"{server.url}/frame?format=jpeg&quality=90") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "image/jpeg"
            got2 = Image.open(BytesIO(resp.read()))
            assert got2.size == (120, 80)

        with opener.open(f"{server.url}/frame") as resp:
            assert resp.status == 204

        req = urllib.request.Request(
            f"{server.url}/click",
            data=json.dumps({"x": 42, "y": 99, "label": "btn", "button": "right"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        assert res == {"ok": True, "emergency_stopped": False}
        assert backend.clicks == [(42, 99, "btn", "right")]


def test_token_auth_and_emergency_stop():
    backend = _FakeBackend([Image.new("RGB", (40, 40), (0, 255, 0))])
    with BridgeServer(backend, host="127.0.0.1", port=0, token="win_tok") as server:
        opener = _opener()
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            opener.open(f"{server.url}/status")
        assert exc_info.value.code == 401

        req = urllib.request.Request(
            f"{server.url}/frame",
            headers={"Authorization": "Bearer win_tok"},
        )
        with opener.open(req) as resp:
            assert resp.status == 200
            assert resp.headers["X-Emergency-Stop"] == "0"

        backend.emergency_stopped = True
        click_req = urllib.request.Request(
            f"{server.url}/click",
            data=json.dumps({"x": 10, "y": 20}).encode("utf-8"),
            headers={
                "Authorization": "Bearer win_tok",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with opener.open(click_req) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        assert res == {"ok": False, "emergency_stopped": True}
        assert backend.clicks == []
