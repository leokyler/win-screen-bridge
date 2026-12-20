"""Opt-in Windows integration checks using small, non-activating test windows."""
import ctypes as c
from ctypes import wintypes as w
import http.client
from io import BytesIO
import os
import sys
import threading
import time
from concurrent.futures import Future
from contextlib import closing

from PIL import Image
import pytest

from win_screen_bridge import BridgeServer, Win32WindowBackend


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_capture_and_partial_cover():
    from win_screen_bridge import _win32 as n

    n.enable_dpi()
    create = n._bind(n.user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR,
                     w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU,
                     w.HINSTANCE, c.c_void_p)
    destroy = n._bind(n.user, "DestroyWindow", w.BOOL, w.HWND)
    show = n._bind(n.user, "ShowWindow", w.BOOL, w.HWND, c.c_int)
    update = n._bind(n.user, "UpdateWindow", w.BOOL, w.HWND)
    title = f"BridgeFixture-{os.getpid()}"
    handles, backends = [], []

    def popup(name, style, x, y):
        # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        hwnd = create(0x08000088, "STATIC", name, 0x80000000 | style,
                      x, y, 100, 64, None, None, None, None)
        assert hwnd
        handles.append(hwnd)
        show(hwnd, 4)  # SW_SHOWNOACTIVATE
        update(hwnd)
        time.sleep(0.15)
        return hwnd

    try:
        hwnd = popup(title, 6, 80, 80)  # SS_WHITERECT
        assert not n.covered(hwnd)
        for mode in ("window", "screen", "region"):
            region = (90, 90, 40, 20) if mode == "region" else None
            backend = Win32WindowBackend(title, capture_mode=mode, region=region,
                                         click_mode="disabled", capture_indicator="off")
            backends.append(backend)
            frame = backend.capture_image()
            assert frame is not None, mode
            assert frame.size == ((40, 20) if region else (100, 64))
            assert frame.getpixel((10, 10)) == (255, 255, 255), mode
        popup("Cover", 4, 170, 134)  # only 10x10 pixels, outside fixed crop
        assert n.covered(hwnd)
        assert backends[1].capture_image() is None
        assert backends[2].capture_image() is None
    finally:
        for backend in backends:
            backend.close()
        for hwnd in reversed(handles):
            destroy(hwnd)


def _check_http_overlay(server, frame, layer):
    from win_screen_bridge import _win32 as n

    with closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as client:
        client.request("POST", "/display", '{"x":20,"y":20}', {"Content-Type": "application/json"})
        response = client.getresponse()
        assert response.status == 200 and response.read()
        assert n.visible(layer)
        client.request("GET", "/frame")
        response = client.getresponse()
        assert response.status == 200
        assert Image.open(BytesIO(response.read())).tobytes() == frame.tobytes()
        cover = n._create(0x08000088, "STATIC", "", 0x80000004, 170, 134, 16, 16, None, None, None, None)
        assert cover
        try:
            n._show(cover, 4)
            end = time.monotonic() + 2
            while n.visible(layer) and time.monotonic() < end:
                n.pump_messages()
                time.sleep(0.01)
            assert not n.visible(layer)
            client.request("GET", "/frame")
            assert client.getresponse().status == 204
        finally:
            n.destroy_window(cover)


@pytest.fixture
def display_target():
    from win_screen_bridge import _win32 as n

    n.enable_dpi()
    title = f"BridgeDisplayTest-{os.getpid()}"
    ready = Future()
    stop = threading.Event()

    def fixture():
        # GetWindowTextW on a local HWND requires its owner to pump messages.
        hwnd = n._create(0x08000088, "STATIC", title, 0x80000106,
                         80, 80, 100, 64, None, None, None, None)
        try:
            n._show(hwnd, 4)
            ready.set_result(hwnd)
            while not stop.wait(0.005):
                n.pump_messages()
        finally:
            n.destroy_window(hwnd)

    thread = threading.Thread(target=fixture, daemon=True)
    thread.start()
    try:
        hwnd = ready.result(2)
        assert hwnd
        time.sleep(0.15)
        yield title, hwnd
    finally:
        stop.set()
        thread.join(2)


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_indicator_without_display(display_target):
    from win_screen_bridge import _win32 as n

    title, target = display_target
    with closing(Win32WindowBackend(title, click_mode="disabled")) as b:
        assert b._display is None
        border = b._overlay.hwnd

        def wait_state(state):
            end = time.monotonic() + 3
            while b.status()["indicator_state"] != state:
                assert time.monotonic() < end
                time.sleep(0.02)
            assert n.visible(border) and n.client_rect(border) == b._area()

        wait_state("idle")
        assert n.hit(target, 81, 81) == target
        assert b.capture_image().getpixel((1, 1)) == (255, 255, 255)
        wait_state("active")
        wait_state("idle")
    assert not n.visible(border)


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_overlay(display_target):
    from win_screen_bridge import _win32 as n

    foreground = n._bind(n.user, "GetForegroundWindow", w.HWND)
    flush = n._bind(n.dwm, "DwmFlush", c.c_long)
    title, hwnd = display_target
    for mode in ("screen", "region", "window"):
        region = (90, 90, 40, 20) if mode == "region" else None
        b = Win32WindowBackend(title, capture_mode=mode, region=region,
                               click_mode="disabled", display_mode="overlay")
        with BridgeServer(b, port=0) as server:
            frame = b.capture_image()
            assert frame and frame.getpixel((10, 10)) == (255, 255, 255)
            before = foreground()
            b.display(Image.new("RGBA", frame.size, (0, 0, 255, 220)), 3000)
            time.sleep(0.1)
            flush()
            layer = b._display.hwnd
            assert n.visible(layer) and n.client_rect(layer) == b._area()
            assert foreground() == before
            assert n.hit(hwnd, 100, 100) == hwnd
            assert n.covered(hwnd) and not n.covered(hwnd, layer)
            assert b.capture_image().tobytes() == frame.tobytes()
            b.display(None)
            assert n.visible(layer) and not b.status()["display_visible"]
            assert n.hit(hwnd, b._area().x + 1, b._area().y + 1) == hwnd
            assert b.capture_image().tobytes() == frame.tobytes()
            if mode == "screen":
                _check_http_overlay(server, frame, layer)
        assert b._display.hwnd is None


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_preview(display_target):
    from win_screen_bridge import _win32 as n

    n.enable_dpi()
    foreground = n._bind(n.user, "GetForegroundWindow", w.HWND)
    pixel = n._bind(n.gdi, "GetPixel", w.DWORD, w.HDC, c.c_int, c.c_int)
    send = n._bind(n.user, "SendMessageW", c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    title, target = display_target

    def wait_until(check):
        end = time.monotonic() + 3
        while not check():
            assert time.monotonic() < end
            time.sleep(0.01)

    def sample(x, y):
        dc = n._get_dc(preview)
        try:
            return pixel(dc, x, y)
        finally:
            n._release(preview, dc)

    before = foreground()
    b = Win32WindowBackend(title, display_mode="preview")
    with closing(b):
        preview = b._display.hwnd
        assert n.visible(preview) and foreground() == before
        _, _, width, height = n.client_rect(preview)
        wait_until(lambda: sample(width//2, height//2) == 0xFFFFFF)
        wait_until(lambda: b.status()["indicator_state"] == "idle")
        # Move preview above the target. Only the capture path can ignore it.
        assert n._position(preview, -1, 60, 60, 440, 240, 0x10)
        assert n._position(target, preview, 0, 0, 0, 0, 0x13)
        wait_until(lambda: n.covered(target, b._overlay.hwnd))
        wait_until(lambda: b.status()["indicator_state"] == "hidden")
        assert b.status()["reason"] == "target_covered"
        frame = b.capture_image()
        assert frame and frame.getpixel((50, 32)) == (255, 255, 255)
        b.display(Image.new("RGBA", frame.size, (0, 0, 255, 255)))
        px, py, width, height = n.client_rect(preview)
        wait_until(lambda: sample(width//2, height//2) == 0xFF0000)
        # WM_NCHITTEST should identify the draggable caption and client, without clicking.
        assert send(preview, 0x84, 0, ((py - 14) << 16) | (px + 80)) == 2
        assert send(preview, 0x84, 0, ((py + 20) << 16) | (px + 80)) == 1
        assert n.hit(preview, px + width//2, py + height//2) == preview
        assert sample(5, height//2) == 0  # letterbox
        assert b.capture_image().tobytes() == frame.tobytes()
        b.display(None)
        wait_until(lambda: sample(width//2, height//2) == 0xFFFFFF)
        assert n._post(preview, 0x10, 0, 0)
        wait_until(lambda: not n.visible(preview))
        b.display(Image.new("RGBA", frame.size, "red"))
        wait_until(lambda: n.visible(preview) and sample(width//2, height//2) == 255)
    assert b._display.hwnd is None
    with closing(Win32WindowBackend(title, display_mode="preview", preview_base="blank",
                                    capture_mode="region", region=(90, 90, 40, 20))) as b:
        preview = b._display.hwnd
        _, _, width, height = n.client_rect(preview)
        b.display(Image.new("RGBA", (40, 20), (255, 0, 0, 128)))
        wait_until(lambda: sample(width//2, height//2) == 128)
        b.display(None)
        wait_until(lambda: sample(width//2, height//2) == 0)


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_hotkey_registration_and_conflict():
    from win_screen_bridge import _win32 as n
    from win_screen_bridge.captures import parse_hotkeys

    specs = parse_hotkeys(["ctrl+alt+shift+f11"])
    first = n.HotkeyListener(specs, lambda _spec: None)
    try:
        with pytest.raises(RuntimeError, match="already registered"):
            n.HotkeyListener(specs, lambda _spec: None)
    finally:
        first.close()

    # After closing the first listener, the same hotkey can be registered again cleanly.
    second = n.HotkeyListener(specs, lambda _spec: None)
    second.close()
