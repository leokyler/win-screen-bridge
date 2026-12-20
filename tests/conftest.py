"""Shared test fixtures and helpers."""

from __future__ import annotations

import time
from unittest.mock import Mock

from PIL import Image
import pytest

from win_screen_bridge import win32_capture as cap


def wait_for(predicate, timeout: float = 2.0) -> None:
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end
        time.sleep(0.01)


@pytest.fixture
def desktop(monkeypatch):
    api = Mock()
    api.owner.return_value = (7, 8)
    api.title.return_value = "fixture"
    api.windows.return_value = [{"title": "fixture", "hwnd": 42}]
    api.client_rect.return_value = (-100, 20, 120, 80)
    api.visible.return_value = True
    api.covered.return_value = False
    api.stop_pressed.return_value = False
    api.hit.return_value = 43
    api.cursor.return_value = (-80, 40)
    api.capture.return_value = Image.new("RGB", (120, 80))
    api.mouse.return_value = True
    api.post.return_value = True

    def move(x, y):
        api.cursor.return_value = (x, y)
        return True

    api.move.side_effect = move
    monkeypatch.setattr(cap, "native", api, raising=False)
    monkeypatch.setattr(cap.sys, "platform", "win32")
    backends = []

    def make(**kw):
        backend = cap.Win32WindowBackend("fixture", click_hold_ms=1, **kw)
        backends.append(backend)
        return backend

    yield api, make
    for b in backends:
        b.close()
